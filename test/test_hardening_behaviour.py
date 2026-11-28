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
import unittest
from multiprocessing import Queue
from pathlib import Path
from tempfile import TemporaryDirectory

import gi

gi.require_version("Gtk", "4.0")

from utilities.file_manager import File_manager  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
