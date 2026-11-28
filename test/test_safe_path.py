# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression tests for name and path validation.

These rules are what stops a rename or a server-provided download name
from leaving the directory the user is working in.
"""

import unittest
from pathlib import Path

from utilities.safe_path import (
    is_safe_file_name,
    safe_child,
    sanitize_download_name,
)


class IsSafeFileNameTest(unittest.TestCase):
    def test_accepts_plain_names(self):
        for name in ("report.pdf", "a b.txt", "ñandú.md", ".hidden"):
            with self.subTest(name=name):
                self.assertTrue(is_safe_file_name(name))

    def test_rejects_traversal_and_separators(self):
        for name in (
            "",
            "   ",
            ".",
            "..",
            "../x",
            "a/b",
            "/etc/passwd",
            "a\x00b",
        ):
            with self.subTest(name=name):
                self.assertFalse(is_safe_file_name(name))

    def test_backslash_is_not_a_separator_on_linux(self):
        # Callers that accept server-provided names normalize it first
        # (sanitize_download_name does); rejecting it here would refuse
        # legitimate Linux file names.
        self.assertTrue(is_safe_file_name("..\\x"))

    def test_rejects_values_that_are_not_names(self):
        self.assertFalse(is_safe_file_name(None))
        self.assertFalse(is_safe_file_name(Path("x")))
        self.assertFalse(is_safe_file_name(7))

    def test_rejects_overlong_names(self):
        self.assertFalse(is_safe_file_name("a" * 256))


class SafeChildTest(unittest.TestCase):
    def test_joins_a_safe_name(self):
        self.assertEqual(
            safe_child(Path("/tmp/base"), "a.txt"),
            Path("/tmp/base/a.txt"),
        )

    def test_refuses_to_escape_the_base(self):
        self.assertIsNone(safe_child(Path("/tmp/base"), "../etc/passwd"))
        self.assertIsNone(safe_child(Path("/tmp/base"), "/etc/passwd"))


class SanitizeDownloadNameTest(unittest.TestCase):
    def test_strips_directories_from_a_hostile_header(self):
        self.assertEqual(sanitize_download_name("../../.bashrc"), ".bashrc")

    def test_strips_quotes(self):
        self.assertEqual(sanitize_download_name('"report.pdf"'), "report.pdf")

    def test_decodes_percent_encoded_separators(self):
        self.assertEqual(sanitize_download_name("UTF-8''%2e%2e%2fx"), "x")

    def test_falls_back_to_the_url_name(self):
        self.assertEqual(
            sanitize_download_name("..", "archive.zip"), "archive.zip"
        )

    def test_gives_up_when_nothing_is_usable(self):
        self.assertIsNone(sanitize_download_name("..", "../evil"))


if __name__ == "__main__":
    unittest.main()
