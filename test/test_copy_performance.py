# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression tests for copy performance.

Copying over a CIFS share used to be slow for three separate reasons: the
copy let `shutil.copy` hand the file to the kernel with sendfile instead of
staging it through a buffered loop (276-284 MB/s against 776-806 MB/s on
that share), the progress loop re-listed both panels in a tight loop, and
one panel was re-listed twice per copy, once synchronously at close. These
tests pin the three fixes through the public behaviour of `MyCopyMove` with
stubbed windows, explorers and listings: no network and no GTK display are
needed.
"""

import asyncio
import builtins
import io
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from utilities import my_copy_or_move as copy_module  # noqa: E402
from utilities.my_copy_or_move import MyCopyMove  # noqa: E402
from views.pop_up_windows import (  # noqa: E402
    transfering_data as transfering_module,
)
from views.pop_up_windows.transfering_data import Transfering  # noqa: E402

MIB = 1024 * 1024


class InlineGLib:
    """Run idle callbacks immediately: there is no main loop headless."""

    @staticmethod
    def idle_add(callback, *args, **kwargs):
        callback(*args, **kwargs)
        return 0


class RecordingGLib:
    """Queue idle callbacks so a test can tell what ran synchronously."""

    def __init__(self):
        self.pending = []

    def idle_add(self, callback, *args, **kwargs):
        self.pending.append((callback, args, kwargs))
        return len(self.pending)

    def run_pending(self):
        pending, self.pending = self.pending, []
        for callback, args, kwargs in pending:
            callback(*args, **kwargs)
        return len(pending)


class CountingDestination:
    """
    File object wrapper that records how the copy writes the data.

    `fileno()` refuses, which is how `shutil` itself detects that a
    destination is not a regular file it can hand to the kernel: the copy
    then goes through Python-level writes, which is the staging buffer this
    test measures.
    """

    def __init__(self, handle, on_write=None):
        self._handle = handle
        self._on_write = on_write
        self.writes = []

    def write(self, data):
        self.writes.append(len(data))
        if self._on_write is not None:
            self._on_write(len(self.writes))
        return self._handle.write(data)

    def fileno(self):
        raise io.UnsupportedOperation("not a regular destination file")

    def __getattr__(self, name):
        return getattr(self._handle, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return self._handle.__exit__(*exc_info)


class FakeActions:
    def __init__(self):
        self.alerts = []
        self.focused = []

    def show_msg_alert(self, parent, message):
        self.alerts.append(message)

    def set_explorer_to_focused(self, explorer, win=None):
        self.focused.append(explorer)


class FakeExplorer:
    """Explorer stub counting the panel reloads a copy triggers."""

    def __init__(self, path, name="explorer_1"):
        self.actual_path = Path(path)
        self.name = name
        self.log_lines = []
        self.refreshes = []

    def insert_log_line(self, *args):
        self.log_lines.append(args)

    def load_new_path(self, path, store=None):
        self.refreshes.append(Path(path))


class FakeTransferingWindow:
    """Transfer window stub without widgets; keeps the real close body."""

    def __init__(self, src_explorer=None, dst_explorer=None, win=None):
        self.src_explorer = src_explorer
        self.dst_explorer = dst_explorer
        self.win = win
        self.src_info = None
        self.dst_info = None
        self.actions = FakeActions()
        self.updates = []
        self.finish_calls = 0
        self.destroyed = False
        self.backgrounded = False

    def set_labels(self, src_info, dst_info):
        self.src_info = Path(src_info)
        self.dst_info = Path(dst_info)

    def update_labels(self, src_size_text, dst_size_text):
        self.updates.append((str(src_size_text), str(dst_size_text)))

    def present(self):
        pass

    def to_background(self, button=None):
        self.backgrounded = True

    def finish_background(self):
        pass

    def destroy(self):
        self.destroyed = True

    def on_finish_close(self):
        self.finish_calls += 1
        # The production body, so its behaviour is what the test sees.
        Transfering.on_finish_close(self)


class CountingFileManager:
    """File_manager stub that counts directory listings."""

    def __init__(self):
        self.calls = []
        self.on_list = None
        self.lock = threading.Lock()

    def get_path_list(self, path):
        with self.lock:
            self.calls.append(Path(path))
        if self.on_list is not None:
            self.on_list(Path(path))
        return ["entry"]


class CopyTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(copy_module, "GLib", InlineGLib())
        patcher.start()
        self.addCleanup(patcher.stop)

    def build_copier(self, root=None):
        copier = MyCopyMove()
        copier.action = FakeActions()
        copier.parent = SimpleNamespace()
        copier.action_to_exec = "copiar"
        copier.action_copy = True
        copier.duplicate = False
        copier.stop_all = False
        copier.response_dic = {}
        copier.overwrite_response = None
        copier.explorer_src = FakeExplorer(root or Path("/"))
        copier.explorer_dst = FakeExplorer(root or Path("/"))
        return copier

    def patch_writes(self, destination, on_write=None):
        """Record the writes the copy issues against `destination`."""
        real_open = builtins.open
        captured = {}

        def fake_open(file, mode="r", *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            try:
                is_destination = Path(file) == Path(destination)
            except TypeError:
                is_destination = False
            if is_destination and "w" in str(mode):
                wrapper = CountingDestination(handle, on_write)
                captured["wrapper"] = wrapper
                return wrapper
            return handle

        patcher = mock.patch("builtins.open", fake_open)
        patcher.start()
        self.addCleanup(patcher.stop)
        return captured


class LargeBufferCopyTest(CopyTestCase):
    def test_a_file_copy_uses_few_large_writes(self):
        size = 6 * MIB
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source.bin"
            src.write_bytes(b"s" * size)
            src.chmod(0o640)
            dst = root / "dest.bin"
            copier = self.build_copier(root)
            captured = self.patch_writes(dst)

            self.assertTrue(copier.copy_file(src, dst))

            self.assertEqual(dst.read_bytes(), src.read_bytes())
            self.assertEqual(dst.stat().st_mode & 0o777, 0o640)
            writes = captured["wrapper"].writes
            self.assertLessEqual(
                len(writes),
                3,
                f"{size // MIB} MiB copied with {len(writes)} write calls:"
                f" the staging buffer is too small",
            )
            self.assertGreaterEqual(
                max(writes),
                2 * MIB,
                f"largest write was {max(writes)} bytes: the staging buffer"
                " is too small",
            )

    def test_cancelling_a_copy_mid_file_removes_only_its_partial_file(self):
        """Cancelling still ends with no destination and no bystander lost.

        Cancellation is cooperative (`stop_all`), so the worker may finish
        the chunk it is writing; the copy must still end without a
        destination file and must never touch anything else in the folder.
        """
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "big.bin"
            src.write_bytes(b"b" * (6 * MIB))
            dst_dir = root / "to"
            dst_dir.mkdir()
            dst = dst_dir / "big.bin"
            bystander = dst_dir / "keep-me.txt"
            bystander.write_text("mine")
            src_panel = FakeExplorer(root, "explorer_1")
            dst_panel = FakeExplorer(dst_dir, "explorer_2")
            window = FakeTransferingWindow(src_panel, dst_panel)
            copier = self.build_copier(root)
            copier.transfering_window = window
            copier.explorer_src = src_panel
            copier.explorer_dst = dst_panel
            # A finished progress thread: this test is about the copy and its
            # cleanup, not about the loop that the close path stops.
            copier.thread_update_dialog = threading.Thread(
                target=lambda: None
            )
            copier.thread_update_dialog.start()
            copier.thread_update_dialog.join()

            def stop_after_first_write(_count):
                copier.stop_all = True

            self.patch_writes(dst, stop_after_first_write)

            copier.iterate_folders(
                copier.parent, [src], dst_dir, src_panel, dst_panel, False
            )

            self.assertFalse(
                dst.exists(), "a cancelled copy left its partial file behind"
            )
            self.assertEqual(bystander.read_text(), "mine")
            self.assertFalse(
                any(line[0] == "COPIED" for line in src_panel.log_lines),
                "a cancelled copy was logged as copied:"
                f" {src_panel.log_lines}",
            )
            self.assertEqual(window.finish_calls, 1)

    def test_a_failed_copy_removes_only_its_partial_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "big.bin"
            src.write_bytes(b"b" * (6 * MIB))
            dst = root / "big-copy.bin"
            bystander = root / "keep-me.txt"
            bystander.write_text("mine")
            copier = self.build_copier(root)

            def fail_on_first_write(_count):
                raise OSError("network gone")

            self.patch_writes(dst, fail_on_first_write)

            self.assertFalse(copier.copy_file(src, dst))

            self.assertFalse(dst.exists())
            self.assertEqual(bystander.read_text(), "mine")
            self.assertTrue(
                any(
                    "network gone" in str(alert)
                    for alert in copier.action.alerts
                ),
                f"the failure was not reported: {copier.action.alerts}",
            )


class ProgressLoopTest(CopyTestCase):
    def start_loop(self, copier, listings, glib):
        """Run the production progress loop in its own thread."""
        patcher = mock.patch.object(
            copy_module, "File_manager", lambda: listings
        )
        patcher_glib = mock.patch.object(copy_module, "GLib", glib)
        patcher.start()
        patcher_glib.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(patcher_glib.stop)

        copier.progress_on = True
        thread = threading.Thread(
            target=copier.update_dialog_transfering,
            args=(copier.parent,),
            name="progress-loop-test",
            daemon=True,
        )
        # The production close path joins that attribute when present.
        copier.thread_update_dialog = thread
        thread.start()
        self.addCleanup(self.stop_loop, copier, thread)
        return thread

    def stop_loop(self, copier, thread):
        copier.progress_on = False
        tick = getattr(copier, "progress_tick", None)
        if tick is not None:
            tick.set()
        thread.join(15)

    def test_the_progress_loop_is_throttled_and_does_not_list_while_copying(
        self,
    ):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source.bin"
            src.write_bytes(b"s" * (2 * MIB))
            dst = root / "dest.bin"
            dst.write_bytes(b"d" * (1 * MIB))
            window = FakeTransferingWindow()
            copier = self.build_copier(root)
            copier.transfering_window = window
            window.set_labels(src, dst)
            listings = CountingFileManager()

            thread = self.start_loop(copier, listings, InlineGLib())
            try:
                # A file is being copied for the whole measurement.
                copy_state = getattr(copier, "copy_in_progress", None)
                if copy_state is not None:
                    copy_state.set()
                time.sleep(2.0)
                updates = len(window.updates)
            finally:
                self.stop_loop(copier, thread)

            self.assertFalse(
                thread.is_alive(), "the progress loop kept running"
            )
            self.assertLessEqual(
                len(listings.calls),
                2,
                f"{len(listings.calls)} directory listings in 2 s of copying"
                f" for {updates} progress updates: still a per-iteration"
                " listing",
            )
            self.assertGreaterEqual(
                updates,
                3,
                "the transfer window stopped showing progress",
            )
            self.assertLessEqual(
                updates,
                8,
                f"{updates} progress updates in 2 s: the loop has no pause",
            )
            self.assertTrue(
                window.updates,
                "no progress was published at all",
            )
            self.assertEqual(
                {size for _src, size in window.updates},
                {str(dst.stat().st_size)},
                "progress was not derived from the destination size",
            )

    def test_closing_the_window_never_waits_for_a_listing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "source.bin"
            src.write_bytes(b"s" * MIB)
            dst = root / "dest.bin"
            dst.write_bytes(b"d")
            window = FakeTransferingWindow(
                FakeExplorer(root), FakeExplorer(root)
            )
            copier = self.build_copier(root)
            copier.transfering_window = window
            window.set_labels(src, dst)
            copier.PROGRESS_LIST_INTERVAL = 0.05

            listing_started = threading.Event()
            release_listing = threading.Event()
            listings = CountingFileManager()
            listings.on_list = lambda _path: (
                listing_started.set(),
                release_listing.wait(10),
            )

            thread = self.start_loop(copier, listings, InlineGLib())
            try:
                self.assertTrue(
                    listing_started.wait(10),
                    "the progress loop never checked the directories",
                )

                started = time.monotonic()
                copier.close_dialog_transfering_proccess()
                elapsed = time.monotonic() - started
            finally:
                release_listing.set()
                self.stop_loop(copier, thread)

            self.assertLess(
                elapsed,
                0.5,
                "closing the transfer window blocked the caller for"
                f" {elapsed:.2f} s inside a directory listing",
            )
            self.assertGreaterEqual(
                window.finish_calls, 1, "the transfer window was never closed"
            )


class PanelRefreshTest(CopyTestCase):
    def run_copy(
        self,
        copier,
        parent,
        selected_items,
        dst_dir,
        src,
        dst,
        window,
        action_copy=True,
    ):
        """Drive one copy through the public coroutine with stub dialogs."""

        async def accept_selection(*_args, **_kwargs):
            return True

        async def transfer_dialog(_parent, self=copier):
            self.transfering_window = window
            self.iterator_thread.start()
            self.iterator_thread.join(60)
            return True

        copier.action_copy = action_copy
        copier.explorer_src = src
        copier.explorer_dst = dst
        with (
            mock.patch.object(copier, "create_dialog_selected_for_copy_move",
                              accept_selection),
            mock.patch.object(copier, "create_dialog_transfering",
                              transfer_dialog),
        ):
            asyncio.run(
                copier.copy_proccess(
                    parent, selected_items, dst_dir, src, dst, False
                )
            )

        copier.progress_on = False
        tick = getattr(copier, "progress_tick", None)
        if tick is not None:
            tick.set()
        updater = getattr(copier, "thread_update_dialog", None)
        if updater is not None:
            updater.join(15)
            self.assertFalse(
                updater.is_alive(), "the progress loop outlived the copy"
            )

    def test_a_copy_refreshes_each_panel_once_and_shows_the_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "from"
            src_dir.mkdir()
            dst_dir = root / "to"
            dst_dir.mkdir()
            payload = src_dir / "document.bin"
            payload.write_bytes(b"z" * (2 * MIB))

            src = FakeExplorer(src_dir, "explorer_1")
            dst = FakeExplorer(dst_dir, "explorer_2")
            window = FakeTransferingWindow(src, dst)
            copier = self.build_copier(root)
            listings = CountingFileManager()

            with mock.patch.object(
                copy_module, "File_manager", lambda: listings
            ):
                self.run_copy(
                    copier,
                    SimpleNamespace(),
                    [payload],
                    dst_dir,
                    src,
                    dst,
                    window,
                )

            self.assertTrue((dst_dir / "document.bin").exists())
            self.assertEqual(
                src.refreshes,
                [src_dir],
                f"the source panel was refreshed {len(src.refreshes)} times",
            )
            self.assertEqual(
                dst.refreshes,
                [dst_dir],
                f"the destination panel was refreshed"
                f" {len(dst.refreshes)} times",
            )
            self.assertTrue(
                any(line[0] == "COPIED" for line in src.log_lines),
                f"the copy wrote no log line: {src.log_lines}",
            )
            self.assertEqual(window.finish_calls, 1)
            self.assertTrue(
                copier.thread_update_dialog.daemon,
                "a hung directory listing would outlive the application",
            )

    def test_a_move_whose_source_empties_refreshes_the_source_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "from"
            src_dir.mkdir()
            dst_dir = root / "to"
            dst_dir.mkdir()
            payload = src_dir / "document.bin"
            payload.write_bytes(b"z" * (1 * MIB))

            src = FakeExplorer(src_dir, "explorer_1")
            dst = FakeExplorer(dst_dir, "explorer_2")
            window = FakeTransferingWindow(src, dst)
            copier = self.build_copier(root)
            copier.action_to_exec = "mover"
            listings = CountingFileManager()

            with mock.patch.object(
                copy_module, "File_manager", lambda: listings
            ):
                self.run_copy(
                    copier,
                    SimpleNamespace(),
                    [payload],
                    dst_dir,
                    src,
                    dst,
                    window,
                    action_copy=False,
                )

            self.assertFalse(payload.exists())
            self.assertTrue((dst_dir / "document.bin").exists())
            self.assertEqual(
                src.refreshes,
                [root],
                "an emptied source must be shown once, at its parent",
            )
            self.assertEqual(dst.refreshes, [dst_dir])

    def test_closing_the_transfer_window_does_not_list_the_panel_itself(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = FakeExplorer(root, "explorer_1")
            dst = FakeExplorer(root / "to", "explorer_2")
            window = FakeTransferingWindow(src, dst)
            recorder = RecordingGLib()

            with mock.patch.object(transfering_module, "GLib", recorder):
                window.on_finish_close()

            self.assertEqual(
                dst.refreshes,
                [],
                "closing the transfer window listed the panel synchronously"
                " on the calling thread",
            )
            self.assertEqual(
                recorder.pending,
                [],
                "closing the transfer window scheduled a panel listing: the"
                " copy owns the single refresh per panel",
            )
            self.assertEqual(recorder.run_pending(), 0)
            self.assertTrue(window.destroyed)
            self.assertEqual(window.actions.focused, [src])


if __name__ == "__main__":
    unittest.main()
