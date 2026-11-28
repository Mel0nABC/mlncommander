# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression tests for the drag-and-drop download destination.

The existence check runs on the main loop, but the transfer runs in a
worker thread, so two drops of the same name can pass the check before
either worker writes. The worker that fails must also never remove a file
it does not own.

There is no network here: `urllib.request.urlretrieve` is replaced by a
stub that writes real bytes to the real destination.
"""

import os
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from utilities.i18n import _ as tr

# The view imports GTK at module level, which works without a display
# (only the Tk-based screen_info needs one).
from views import mlncommander_explorer as explorer_module  # noqa: E402

FAILURE_PREFIX = tr("No se pudo descargar el archivo")
EXISTS_MSG = tr("El fichero que intenta descarga ya existe")


class ImmediateGLib:
    """
    Stands in for GLib.idle_add: runs the callback where it was posted.

    The stub explorer below touches no GTK widget, so executing the
    callback directly keeps the assertions deterministic.
    """

    def __init__(self):
        self.queued = []

    def idle_add(self, callback, *args):
        self.queued.append((callback, args))
        callback(*args)
        return len(self.queued)


class StubActions:
    def __init__(self):
        self.alerts = []

    def show_msg_alert(self, parent, text_input, passwd=None):
        self.alerts.append(text_input)


class StubExplorer:
    """
    Stands in for `Explorer`: records the outcomes instead of showing them.
    """

    def __init__(self):
        self.win = object()
        self.action = StubActions()
        self.refreshed = []

    def load_new_path(self, path):
        self.refreshed.append(path)


class StubRetriever:
    """
    Stands in for `urllib.request.urlretrieve`: real bytes, no network.

    `payloads` maps url -> bytes to write, or url -> exception to raise
    after writing a partial file the way an interrupted transfer would.
    """

    def __init__(self, payloads, delay=0.0):
        self.payloads = payloads
        self.delay = delay
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, url, dst_file):
        with self.lock:
            self.calls.append(url)

        payload = self.payloads[url]

        if isinstance(payload, Exception):
            Path(dst_file).write_bytes(b"partial bytes")
            raise payload

        half = len(payload) // 2
        with open(dst_file, "wb") as handle:
            handle.write(payload[:half])
            handle.flush()
            if self.delay:
                time.sleep(self.delay)
            handle.write(payload[half:])

        return str(dst_file), None


class HeadResponse:
    """
    Minimal stand-in for the HEAD response of `urllib.request.urlopen`.
    """

    def __init__(self, url):
        self.url = url
        self.headers = {}

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def run_download(explorer, url, dst_file, dst_dir):
    """
    Run the real download worker. `Explorer.download_url_file` only needs a
    handful of attributes, so the stub explorer is a valid `self`.
    """
    explorer_module.Explorer.download_url_file(
        explorer, url, dst_file, dst_dir
    )


class DownloadRaceTest(unittest.TestCase):
    """
    Two drops resolving to one name, and a failure that must not delete
    a destination another worker wrote.
    """

    @staticmethod
    def open_fds():
        if not os.path.isdir("/proc/self/fd"):
            return None
        return sorted(os.listdir("/proc/self/fd"))

    def start_download(self, explorer, url, dst_file, dst_dir):
        thread = threading.Thread(
            target=run_download,
            args=(explorer, url, dst_file, dst_dir),
            daemon=True,
        )
        thread.start()
        return thread

    def test_two_drops_of_one_name_do_not_both_write_it(self):
        url_a = "https://example.invalid/a.zip"
        url_b = "https://example.invalid/b.zip"
        payload_a = b"A" * 900
        payload_b = b"B" * 900
        retriever = StubRetriever(
            {url_a: payload_a, url_b: payload_b}, delay=0.2
        )

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "same.zip"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                threads = [
                    self.start_download(
                        explorer, url, dst_file, dst_dir
                    )
                    for url in (url_a, url_b)
                ]
                for thread in threads:
                    thread.join(20)
                    self.assertFalse(
                        thread.is_alive(),
                        "a download worker never returned",
                    )

            # Exactly one worker owns the destination and reports success.
            self.assertEqual(
                len(explorer.refreshed),
                1,
                f"two downloads both claimed {dst_file.name}:"
                f" {explorer.refreshed}",
            )

            # The other one is refused with a visible message.
            self.assertEqual(len(explorer.action.alerts), 1)
            self.assertEqual(explorer.action.alerts[0], EXISTS_MSG)

            # One complete payload, never a mix of the two transfers.
            written = dst_file.read_bytes()
            self.assertIn(written, (payload_a, payload_b))
            self.assertEqual(len(written), len(payload_a))
            self.assertEqual(
                sorted(p.name for p in dst_dir.iterdir()), [dst_file.name]
            )

    def test_a_failed_download_does_not_delete_another_workers_file(self):
        url_a = "https://example.invalid/a.zip"
        url_b = "https://example.invalid/b.zip"
        payload_a = b"complete file from the first worker"
        retriever = StubRetriever(
            {url_a: payload_a, url_b: OSError("connection reset")}
        )

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "same.zip"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                first = self.start_download(explorer, url_a, dst_file, dst_dir)
                first.join(20)
                self.assertFalse(first.is_alive())

                self.assertTrue(dst_file.exists())
                self.assertEqual(dst_file.read_bytes(), payload_a)

                second = self.start_download(
                    explorer, url_b, dst_file, dst_dir
                )
                second.join(20)
                self.assertFalse(second.is_alive())

            # The failed worker must not remove the file it never owned.
            self.assertTrue(
                dst_file.exists(),
                "a failed download deleted another worker's file",
            )
            self.assertEqual(dst_file.read_bytes(), payload_a)
            self.assertEqual(explorer.refreshed, [dst_dir])
            self.assertEqual(len(explorer.action.alerts), 1)

    def test_the_refused_download_never_reaches_the_network(self):
        url_a = "https://example.invalid/a.zip"
        url_b = "https://example.invalid/b.zip"
        retriever = StubRetriever(
            {url_a: b"first", url_b: b"second"}, delay=0.2
        )

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "same.zip"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                threads = [
                    self.start_download(explorer, url, dst_file, dst_dir)
                    for url in (url_a, url_b)
                ]
                for thread in threads:
                    thread.join(20)

            self.assertEqual(len(retriever.calls), 1)


class DownloadClaimTest(unittest.TestCase):
    """
    The worker's own O_EXCL claim is the only thing that decides who may
    write a destination, and a failed claim leaves nothing behind.
    """

    @staticmethod
    def open_fds():
        if not os.path.isdir("/proc/self/fd"):
            return None
        return sorted(os.listdir("/proc/self/fd"))

    def start_download(self, explorer, url, dst_file, dst_dir):
        thread = threading.Thread(
            target=run_download,
            args=(explorer, url, dst_file, dst_dir),
            daemon=True,
        )
        thread.start()
        return thread

    def test_a_claim_never_follows_a_symlink_and_leaks_no_descriptor(self):
        url = "https://example.invalid/report.pdf"
        retriever = StubRetriever({url: b"new bytes"})
        before = self.open_fds()
        if before is None:
            self.skipTest("/proc/self/fd is not available")

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "outside"
            outside.mkdir()
            target = outside / "real.pdf"
            target.write_bytes(b"keep me")
            dst_dir = root / "downloads"
            dst_dir.mkdir()
            dst_file = dst_dir / "report.pdf"
            dst_file.symlink_to(target)
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                thread = self.start_download(
                    explorer, url, dst_file, dst_dir
                )
                thread.join(20)
                self.assertFalse(
                    thread.is_alive(), "a download worker never returned"
                )

            after = self.open_fds()

            self.assertEqual(
                target.read_bytes(),
                b"keep me",
                "claiming the destination followed the symlink and overwrote"
                " the file it points at",
            )
            self.assertTrue(dst_file.is_symlink())
            self.assertEqual(os.readlink(dst_file), str(target))
            self.assertEqual(
                retriever.calls,
                [],
                "a destination that is already taken still reached the"
                " network",
            )
            self.assertEqual(explorer.action.alerts, [EXISTS_MSG])
            self.assertEqual(explorer.refreshed, [])
            self.assertEqual(
                after, before, "the claim leaked a descriptor"
            )

    def test_a_claim_that_fails_removes_only_its_own_partial(self):
        url_a = "https://example.invalid/a.zip"
        url_b = "https://example.invalid/b.zip"
        claimed = threading.Event()
        release = threading.Event()
        calls = []

        def slow_failure(url, dst_file):
            calls.append(url)
            Path(dst_file).write_bytes(b"partial bytes")
            claimed.set()
            release.wait(10)
            raise OSError("connection reset")

        def unexpected(url, dst_file):
            calls.append(url)
            Path(dst_file).write_bytes(b"second worker")
            return str(dst_file), None

        def retriever(url, dst_file):
            if url == url_a:
                return slow_failure(url, dst_file)
            return unexpected(url, dst_file)

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "same.zip"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                try:
                    first = self.start_download(
                        explorer, url_a, dst_file, dst_dir
                    )
                    self.assertTrue(
                        claimed.wait(10),
                        "the first worker never claimed the destination",
                    )

                    second = self.start_download(
                        explorer, url_b, dst_file, dst_dir
                    )
                    second.join(20)
                    self.assertFalse(second.is_alive())
                finally:
                    release.set()

                first.join(20)
                self.assertFalse(first.is_alive())

            self.assertEqual(
                calls, [url_a], "the refused worker still reached the network"
            )
            self.assertFalse(
                dst_file.exists(),
                "the failed worker left its partial file behind",
            )
            self.assertEqual(len(explorer.action.alerts), 2)
            self.assertIn(EXISTS_MSG, explorer.action.alerts)
            failures = [
                alert
                for alert in explorer.action.alerts
                if alert != EXISTS_MSG
            ]
            self.assertEqual(len(failures), 1)
            self.assertTrue(failures[0].startswith(FAILURE_PREFIX))
            self.assertIn("connection reset", failures[0])
            self.assertEqual(explorer.refreshed, [])


class DownloadSuccessTest(unittest.TestCase):
    """
    The success path still lands exactly on the sanitised name in the
    destination directory, and still refreshes the explorer afterwards.
    """

    def test_download_lands_on_the_exact_destination_path(self):
        url = "https://example.invalid/report.pdf"
        payload = b"%PDF-1.7 payload"

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "report.pdf"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request,
                    "urlretrieve",
                    StubRetriever({url: payload}),
                ),
            ):
                thread = threading.Thread(
                    target=run_download,
                    args=(explorer, url, dst_file, dst_dir),
                    daemon=True,
                )
                thread.start()
                thread.join(20)

            self.assertFalse(thread.is_alive())
            self.assertEqual(dst_file.read_bytes(), payload)
            self.assertEqual(explorer.refreshed, [dst_dir])
            self.assertEqual(explorer.action.alerts, [])
            self.assertEqual(
                sorted(p.name for p in dst_dir.iterdir()), ["report.pdf"]
            )


class DownloadFailureCleanupTest(unittest.TestCase):
    """
    A failed transfer still removes the partial file and still reports the
    existing message.
    """

    def test_a_failed_download_removes_its_own_partial_file(self):
        url = "https://example.invalid/broken.zip"
        retriever = StubRetriever({url: OSError("connection reset")})

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "broken.zip"
            explorer = StubExplorer()

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                thread = threading.Thread(
                    target=run_download,
                    args=(explorer, url, dst_file, dst_dir),
                    daemon=True,
                )
                thread.start()
                thread.join(20)

            self.assertFalse(thread.is_alive())
            self.assertEqual(list(dst_dir.iterdir()), [])
            self.assertEqual(len(explorer.action.alerts), 1)
            self.assertTrue(
                explorer.action.alerts[0].startswith(FAILURE_PREFIX)
            )
            self.assertIn("connection reset", explorer.action.alerts[0])
            self.assertEqual(explorer.refreshed, [])


class DropExistingDestinationTest(unittest.TestCase):
    """
    The main-loop check that refuses an existing destination is kept, so a
    drop never starts a worker that would have to overwrite the file.
    """

    def test_a_drop_on_an_existing_name_still_reports_it(self):
        url = "https://example.invalid/report.pdf"
        value = SimpleNamespace(get_uri=lambda: url)

        with TemporaryDirectory() as tmp:
            dst_dir = Path(tmp)
            dst_file = dst_dir / "report.pdf"
            dst_file.write_bytes(b"already here")
            explorer = StubExplorer()
            explorer.actual_path = dst_dir
            retriever = StubRetriever({url: b"new bytes"})

            with (
                mock.patch.object(explorer_module, "GLib", ImmediateGLib()),
                mock.patch.object(
                    urllib.request,
                    "urlopen",
                    lambda *args, **kwargs: HeadResponse(url),
                ),
                mock.patch.object(
                    urllib.request, "urlretrieve", retriever
                ),
            ):
                explorer_module.Explorer.drop_from_url(explorer, value)

            self.assertEqual(explorer.action.alerts, [EXISTS_MSG])
            self.assertEqual(retriever.calls, [])
            self.assertEqual(dst_file.read_bytes(), b"already here")


if __name__ == "__main__":
    unittest.main()
