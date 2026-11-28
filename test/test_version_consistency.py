# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
The version shown in the About window must match the version the changelog
publishes. It used to be typed into the dialog and drifted from the releases.

This reads the source instead of importing it, so it runs without a display.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "App.py"
ABOUT = ROOT / "views" / "menu_bar" / "help" / "about.py"
CHANGELOG = ROOT / "CHANGELOG"


def app_version() -> str:
    match = re.search(
        r'^APP_VERSION\s*=\s*"([^"]+)"', APP.read_text(), re.MULTILINE
    )
    if match is None:
        raise AssertionError("App.py has no APP_VERSION constant")
    return match.group(1)


class VersionConsistencyTest(unittest.TestCase):
    def test_the_version_looks_like_a_release(self):
        version = app_version()
        self.assertRegex(version, r"^\d+\.\d+(\.\d+)?$")

    def test_the_changelog_publishes_this_version(self):
        version = app_version()
        changelog = CHANGELOG.read_text()
        headings = [
            line.lstrip("# ").strip().lower()
            for line in changelog.splitlines()
            if line.startswith("#")
        ]
        self.assertIn(
            f"v{version}".lower(),
            headings,
            f"CHANGELOG has no section for v{version}: {headings}",
        )

    def test_the_about_window_does_not_hardcode_a_version(self):
        about = ABOUT.read_text()
        literal = re.search(r'Versión:\s*(\d+\.\d+(?:\.\d+)?)', about)
        self.assertIsNone(
            literal,
            "about.py hardcodes a version instead of using App.APP_VERSION",
        )
        self.assertIn(
            "App.APP_VERSION",
            about,
            "about.py does not reference App.APP_VERSION",
        )


if __name__ == "__main__":
    unittest.main()
