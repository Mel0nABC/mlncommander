# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression tests for the hardening pass.

Every case here fails on the revision before the hardening commits:
rename escaping the directory, privileged commands accepting a shell
string, and a dead copy worker hanging the caller forever.
"""

import threading
import time
import unittest
from multiprocessing import Queue
from pathlib import Path
from queue import Empty
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from utilities import compression as compression_module  # noqa: E402
from utilities import my_copy_or_move as copy_module  # noqa: E402
from utilities.compression import CompressionManager  # noqa: E402
from utilities.file_manager import File_manager  # noqa: E402
from utilities.i18n import _ as tr  # noqa: E402
from utilities.my_copy_or_move import MyCopyMove  # noqa: E402
from utilities.rename import Rename_Logic  # noqa: E402


class RenameEscapeTest(unittest.TestCase):
    def test_refuses_to_leave_the_parent_directory(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            base.mkdir()
            target = base / "inside.txt"
            target.write_text("payload")

            result = Rename_Logic().rename(target, "../escaped.txt")

            self.assertFalse(result["status"])
            self.assertTrue(target.exists())
            self.assertFalse((Path(tmp) / "escaped.txt").exists())

    def test_renaming_to_the_same_name_is_a_noop(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_text("x")

            result = Rename_Logic().rename(target, "a.txt")

            self.assertTrue(result["status"])
            self.assertTrue(target.exists())

    def test_still_renames_a_valid_name(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_text("x")

            result = Rename_Logic().rename(target, "b.txt")

            self.assertTrue(result["status"])
            self.assertFalse(target.exists())
            self.assertEqual((Path(tmp) / "b.txt").read_text(), "x")

    def test_rejects_a_name_containing_a_separator(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_text("x")

            result = Rename_Logic().rename(target, "sub/b.txt")

            self.assertFalse(result["status"])
            self.assertTrue(target.exists())


class ExecuteCmdTest(unittest.TestCase):
    def test_rejects_a_shell_string_instead_of_splitting_it(self):
        # A string is what allowed "chmod ... ; something-else" to run
        result = File_manager().execute_cmd(None, "true", False)

        self.assertFalse(result["status"])

    def test_rejects_an_empty_vector(self):
        self.assertFalse(File_manager().execute_cmd(None, [], False)["status"])

    def test_runs_a_real_argument_vector(self):
        self.assertTrue(File_manager().execute_cmd(None, ["true"], False)["status"])

    def test_reports_a_failing_argument_vector(self):
        self.assertFalse(File_manager().execute_cmd(None, ["false"], False)["status"])

    def test_a_file_name_is_one_argument_not_shell_syntax(self):
        with TemporaryDirectory() as tmp:
            tricky = Path(tmp) / "a; touch injected"
            result = File_manager().execute_cmd(
                None, ["test", "-e", str(tricky)], False
            )

            self.assertFalse(result["status"])
            self.assertFalse((Path(tmp) / "injected").exists())


class CopyResultWaitTest(unittest.TestCase):
    def test_a_dead_worker_without_a_result_does_not_hang(self):
        from utilities.my_copy_or_move import MyCopyMove

        copier = MyCopyMove()
        copier.q = Queue()
        copier.thread_copy = threading.Thread(target=lambda: None)
        copier.thread_copy.start()
        copier.thread_copy.join()

        self.assertIsNone(copier.wait_copy_result())


class CopyWorkerNeverAnswersTest(unittest.TestCase):
    """
    A worker that stays alive but never posts a result (a network
    filesystem call that never returns) must not hang the transfer: the
    wait ends in a bounded time and the caller reports the failure.
    """

    def build_silent_copier(self) -> "MyCopyMove":
        copier = MyCopyMove()
        copier.q = Queue()
        release = threading.Event()
        self.addCleanup(release.set)
        copier.thread_copy = threading.Thread(
            target=release.wait, args=(60,), daemon=True
        )
        copier.thread_copy.start()
        return copier

    def test_the_wait_ends_in_bounded_time_when_the_worker_is_silent(self):
        copier = self.build_silent_copier()
        copier.RESULT_TIMEOUT = 0.3
        results = []

        waiter = threading.Thread(
            target=lambda: results.append(copier.wait_copy_result()),
            daemon=True,
        )
        waiter.start()
        waiter.join(15)

        self.assertFalse(
            waiter.is_alive(),
            "the wait never returned while its worker stayed alive",
        )
        self.assertEqual(results, [None])
        self.assertTrue(copier.thread_copy.is_alive())

    def test_copy_file_reports_the_stall_without_deleting_the_destination(self):
        copier = self.build_silent_copier()
        copier.RESULT_TIMEOUT = 0.3
        queued_alerts = []

        class RecordingGLib:
            def idle_add(self, callback, *args):
                queued_alerts.append((callback, args))
                return len(queued_alerts)

        outcomes = []
        release = threading.Event()
        self.addCleanup(release.set)
        with TemporaryDirectory() as tmp:
            src = Path(tmp) / "source.txt"
            src.write_text("payload")
            dst = Path(tmp) / "dest.txt"
            dst.write_text("partial")

            with (
                mock.patch.object(copy_module, "GLib", RecordingGLib()),
                # The worker starts, then hangs in a call that never returns.
                mock.patch.object(
                    copier,
                    "copy_file_worker",
                    lambda *args, **kwargs: release.wait(60),
                ),
            ):
                caller = threading.Thread(
                    target=lambda: outcomes.append(
                        copier.copy_file(src, dst)
                    ),
                    daemon=True,
                )
                caller.start()
                caller.join(20)

            self.assertFalse(
                caller.is_alive(),
                "copy_file hung on a silent worker instead of reporting it",
            )
            self.assertEqual(outcomes, [False])
            self.assertTrue(
                dst.exists(),
                "a stalled wait deleted a file its worker may still write",
            )

    def test_a_copy_that_keeps_writing_is_never_reported_as_stalled(self):
        copier = MyCopyMove()
        copier.q = Queue()
        copier.RESULT_TIMEOUT = 0.3
        finished = threading.Event()
        self.addCleanup(finished.set)

        with TemporaryDirectory() as tmp:
            dst = Path(tmp) / "growing.bin"
            dst.write_bytes(b"")
            copier.copy_destination = dst

            def worker():
                # Slow but progressing: total time is well past the timeout.
                for _ in range(12):
                    with dst.open("ab") as handle:
                        handle.write(b"x" * 4096)
                    time.sleep(0.1)
                copier.q.put({"ok": True, "error": None})
                finished.set()

            copier.thread_copy = threading.Thread(
                target=worker, daemon=True
            )
            copier.thread_copy.start()

            result = copier.wait_copy_result()

        self.assertEqual(result, {"ok": True, "error": None})
        self.assertFalse(copier.copy_wait_timed_out)

    def test_a_posted_result_still_ends_the_wait(self):
        copier = MyCopyMove()
        copier.q = Queue()
        release = threading.Event()
        self.addCleanup(release.set)

        def worker():
            release.wait(60)
            copier.q.put({"ok": True, "error": None})

        copier.thread_copy = threading.Thread(target=worker, daemon=True)
        copier.thread_copy.start()

        results = []
        waiter = threading.Thread(
            target=lambda: results.append(copier.wait_copy_result()),
            daemon=True,
        )
        waiter.start()
        release.set()
        waiter.join(15)

        self.assertFalse(waiter.is_alive())
        self.assertEqual(results, [{"ok": True, "error": None}])

    def test_cancelling_releases_the_wait_at_once(self):
        copier = self.build_silent_copier()
        copier.stop_all = True

        results = []
        waiter = threading.Thread(
            target=lambda: results.append(copier.wait_copy_result()),
            daemon=True,
        )
        waiter.start()
        waiter.join(10)

        # Released by the cancel latch, long before the default deadline.
        self.assertFalse(waiter.is_alive())
        self.assertEqual(results, [None])


class FakeSevenZip:
    """Replies `l` without sizes and `t` claiming a password."""

    def __call__(self, cmd, **kwargs):
        stderr = "password required" if cmd[1] == "t" else ""
        return SimpleNamespace(returncode=0, stdout="", stderr=stderr)


class NeverAnsweringWindow:
    """A password dialog that is built but never answered."""

    def __init__(self):
        self.asked_for = []

    def get_archivo_password(self, to_work, file):
        self.asked_for.append((to_work, file))


class AnsweringWindow:
    """A password dialog that answers at once."""

    PASSWORD = "correct-password"

    def get_archivo_password(self, to_work, file):
        to_work.put({"status": True, "msg": self.PASSWORD})


class SilentPasswordDialogTest(unittest.TestCase):
    """
    The extraction must post its result even when the password dialog never
    answers: the documented contract of `uncompress` is one posted result
    on every exit path.
    """

    def build_manager(self, window):
        # The real probe imports the application module, which builds a Tk
        # root; this test is about the password path, not binary discovery.
        with mock.patch.object(
            CompressionManager,
            "validate_7zip_installed",
            return_value="/usr/bin/7z",
        ):
            manager = CompressionManager(window)
        manager.PASSWORD_TIMEOUT = 0.3
        return manager

    def run_extraction(self, manager, tmp):
        archive = Path(tmp) / "secret.7z"
        archive.write_text("not really an archive")
        results = Queue()

        with mock.patch.object(
            compression_module,
            "subprocess",
            SimpleNamespace(run=FakeSevenZip()),
        ):
            extraction = threading.Thread(
                target=manager.uncompress,
                args=(archive, Path(tmp), results),
                daemon=True,
            )
            extraction.start()
            extraction.join(20)

        self.assertFalse(
            extraction.is_alive(),
            "the extraction blocked forever on the password read",
        )
        return results

    def test_a_password_dialog_that_never_answers_still_posts_a_result(self):
        window = NeverAnsweringWindow()
        manager = self.build_manager(window)

        with TemporaryDirectory() as tmp:
            results = self.run_extraction(manager, tmp)

            self.assertEqual(len(window.asked_for), 1)

            posted = results.get(timeout=5)
            self.assertFalse(posted["status"])
            self.assertEqual(
                posted["msg"], tr("Cancelado en la solicitud de contraseña")
            )
            with self.assertRaises(Empty):
                results.get(timeout=0.5)

    def test_an_answered_password_still_goes_on_to_extract(self):
        window = AnsweringWindow()
        manager = self.build_manager(window)
        extracted = {"status": True, "msg": "extracted"}

        with (
            TemporaryDirectory() as tmp,
            mock.patch.object(
                CompressionManager,
                "uncompress_file_with_7z",
                return_value=extracted,
            ) as extract,
        ):
            results = self.run_extraction(manager, tmp)

            self.assertEqual(extract.call_args.args[2], AnsweringWindow.PASSWORD)
            self.assertEqual(results.get(timeout=5), extracted)
            with self.assertRaises(Empty):
                results.get(timeout=0.5)



if __name__ == "__main__":
    unittest.main()
