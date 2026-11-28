# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Checks for the properties scans that run off the GTK main thread.

The properties view must never create or mutate a widget from a worker
thread, and a scan must stop publishing once the window is closed.

The module itself must import without a display: the display-gated cases may
skip, but the headless ones and the early-close process probe must still run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

from utilities.file_manager import File_manager  # noqa: E402
from utilities.i18n import _ as tr  # noqa: E402
from views.properties import (  # noqa: E402
    mlncommander_information as information_module,
)
from views.properties import (  # noqa: E402
    mlncommander_permissions as permissions_module,
)
from views.properties.mlncommander_information import (  # noqa: E402
    Information,
    Main_thread_dispatcher,
    Path_row,
    Properties_scanner,
)
from views.properties.mlncommander_permissions import (  # noqa: E402
    Permissions,
)

if TYPE_CHECKING:
    # Annotations only: importing that module builds a Tk root (through
    # utilities/screen_info.py), which needs a display.
    from views.properties.mlncommander_properties import (  # noqa: E402,F401
        Properties,
    )


def _gtk_display_available() -> bool:
    """
    The widget tests need a display; the pure-logic ones do not.
    """
    try:
        from gi.repository import Gdk
    except (ImportError, ValueError):
        return False

    return Gdk.Display.get_default() is not None


def _tk_display_available() -> bool:
    """
    The properties view builds a Tk root when it is imported, so the widget
    tests need the display Tk needs, not only a GDK one.
    """
    try:
        import tkinter
    except ImportError:
        return False

    try:
        root = tkinter.Tk()
    except tkinter.TclError:
        return False

    root.destroy()
    return True


GTK_DISPLAY_AVAILABLE = _gtk_display_available() and _tk_display_available()
POLLER_THREAD_NAME = "waiting_to_create"
#: Variables that make a child process reach a display.
DISPLAY_ENVIRONMENT_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET")
#: Root of the checkout, so a child process imports the same code.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _drain_main_context(iterations: int = 200) -> None:
    """
    Dispatch the pending callables of the real GLib main context.
    """
    context = GLib.MainContext.default()
    for _ in range(iterations):
        if not context.iteration(False):
            return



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


class DispatcherRaceTest(unittest.TestCase):
    """
    Posts that race with the close must never reach the widgets.
    """

    WORKERS = 8
    POSTS_PER_WORKER = 5

    def test_posts_racing_with_invalidate_never_deliver(self):
        context = GLib.MainContext.default()
        dispatcher = Main_thread_dispatcher()
        delivered = []
        start = threading.Barrier(self.WORKERS + 1)

        def post_calls(index: int) -> None:
            start.wait(30)
            for item in range(self.POSTS_PER_WORKER):
                dispatcher.post(delivered.append, (index, item))

        workers = [
            threading.Thread(
                target=post_calls, args=(index,), daemon=True
            )
            for index in range(self.WORKERS)
        ]
        for worker in workers:
            worker.start()

        # Every worker posts at the same time the window closes.
        start.wait(30)
        dispatcher.invalidate()

        for worker in workers:
            worker.join(30)
            self.assertFalse(worker.is_alive())

        # Only now the main context runs: nothing queued before the close
        # may reach the widgets after it.
        _drain_main_context()

        self.assertEqual(delivered, [])
        self.assertFalse(dispatcher.post(delivered.append, ("late",)))
        _drain_main_context()
        self.assertEqual(delivered, [])


class ThreadRecordingGtk:
    """
    Records which thread touched the Gtk API of one module.
    """

    def __init__(self, module):
        self._module = module
        self.threads = []

    def __getattr__(self, name):
        self.threads.append(threading.get_ident())
        return getattr(self._module, name)


class StubExplorer:
    def __init__(self, path: Path):
        self.actual_path = path

    def load_new_path(self, path: Path) -> None:
        self.actual_path = path


class StubMainWindow(Gtk.Window):
    """
    Minimal stand-in for the application window the properties view opens on.
    """

    def __init__(self, path: Path):
        super().__init__()
        self.explorer_1 = StubExplorer(path)
        self.explorer_2 = StubExplorer(path)


def permissions_page(properties: Properties):
    """
    Find the permissions page of the properties notebook.
    """
    notebook = properties.get_child().get_first_child()
    return notebook.get_nth_page(1)


def label_texts(widget) -> list[str]:
    texts = []
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label):
            texts.append(child.get_text())
        texts.extend(label_texts(child))
        child = child.get_next_sibling()
    return texts


def build_properties(win, path_list):
    """
    Open the properties window.

    The window is imported here instead of at module level: its module builds
    a Tk root (utilities/screen_info.py) when it is imported, so this test
    module must not pull it in to stay importable without a display.
    """
    from views.properties.mlncommander_properties import Properties

    return Properties(win, path_list)


def summary_is_rendered(permissions) -> bool:
    """
    Is the permissions summary of the content already in the page?
    """
    return tr("Informaci\u00f3n del contenido") in label_texts(
        permissions.main_center
    )


def pump_gui(predicate, timeout: float = 5.0) -> bool:
    """
    Iterate the real GLib main context until predicate() is true.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _drain_main_context(50)
        if predicate():
            return True
        time.sleep(0.01)
    _drain_main_context(50)
    return predicate()


@unittest.skipUnless(
    GTK_DISPLAY_AVAILABLE, "needs a GTK display for the properties widgets"
)
class PermissionsSummaryTest(unittest.TestCase):
    """
    The permissions page summary must still render, from the main context,
    and closing the window early must stop its poller.
    """

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "file").write_text("abc")
        (self.root / "folder").mkdir()
        self.release_summary_event = threading.Event()
        self.main_window = None
        self.properties = None

    def tearDown(self):
        self.release_summary_event.set()
        if self.properties is not None:
            self.properties.destroy()
            self.properties = None
        if self.main_window is not None:
            self.main_window.destroy()
            self.main_window = None
        _drain_main_context()

    def open_properties(self) -> Properties:
        self.main_window = StubMainWindow(self.root)
        self.properties = build_properties(self.main_window, [self.root])
        return self.properties

    def summary_is_rendered(self, permissions) -> bool:
        return summary_is_rendered(permissions)

    def test_summary_renders_in_the_main_context(self):
        recorder = ThreadRecordingGtk(permissions_module.Gtk)

        with mock.patch.object(permissions_module, "Gtk", recorder):
            properties = self.open_properties()
            permissions = permissions_page(properties)

            rendered = pump_gui(
                lambda: self.summary_is_rendered(permissions)
            )

        self.assertTrue(rendered, "the permissions summary never arrived")
        result = permissions.result_total_files
        self.assertEqual(
            result, {"folders": 1, "files": 1, "total_size": 3}
        )

        texts = label_texts(permissions.main_center)
        for expected in (
            tr("Informaci\u00f3n del contenido"),
            tr("Subcarpetas totales:"),
            tr("Archivos totales:"),
            tr("Tama\u00f1o total:"),
            str(result["folders"]),
            str(result["files"]),
            File_manager().get_size_and_unit(result["total_size"]),
        ):
            self.assertIn(expected, texts)

        # The loading box is replaced by the summary, next to the other box.
        children = []
        child = permissions.main_center.get_first_child()
        while child is not None:
            children.append(child)
            child = child.get_next_sibling()
        self.assertEqual(len(children), 2)
        # Every widget of the summary was built in the main context.
        self.assertEqual(
            set(recorder.threads), {threading.get_ident()}
        )

    def test_early_close_leaves_no_poller_thread(self):
        release = self.release_summary_event

        def summary_never_finishes(scanner, target):
            release.wait(30)
            return None

        with mock.patch.object(
            Properties_scanner, "scan_summary", summary_never_finishes
        ):
            properties = self.open_properties()
            permissions = permissions_page(properties)

            poller = None
            for _ in range(500):
                poller = next(
                    (
                        thread
                        for thread in threading.enumerate()
                        if POLLER_THREAD_NAME in thread.name
                    ),
                    None,
                )
                if poller is not None:
                    break
                time.sleep(0.01)

            self.assertIsNotNone(
                poller, "the permissions poller never started"
            )
            self.assertIsNone(properties.information.result_total_files)

            # Early close: destroying the window runs the unrealize handler,
            # which is the close path of the properties view.
            properties.destroy()
            self.properties = None
            # The close handler ran: the scan dispatcher is dead.
            self.assertFalse(properties.information.dispatcher.alive)

            release.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                _drain_main_context(50)
                if not poller.is_alive():
                    break
                time.sleep(0.01)

            self.assertFalse(
                poller.is_alive(),
                f"{poller.name} still polling after the window closed",
            )
            self.assertEqual(
                [
                    thread.name
                    for thread in threading.enumerate()
                    if POLLER_THREAD_NAME in thread.name
                ],
                [],
            )
            # Nothing was rendered after the close.
            self.assertIsNone(permissions.result_total_files)
            self.assertFalse(permissions.dispatcher.alive)


@unittest.skipUnless(
    GTK_DISPLAY_AVAILABLE, "needs a GTK display for the properties widgets"
)
class SummaryOwnershipTest(unittest.TestCase):
    """
    The summary result has a single owner: the main context. The scan worker
    publishes it and never stores it, and the permissions page only observes
    it after that dispatch.
    """

    EXPECTED = {"folders": 1, "files": 1, "total_size": 3}

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "file").write_text("abc")
        (self.root / "folder").mkdir()
        self.main_window = StubMainWindow(self.root)
        self.addCleanup(self.close_window)
        self.information = None
        self.permissions = None

    def close_window(self) -> None:
        if self.permissions is not None:
            self.permissions.stop()
            self.permissions = None
        if self.information is not None:
            self.information.stop()
            self.information = None
        self.main_window.destroy()
        _drain_main_context()

    def test_the_worker_never_stores_the_summary_itself(self):
        with mock.patch.object(
            Properties_scanner,
            "scan_summary",
            lambda scanner, target: dict(self.EXPECTED),
        ):
            self.information = Information(self.main_window, [self.root])
            self.information.header_thread.join(30)

            self.assertFalse(self.information.header_thread.is_alive())
            # The worker finished, but only the main context may store it.
            self.assertIsNone(
                self.information.result_total_files,
                "the scan worker stored the summary off the main context",
            )

            self.permissions = Permissions(
                self.main_window, [self.root], self.information
            )
            # Several poll intervals while the main context never runs: the
            # permissions page cannot observe a value nobody dispatched yet.
            time.sleep(3 * Permissions.POLL_INTERVAL)
            self.assertIsNone(
                self.permissions.result_total_files,
                "the permissions page observed the summary before the "
                "main context published it",
            )
            self.assertFalse(summary_is_rendered(self.permissions))

            rendered = pump_gui(
                lambda: self.permissions.result_total_files is not None
            )

        self.assertTrue(rendered, "the permissions summary never arrived")
        self.assertEqual(self.information.result_total_files, self.EXPECTED)
        self.assertEqual(self.permissions.result_total_files, self.EXPECTED)
        self.assertTrue(summary_is_rendered(self.permissions))


EARLY_CLOSE_DRIVER = '''
"""Open the properties view on a large tree, close it early, report threads.

The process has to end on its own: a stranded non-daemon thread would keep
interpreter shutdown waiting forever, so a hang is a failure of this probe.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import GLib, Gtk  # noqa: E402

from views.properties.mlncommander_information import (  # noqa: E402
    Properties_scanner,
)
from views.properties.mlncommander_properties import Properties  # noqa: E402

POLLER_THREAD_NAME = %r

# The real scan runs, but it never answers: only the close can end the
# poller, so the probe does not depend on how fast this machine scans.
scan_started = threading.Event()
hold_scan = threading.Event()
real_scan_summary = Properties_scanner.scan_summary


def scan_summary_and_hold(scanner, target):
    scan_started.set()
    result = real_scan_summary(scanner, target)
    hold_scan.wait(30)
    return result


Properties_scanner.scan_summary = scan_summary_and_hold


class StubExplorer:
    def __init__(self, path):
        self.actual_path = path

    def load_new_path(self, path):
        self.actual_path = path


class StubMainWindow(Gtk.Window):
    def __init__(self, path):
        super().__init__()
        self.explorer_1 = StubExplorer(path)
        self.explorer_2 = StubExplorer(path)


def leftover_threads():
    pollers = []
    non_daemon = []
    for thread in threading.enumerate():
        if thread is threading.main_thread():
            continue
        if POLLER_THREAD_NAME in thread.name:
            pollers.append(thread.name)
        if not thread.daemon:
            non_daemon.append(thread.name)
    return pollers, non_daemon


root = Path(sys.argv[1])
window = StubMainWindow(root)
properties = Properties(window, [root])
loop = GLib.MainLoop()


def early_close():
    properties.destroy()
    loop.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(80, early_close)
loop.run()

# Bounded: wait for the poller to leave instead of sleeping a fixed time.
deadline = time.monotonic() + 5.0
pollers, non_daemon = leftover_threads()
while (pollers or non_daemon) and time.monotonic() < deadline:
    time.sleep(0.02)
    pollers, non_daemon = leftover_threads()

window.destroy()
print(
    json.dumps(
        {
            "scan_started": scan_started.is_set(),
            "pollers": pollers,
            "non_daemon": non_daemon,
        }
    ),
    flush=True,
)

if pollers or non_daemon:
    # Report the leftovers instead of hanging at interpreter shutdown.
    os._exit(3)
''' % (POLLER_THREAD_NAME,)


class HeadlessImportTest(unittest.TestCase):
    """
    Without a display this module must still import, or the display-gated
    early-close guard silently disappears from a headless run.
    """

    def test_module_imports_without_a_display(self):
        environment = {
            key: value
            for key, value in os.environ.items()
            if key not in DISPLAY_ENVIRONMENT_KEYS
        }

        completed = subprocess.run(
            [sys.executable, "-c", "import test.test_properties_threads"],
            cwd=str(PROJECT_ROOT),
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

        self.assertEqual(
            completed.returncode,
            0,
            "importing the module without a display failed:\n"
            f"{completed.stderr}",
        )


@unittest.skipUnless(
    GTK_DISPLAY_AVAILABLE, "needs a GTK display for the properties widgets"
)
class EarlyCloseProcessExitTest(unittest.TestCase):
    """
    Closing the window while the scan runs must not strand a non-daemon
    thread: the process has to exit on its own afterwards.
    """

    DIRECTORIES = 25
    FILES_PER_DIRECTORY = 300

    def test_early_close_lets_the_process_exit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(self.DIRECTORIES):
                folder = root / f"folder_{index}"
                folder.mkdir()
                for number in range(self.FILES_PER_DIRECTORY):
                    (folder / f"file_{number}").write_text("abc")

            try:
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        EARLY_CLOSE_DRIVER,
                        str(root),
                    ],
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
            except subprocess.TimeoutExpired:
                self.fail(
                    "the process did not exit after the window closed: "
                    "a non-daemon thread is still alive"
                )

            self.assertEqual(
                completed.returncode,
                0,
                "the properties process did not end cleanly:\n"
                f"{completed.stdout}\n{completed.stderr}",
            )

            report = completed.stdout.strip().splitlines()
            self.assertTrue(report, "the probe reported no thread state")
            self.assertEqual(
                json.loads(report[-1]),
                {
                    "scan_started": True,
                    "pollers": [],
                    "non_daemon": [],
                },
                "the window closed but threads were left behind",
            )


@unittest.skipUnless(
    GTK_DISPLAY_AVAILABLE, "needs a GTK display for the properties widgets"
)
class PermissionsMainThreadGtkTest(unittest.TestCase):
    """
    The permissions page must reach Gtk only from the main context, from the
    first widget to the summary the poller publishes.
    """

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "file").write_text("abc")
        (self.root / "folder").mkdir()
        self.main_window = None
        self.properties = None

    def tearDown(self):
        if self.properties is not None:
            self.properties.destroy()
            self.properties = None
        if self.main_window is not None:
            self.main_window.destroy()
            self.main_window = None
        _drain_main_context()

    def test_every_permissions_gtk_access_is_on_the_main_thread(self):
        recorder = ThreadRecordingGtk(permissions_module.Gtk)

        with mock.patch.object(permissions_module, "Gtk", recorder):
            self.main_window = StubMainWindow(self.root)
            self.properties = build_properties(self.main_window, [self.root])
            permissions = permissions_page(self.properties)

            rendered = pump_gui(lambda: summary_is_rendered(permissions))

        self.assertTrue(rendered, "the permissions summary never arrived")
        self.assertTrue(
            recorder.threads, "the permissions page touched no Gtk at all"
        )
        self.assertEqual(
            sorted(set(recorder.threads)),
            [threading.get_ident()],
            "the permissions page touched Gtk off the main thread",
        )


@unittest.skipUnless(
    GTK_DISPLAY_AVAILABLE, "needs a GTK display for the properties widgets"
)
class StopListenerContractTest(unittest.TestCase):
    """
    The close latch notifies once, after the dispatcher is dead, and a page
    built after the close starts stopped instead of polling forever.
    """

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "file").write_text("abc")
        self.main_window = StubMainWindow(self.root)
        self.information = None
        self.addCleanup(self.close_window)

    def close_window(self) -> None:
        if self.information is not None:
            self.information.stop()
            self.information = None
        self.main_window.destroy()
        _drain_main_context()

    def test_stop_latch_and_listener_ordering(self):
        self.information = Information(self.main_window, [self.root])
        information = self.information
        notifications = []

        def on_stop() -> None:
            # A listener added from inside a notification runs at once only
            # while the latch is set, which is the public close contract.
            added_during_close = []
            information.add_stop_listener(
                lambda: added_during_close.append("notified")
            )
            notifications.append(
                (information.dispatcher.alive, added_during_close)
            )

        information.add_stop_listener(on_stop)
        information.stop()
        information.stop()

        # Notified once, after the dispatcher was invalidated, latch set.
        self.assertEqual(notifications, [(False, ["notified"])])

        after_close = []
        information.add_stop_listener(lambda: after_close.append("notified"))
        self.assertEqual(after_close, ["notified"])

        # A page built after the close follows the latch and never polls.
        permissions = Permissions(
            self.main_window, [self.root], information
        )
        self.addCleanup(permissions.stop)

        self.assertTrue(permissions.stop_event.is_set())
        self.assertFalse(permissions.dispatcher.alive)
        permissions.poller_thread.join(5)
        self.assertFalse(
            permissions.poller_thread.is_alive(),
            "a permissions page built after the close started a poller",
        )

