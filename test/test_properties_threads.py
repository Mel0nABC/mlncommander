# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Checks for the properties scans that run off the GTK main thread.

The properties view must never create or mutate a widget from a worker
thread, and a scan must stop publishing once the window is closed.
"""

import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib  # noqa: E402

from utilities.file_manager import File_manager  # noqa: E402
from views.properties import (  # noqa: E402
    mlncommander_information as information_module,
)
from views.properties.mlncommander_information import (  # noqa: E402
    Main_thread_dispatcher,
    Path_row,
    Properties_scanner,
)


class FakeMainContext:
    """
    Stands in for GLib.idle_add: queue now, run from the test thread.
    """

    def __init__(self):
        self.queue = []

    def idle_add(self, callback, *args):
        self.queue.append((callback, args))
        return len(self.queue)

    def run_pending(self) -> None:
        while self.queue:
            callback, args = self.queue.pop(0)
            callback(*args)


class RecordingTarget:
    """
    Stands in for a loading label: records who wrote to it and when.
    """

    def __init__(self):
        self.names = []
        self.threads = []

    def __call__(self, name: str) -> None:
        self.threads.append(threading.get_ident())
        self.names.append(name)


class ForbiddenWidgetApi:
    """
    Raised at any attribute access, so a worker touching it fails the test.
    """

    def __getattr__(self, name):
        raise AssertionError(f"worker touched a widget API: {name}")


class PropertiesScannerTest(unittest.TestCase):
    def test_progress_and_optional_callback(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            (root / "folder").mkdir()
            manager = File_manager()
            names = []
            expected = {"folders": 1, "files": 1, "total_size": 3}
            self.assertEqual(
                manager.properties_path_list([root], names.append), expected
            )
            self.assertCountEqual(names, ["file", "folder"])
            self.assertEqual(manager.properties_path(root), expected)
            self.assertEqual(manager.properties_path_list([root]), expected)

    def test_stop_preserves_partial_counts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            manager = File_manager()
            names = []
            def stop(name):
                names.append(name)
                manager.set_stop(True)
            self.assertEqual(manager.properties_path(root, stop),
                             {"folders": 0, "files": 1, "total_size": 3})
            self.assertEqual(names, ["file"])
            self.assertEqual(manager.properties_path_list([root]),
                             {"folders": 0, "files": 0, "total_size": 0})


class MainThreadDispatcherTest(unittest.TestCase):
    def test_post_delivers_only_when_the_main_context_runs(self):
        context = FakeMainContext()
        dispatcher = Main_thread_dispatcher(context.idle_add)
        calls = []

        self.assertTrue(dispatcher.post(calls.append, "ready"))
        self.assertEqual(calls, [])
        self.assertEqual(len(context.queue), 1)

        context.run_pending()
        self.assertEqual(calls, ["ready"])
        self.assertEqual(context.queue, [])

    def test_post_after_close_queues_nothing(self):
        context = FakeMainContext()
        dispatcher = Main_thread_dispatcher(context.idle_add)
        calls = []

        dispatcher.invalidate()

        self.assertFalse(dispatcher.alive)
        self.assertFalse(dispatcher.post(calls.append, "late"))
        self.assertEqual(context.queue, [])
        self.assertEqual(calls, [])

    def test_callback_queued_before_close_is_dropped(self):
        context = FakeMainContext()
        dispatcher = Main_thread_dispatcher(context.idle_add)
        calls = []

        dispatcher.post(calls.append, "queued")
        dispatcher.invalidate()
        context.run_pending()

        self.assertEqual(calls, [])
        self.assertIs(
            dispatcher.deliver(calls.append, ("late",)), GLib.SOURCE_REMOVE
        )
        self.assertEqual(calls, [])


class PropertiesScannerThreadTest(unittest.TestCase):
    def build(self, path_list):
        context = FakeMainContext()
        dispatcher = Main_thread_dispatcher(context.idle_add)
        manager = File_manager()
        scanner = Properties_scanner(manager, path_list, dispatcher)
        return context, dispatcher, manager, scanner

    def test_summary_progress_reaches_the_label_from_the_main_thread(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            (root / "folder").mkdir()
            context, dispatcher, manager, scanner = self.build([root])
            target = RecordingTarget()
            scanned = []

            worker = threading.Thread(
                target=lambda: scanned.append(scanner.scan_summary(target))
            )
            worker.start()
            worker.join(60)

            self.assertFalse(worker.is_alive())
            self.assertEqual(
                scanned, [{"folders": 1, "files": 1, "total_size": 3}]
            )
            # Nothing wrote to the label while the worker was running.
            self.assertEqual(target.names, [])
            self.assertNotEqual(context.queue, [])

            context.run_pending()
            self.assertCountEqual(target.names, ["file", "folder"])
            self.assertEqual(set(target.threads), {threading.get_ident()})

    def test_each_path_reports_counts_and_permissions_then_publishes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            (root / "folder").mkdir()
            context, dispatcher, manager, scanner = self.build([root])
            row = Path_row(root, None, None, None, RecordingTarget())
            published = []

            results = scanner.scan_paths(
                [row], lambda *item: published.append(item)
            )

            expected = (
                root,
                {"folders": 1, "files": 1, "total_size": 3},
                manager.get_permissions(root)["msg"],
            )
            self.assertEqual(results, [expected])
            self.assertEqual(published, [expected])
            self.assertEqual(row.progress.names, [])

            context.run_pending()
            self.assertCountEqual(row.progress.names, ["file", "folder"])
            self.assertEqual(
                set(row.progress.threads), {threading.get_ident()}
            )

    def test_closed_window_stops_the_scan_before_any_publish(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            context, dispatcher, manager, scanner = self.build([root])
            dispatcher.invalidate()
            manager.set_stop(True)
            row = Path_row(root, None, None, None, RecordingTarget())
            published = []
            results = []

            worker = threading.Thread(
                target=lambda: results.extend(
                    scanner.scan_paths(
                        [row], lambda *item: published.append(item)
                    )
                )
            )
            worker.start()
            worker.join(60)

            self.assertFalse(worker.is_alive())
            self.assertEqual(results, [])
            self.assertEqual(published, [])
            self.assertEqual(row.progress.names, [])
            self.assertEqual(context.queue, [])

    def test_results_queued_before_close_are_never_delivered(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            context, dispatcher, manager, scanner = self.build([root])
            row = Path_row(root, None, None, None, RecordingTarget())
            delivered = []

            worker = threading.Thread(
                target=lambda: scanner.scan_paths(
                    [row],
                    lambda *item: dispatcher.post(delivered.append, item),
                )
            )
            worker.start()
            worker.join(60)
            self.assertFalse(worker.is_alive())

            dispatcher.invalidate()
            context.run_pending()

            self.assertEqual(delivered, [])
            self.assertEqual(row.progress.names, [])

    def test_worker_touches_neither_gtk_nor_glib(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "file").write_text("abc")
            (root / "folder").mkdir()
            _context, dispatcher, manager, scanner = self.build([root])
            row = Path_row(root, None, None, None, RecordingTarget())

            with (
                mock.patch.object(
                    information_module, "Gtk", ForbiddenWidgetApi()
                ),
                mock.patch.object(
                    information_module, "GLib", ForbiddenWidgetApi()
                ),
            ):
                results = scanner.scan_paths([row])
                summary = scanner.scan_summary(RecordingTarget())

            self.assertEqual(
                results,
                [
                    (
                        root,
                        {"folders": 1, "files": 1, "total_size": 3},
                        manager.get_permissions(root)["msg"],
                    )
                ],
            )
            self.assertEqual(
                summary, {"folders": 1, "files": 1, "total_size": 3}
            )
