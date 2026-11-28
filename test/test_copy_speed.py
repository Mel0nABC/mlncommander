# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
The copy speed shown in the transfer window must be a rate: bytes moved
per second. These tests drive `Transfering.update_labels` with known byte
counts and a controlled clock.
"""
import unittest
from pathlib import Path
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from views.pop_up_windows import transfering_data as td  # noqa: E402

MIB = 1024 * 1024


class FakeClock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now


def build_window():
    window = td.Transfering.__new__(td.Transfering)
    window.src_size = 0
    window.dst_size = 0
    window.old_dst_size = 0
    window.time_file = None
    window.last_speed_time = None
    window.src_info = Path("/tmp/source.bin")
    window.dst_info = Path("/tmp/dest.bin")
    window.texts = {}
    window.fractions = []

    class Label:
        def set_text(self, text):
            window.texts["value"] = text

    window.lbl_src = Label()
    window.lbl_dst = Label()
    window.lbl_size = Label()

    class Progress:
        def set_fraction(self, value):
            window.fractions.append(value)

    window.progress = Progress()
    return window


class CopySpeedTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.patch = mock.patch.object(td, "time", self.clock)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.window = build_window()

    def shown_speed(self):
        text = self.window.texts["value"]
        self.assertIn(
            "Mbytes/s", text, f"no speed was shown, the label says {text!r}"
        )
        return float(text.split()[0])

    def test_speed_is_bytes_per_second_regardless_of_the_interval(self):
        """10 MiB in one second is 10 MiB/s, not the size of one update."""
        src = 50 * MIB
        for seconds, dst in ((0, 0), (1, 10 * MIB), (2, 20 * MIB)):
            self.clock.now = seconds
            self.window.update_labels(str(src), str(dst))

        self.assertAlmostEqual(self.shown_speed(), 10.0, delta=0.05)

        # A faster refresh must not change the reported rate.
        self.clock.now = 2.5
        self.window.update_labels(str(src), str(25 * MIB))
        self.assertAlmostEqual(self.shown_speed(), 10.0, delta=0.05)

    def test_a_slow_copy_reports_its_real_rate(self):
        """2 MiB per second must read 2, not 4."""
        src = 50 * MIB
        self.clock.now = 0
        self.window.update_labels(str(src), str(0))
        self.clock.now = 1
        self.window.update_labels(str(src), str(2 * MIB))

        self.assertAlmostEqual(self.shown_speed(), 2.0, delta=0.05)

    def test_a_new_file_never_shows_a_negative_speed(self):
        """When the next file starts its counter begins at zero again."""
        src = 50 * MIB
        self.clock.now = 0
        self.window.update_labels(str(src), str(0))
        self.clock.now = 1
        self.window.update_labels(str(src), str(10 * MIB))
        self.assertAlmostEqual(self.shown_speed(), 10.0, delta=0.05)

        self.clock.now = 2
        self.window.set_labels(
            Path("/tmp/second.bin"), Path("/tmp/second-dst.bin")
        )
        self.window.update_labels(str(src), str(0))

        self.assertNotIn("-", self.window.texts["value"])

    def test_an_empty_file_does_not_divide_by_zero(self):
        """A zero byte file must not raise inside the update."""
        for seconds in (0, 1):
            self.clock.now = seconds
            self.window.update_labels(str(0), str(0))

        self.assertEqual(self.window.fractions, [0.0, 0.0])

    def test_a_stalled_copy_reports_waiting_not_a_false_rate(self):
        """No bytes moved means `Espere ...`, never a stale number."""
        src = 50 * MIB
        self.clock.now = 0
        self.window.update_labels(str(src), str(0))
        self.clock.now = 1
        self.window.update_labels(str(src), str(5 * MIB))
        self.assertAlmostEqual(self.shown_speed(), 5.0, delta=0.05)

        self.clock.now = 2
        self.window.update_labels(str(src), str(5 * MIB))

        self.assertNotIn("Mbytes/s", self.window.texts["value"])

    def test_the_progress_fraction_never_exceeds_one(self):
        """A destination larger than the source must not overshoot."""
        src = 10 * MIB
        self.clock.now = 0
        self.window.update_labels(str(src), str(0))
        self.clock.now = 1
        self.window.update_labels(str(src), str(12 * MIB))

        self.assertLessEqual(max(self.window.fractions), 1.0)


if __name__ == "__main__":
    unittest.main()
