# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression tests from independent verification of T17.

They pin the rules the implementation report does not cover: the paced
progress loop lists at most once per PROGRESS_LIST_INTERVAL and never while
a file is written, a close queues at most one update for a window that is
already gone, the destination panel navigated away is not reloaded, and a
lost mount between files still produces the network-loss dialog. No display
and no network are needed.
"""

import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from utilities import my_copy_or_move as cm  # noqa: E402
from utilities.my_copy_or_move import MyCopyMove  # noqa: E402

MIB = 1024 * 1024


class InlineGLib:
    @staticmethod
    def idle_add(callback, *args, **kwargs):
        callback(*args, **kwargs)
        return 0


class RecordingGLib:
    def __init__(self):
        self.pending = []

    def idle_add(self, callback, *args, **kwargs):
        self.pending.append((callback, args, kwargs))
        return len(self.pending)


class Actions:
    def __init__(self):
        self.alerts = []

    def show_msg_alert(self, parent, message):
        self.alerts.append(str(message))

    def set_explorer_to_focused(self, explorer, win=None):
        pass


class Explorer:
    def __init__(self, path, name="explorer_1"):
        self.actual_path = Path(path)
        self.name = name
        self.refreshes = []

    def insert_log_line(self, *args):
        pass

    def load_new_path(self, path, store=None):
        self.refreshes.append(Path(path))


class Window:
    def __init__(self, src, dst):
        self.src_explorer, self.dst_explorer = src, dst
        self.win = None
        self.src_info = self.dst_info = None
        self.actions = Actions()
        self.destroyed = False
        self.updates = 0
        self.finish_calls = 0

    def set_labels(self, src_info, dst_info):
        self.src_info, self.dst_info = Path(src_info), Path(dst_info)

    def update_labels(self, src_size, dst_size):
        self.updates += 1

    def on_finish_close(self):
        self.finish_calls += 1
        self.destroyed = True

    def destroy(self):
        self.destroyed = True

    def finish_background(self):
        pass


class Listings:
    """File_manager stub counting the directory listings of the loop."""

    def __init__(self, result=True):
        self.calls = []
        self.result = result

    def get_path_list(self, path):
        self.calls.append(Path(path))
        return self.result


class LoopTestCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cm, "GLib", InlineGLib())
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self, root, glib=None):
        copier = MyCopyMove()
        copier.action = Actions()
        copier.parent = SimpleNamespace()
        copier.action_to_exec = "copiar"
        copier.explorer_src = Explorer(root)
        copier.explorer_dst = Explorer(root)
        return copier

    def start_loop(self, copier):
        copier.progress_on = True
        thread = threading.Thread(
            target=copier.update_dialog_transfering,
            args=(copier.parent,),
            daemon=True,
        )
        copier.thread_update_dialog = thread
        thread.start()
        self.addCleanup(self.stop_loop, copier, thread)
        return thread

    def stop_loop(self, copier, thread):
        copier.progress_on = False
        copier.progress_tick.set()
        thread.join(20)


class ProgressPacingTest(LoopTestCase):
    def test_listings_are_capped_and_silent_while_a_file_is_written(self):
        """S22: at most one listing per interval, none during a write."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "s.bin"
            src.write_bytes(b"s" * 100)
            dst = root / "d.bin"
            dst.write_bytes(b"d" * 10)
            glib = RecordingGLib()
            listings = Listings()
            with mock.patch.object(cm, "GLib", glib), \
                    mock.patch.object(cm, "File_manager", lambda: listings):
                copier = self.build(root)
                window = Window(Explorer(root), Explorer(root))
                copier.transfering_window = window
                window.set_labels(src, dst)
                copier.PROGRESS_LIST_INTERVAL = 0.2
                thread = self.start_loop(copier)
                time.sleep(1.1)
                copying_calls = len(listings.calls)
                copier.copy_in_progress.set()
                time.sleep(1.1)
                writing_calls = len(listings.calls)
                window.destroyed = True
                self.stop_loop(copier, thread)
        self.assertLessEqual(
            copying_calls,
            8,
            f"{copying_calls} listings in 1.1 s at a 0.2 s cap: not capped",
        )
        self.assertGreaterEqual(copying_calls, 1, "the loop never listed")
        self.assertEqual(
            writing_calls,
            copying_calls,
            "the progress loop listed the directories while a file was being"
            " written",
        )

    def test_a_lost_mount_between_files_still_reports_the_network_loss(self):
        """S22: a listing failure between files keeps its user-visible outcome."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "s.bin"
            src.write_bytes(b"s" * 100)
            dst = root / "d.bin"
            dst.write_bytes(b"d")
            glib = RecordingGLib()
            listings = Listings(result=False)
            with mock.patch.object(cm, "GLib", glib), \
                    mock.patch.object(cm, "File_manager", lambda: listings):
                copier = self.build(root)
                src_panel = Explorer(root)
                dst_panel = Explorer(root)
                copier.explorer_src, copier.explorer_dst = src_panel, dst_panel
                window = Window(src_panel, dst_panel)
                copier.transfering_window = window
                window.set_labels(src, dst)
                copier.PROGRESS_LIST_INTERVAL = 0.1
                thread = self.start_loop(copier)
                time.sleep(0.6)
                self.stop_loop(copier, thread)
                glib.pending and [cb(*a, **k) for cb, a, k in glib.pending]
        self.assertEqual(len(copier.action.alerts), 1, copier.action.alerts)
        # The wording follows the locale; the destination path does not.
        self.assertIn(str(dst), copier.action.alerts[0])
        self.assertTrue(copier.stop_all)
        self.assertEqual(
            src_panel.refreshes + dst_panel.refreshes,
            [Path("/"), Path("/")],
            "a lost mount must send each affected panel to / exactly once",
        )


class ClosePathTest(LoopTestCase):
    def test_close_queues_at_most_one_update_for_a_gone_window(self):
        """S23: no join on close, and at most the pre-existing stale update."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            glib = RecordingGLib()
            with mock.patch.object(cm, "GLib", glib):
                copier = self.build(root)
                window = Window(Explorer(root), Explorer(root))
                copier.transfering_window = window
                stale = []

                class VanishingSource:
                    calls = 0

                    def stat(self):
                        if VanishingSource.calls == 0:
                            VanishingSource.calls = 1
                            copier.close_dialog_transfering_proccess()
                        stale.append(window.destroyed)
                        return Path(__file__).stat()

                window.src_info = VanishingSource()
                window.dst_info = None
                copier.progress_on = True
                thread = threading.Thread(
                    target=copier.update_dialog_transfering,
                    args=(copier.parent,),
                    daemon=True,
                )
                copier.thread_update_dialog = thread
                started = time.monotonic()
                thread.start()
                thread.join(10)
                elapsed = time.monotonic() - started
        self.assertTrue(window.destroyed)
        self.assertEqual(window.finish_calls, 1)
        self.assertLess(elapsed, 1.0, "the close path waited for the loop")
        self.assertFalse(thread.is_alive(), "the progress loop outlived close")
        self.assertTrue(thread.daemon)
        queued = [cb.__name__ for cb, _a, _k in glib.pending]
        self.assertLessEqual(
            queued.count("update_labels"),
            1,
            f"close queued {queued}: more than the accepted stale update",
        )


class RefreshDisciplineTest(LoopTestCase):
    def test_a_navigated_away_destination_panel_is_not_reloaded(self):
        """S23: one refresh per panel, and none for a panel the user moved."""
        import asyncio

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "from"
            src_dir.mkdir()
            dst_dir = root / "to"
            dst_dir.mkdir()
            payload = src_dir / "f.bin"
            payload.write_bytes(b"z" * MIB)
            src_panel = Explorer(src_dir, "explorer_1")
            dst_panel = Explorer(dst_dir, "explorer_2")
            window = Window(src_panel, dst_panel)
            copier = self.build(root)
            copier.action_copy = True
            copier.explorer_src, copier.explorer_dst = src_panel, dst_panel

            async def accept(*_args, **_kwargs):
                return True

            async def transfer(_parent, self=copier):
                self.transfering_window = window
                self.iterator_thread.start()
                self.iterator_thread.join(120)
                return True

            original_log = src_panel.insert_log_line

            def navigate_away(*args):
                original_log(*args)
                dst_panel.actual_path = root

            src_panel.insert_log_line = navigate_away
            with mock.patch.object(copier,
                                   "create_dialog_selected_for_copy_move",
                                   accept), \
                    mock.patch.object(copier, "create_dialog_transfering",
                                      transfer), \
                    mock.patch.object(cm, "File_manager", lambda: Listings()):
                asyncio.run(copier.copy_proccess(
                    copier.parent, [payload], dst_dir,
                    src_panel, dst_panel, False))
                copier.progress_on = False
                copier.progress_tick.set()
                copier.thread_update_dialog.join(20)
            self.assertTrue((dst_dir / "f.bin").exists())
            self.assertEqual(src_panel.refreshes, [src_dir])
            self.assertEqual(
                dst_panel.refreshes,
                [],
                "a destination panel the user navigated away was reloaded",
            )


if __name__ == "__main__":
    unittest.main()
