# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression test for per-deletion cancellation.

Cancelling a deletion must stop that deletion only. Starting another
deletion afterwards must not revive the cancelled worker, and the
cancelled worker must not finish the newer deletion's dialog.
"""

import asyncio
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from utilities import remove as remove_module  # noqa: E402
from utilities.remove import Remove  # noqa: E402


class _InlineGLib:
    """Run idle callbacks immediately; no main loop exists headless."""

    @staticmethod
    def idle_add(callback, *args, **kwargs):
        callback(*args, **kwargs)
        return 0


class _FakeExplorer:
    def __init__(self, path):
        self.actual_path = path
        self.flags = None
        self.deleted = []
        self.reloaded = []

    def insert_log_line(self, *args):
        self.deleted.append(args)

    def load_new_path(self, path):
        self.reloaded.append(path)

    def scroll_to(self, *args):
        pass


class _FakeDeleting:
    """A deleting dialog whose answer the test controls."""

    created = []

    def __init__(self, parent, src_info):
        self.loop = asyncio.get_running_loop()
        self.future = self.loop.create_future()
        self.finished = threading.Event()
        self.finish_calls = 0
        self.updates = []
        _FakeDeleting.created.append(self)

    def update_labels(self, item):
        self.updates.append(item)

    def finish_deleting(self):
        self.finish_calls += 1
        self.finished.set()
        self.loop.call_soon_threadsafe(self._answer, True)

    def _answer(self, value):
        if not self.future.done():
            self.future.set_result(value)

    def cancel(self):
        self.loop.call_soon_threadsafe(self._answer, False)

    async def wait_response_async(self):
        return await self.future


async def _confirm(self, *args, **kwargs):
    return True


class DeletionCancellationTest(unittest.TestCase):
    def setUp(self):
        _FakeDeleting.created.clear()
        for patch in (
            mock.patch.object(remove_module, "GLib", _InlineGLib),
            mock.patch.object(remove_module, "Deleting", _FakeDeleting),
            mock.patch.object(
                Remove, "create_dialog_selected_for_delete", _confirm
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def build_tree(root, name, count):
        directory = root / name
        directory.mkdir()
        for index in range(count):
            (directory / f"item-{index}.txt").write_text("payload")
        return directory

    def wait_for_dialog(self, index, timeout=10):
        deadline = time.monotonic() + timeout
        while (
            len(_FakeDeleting.created) <= index
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        self.assertGreater(
            len(_FakeDeleting.created),
            index,
            "the deletion never created its dialog",
        )
        return _FakeDeleting.created[index]

    @staticmethod
    def run_delete(remove, parent, src, dst, items, errors):
        def target():
            try:
                asyncio.run(
                    remove.delete_select(parent, src, dst, items)
                )
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        return target

    def test_a_cancelled_deletion_stops_before_a_second_one_finishes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self.build_tree(root, "first", 6)
            second = self.build_tree(root, "second", 2)
            src = _FakeExplorer(root)
            dst = _FakeExplorer(root)
            parent = SimpleNamespace()
            remove = Remove()
            remove.action = SimpleNamespace(
                show_msg_alert=lambda *args: None,
                set_explorer_to_focused=lambda *args: None,
            )
            errors = []
            original_unlink = Path.unlink
            first_unlink_started = threading.Event()
            release_first = threading.Event()
            unlink_count = 0
            first_worker = []

            def slow_unlink(path, *args, **kwargs):
                nonlocal unlink_count
                result = original_unlink(path, *args, **kwargs)
                unlink_count += 1
                if unlink_count == 1:
                    first_worker.append(threading.current_thread())
                    first_unlink_started.set()
                    release_first.wait(10)
                return result

            with mock.patch.object(Path, "unlink", slow_unlink):
                first_call = threading.Thread(
                    target=self.run_delete(
                        remove, parent, src, dst, [first], errors
                    ),
                    name="first-delete",
                    daemon=True,
                )
                first_call.start()
                self.assertTrue(
                    first_unlink_started.wait(10),
                    "the first deletion never reached its slow item",
                )
                first_dialog = self.wait_for_dialog(0)
                first_dialog.cancel()
                first_call.join(10)
                self.assertFalse(first_call.is_alive())
                self.assertEqual(errors, [])

                # A new deletion while the cancelled worker is still alive.
                second_call = threading.Thread(
                    target=self.run_delete(
                        remove, parent, src, dst, [second], errors
                    ),
                    name="second-delete",
                    daemon=True,
                )
                second_call.start()
                second_dialog = self.wait_for_dialog(1)
                self.assertTrue(
                    second_dialog.finished.wait(10),
                    "the second deletion never completed",
                )
                second_call.join(10)
                self.assertFalse(second_call.is_alive())
                self.assertFalse(second.exists())
                self.assertEqual(errors, [])

                # Let the cancelled worker continue and prove it stopped.
                release_first.set()
                first_worker[0].join(10)
                self.assertFalse(
                    first_worker[0].is_alive(),
                    "the cancelled deletion never stopped",
                )

            remaining = (
                sorted(path.name for path in first.iterdir())
                if first.exists()
                else []
            )
            self.assertEqual(
                len(remaining),
                5,
                "the cancelled deletion kept unlinking its tree",
            )
            self.assertEqual(
                first_dialog.finish_calls,
                0,
                "the cancelled dialog was finished after it already closed",
            )
            self.assertEqual(
                second_dialog.finish_calls,
                1,
                "the cancelled deletion finished the second deletion's dialog",
            )
    @staticmethod
    def count_files(root):
        return sum(1 for path in root.rglob("*") if path.is_file())

    def build_remove(self):
        """A Remove whose alerts are recorded and whose cancel is signalled."""
        remove = Remove()
        alerts = []
        answered = threading.Event()

        def show_msg_alert(*args):
            alerts.append(args)
            answered.set()

        remove.action = SimpleNamespace(
            show_msg_alert=show_msg_alert,
            set_explorer_to_focused=lambda *args: None,
        )
        return remove, alerts, answered

    def cancel_when_answered(self, dialog, answered, timeout=10):
        dialog.cancel()
        self.assertTrue(
            answered.wait(timeout),
            "the cancellation never reached the deletion",
        )

    def test_cancelling_the_second_deletion_leaves_the_first_running(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self.build_tree(root, "first", 3)
            second = self.build_tree(root, "second", 10)
            src = _FakeExplorer(root)
            dst = _FakeExplorer(root)
            parent = SimpleNamespace()
            remove, alerts, answered = self.build_remove()
            errors = []
            remove.access_control = mock.Mock(
                validate_src_write=lambda *args: True
            )
            original_unlink = Path.unlink
            first_unlinked = threading.Event()
            second_parked = threading.Event()
            release_second = threading.Event()
            deleted = {"first": 0, "second": 0}
            second_worker = []

            def slow_unlink(path, *args, **kwargs):
                owner = path.parent.name

                if owner == "second" and deleted["second"] == 0:
                    second_worker.append(threading.current_thread())
                    second_parked.set()
                    release_second.wait(10)

                result = original_unlink(path, *args, **kwargs)
                if owner in deleted:
                    deleted[owner] += 1
                if owner == "first":
                    first_unlinked.set()
                return result

            with mock.patch.object(Path, "unlink", slow_unlink):
                try:
                    first_call = threading.Thread(
                        target=self.run_delete(
                            remove, parent, src, dst, [first], errors
                        ),
                        name="first-delete",
                        daemon=True,
                    )
                    first_call.start()
                    first_dialog = self.wait_for_dialog(0)
                    self.assertTrue(
                        first_unlinked.wait(10),
                        "the first deletion never started unlinking",
                    )

                    second_call = threading.Thread(
                        target=self.run_delete(
                            remove, parent, src, dst, [second], errors
                        ),
                        name="second-delete",
                        daemon=True,
                    )
                    second_call.start()
                    second_dialog = self.wait_for_dialog(1)
                    self.assertTrue(
                        second_parked.wait(10),
                        "the second deletion never reached its tree",
                    )

                    self.cancel_when_answered(second_dialog, answered)
                finally:
                    release_second.set()

                second_call.join(10)
                self.assertFalse(
                    second_call.is_alive(),
                    "the cancelled deletion never stopped",
                )
                self.assertTrue(second_worker, "the second worker never ran")
                second_worker[0].join(10)
                self.assertFalse(
                    second_worker[0].is_alive(),
                    "the cancelled worker kept unlinking its tree",
                )
                self.assertTrue(
                    first_dialog.finished.wait(10),
                    "the first deletion was stopped by the second one",
                )
                first_call.join(10)
                self.assertFalse(first_call.is_alive())
                self.assertEqual(errors, [])

            self.assertFalse(
                first.exists(),
                "cancelling the second deletion stopped the first one",
            )
            self.assertEqual(deleted["first"], 3)
            self.assertEqual(
                first_dialog.finish_calls,
                1,
                "the first dialog was not finished exactly once",
            )
            self.assertEqual(
                second_dialog.finish_calls,
                0,
                "the cancelled dialog was finished after it already closed",
            )
            self.assertGreater(
                self.count_files(second),
                0,
                "the cancelled deletion kept unlinking its tree",
            )
            self.assertEqual(deleted["second"], 1)
            self.assertEqual(len(alerts), 1)

    def test_a_cancelled_recursive_delete_stops_inside_the_tree(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            top = root / "top"
            deep = top / "a" / "b"
            deep.mkdir(parents=True)
            for index in range(2):
                (top / f"top-{index}.txt").write_text("payload")
                (top / "a" / f"mid-{index}.txt").write_text("payload")
                (deep / f"inner-{index}.txt").write_text("payload")
            src = _FakeExplorer(root)
            dst = _FakeExplorer(root)
            parent = SimpleNamespace()
            remove, alerts, answered = self.build_remove()
            remove.access_control = mock.Mock(
                validate_src_write=lambda *args: True
            )
            errors = []
            total = self.count_files(top)
            self.assertEqual(total, 6)
            original_unlink = Path.unlink
            parked = threading.Event()
            release = threading.Event()
            deleted = []
            worker = []

            def slow_unlink(path, *args, **kwargs):
                if not deleted:
                    worker.append(threading.current_thread())
                    parked.set()
                    release.wait(10)
                result = original_unlink(path, *args, **kwargs)
                deleted.append(path)
                return result

            with mock.patch.object(Path, "unlink", slow_unlink):
                call = threading.Thread(
                    target=self.run_delete(
                        remove, parent, src, dst, [top], errors
                    ),
                    name="recursive-delete",
                    daemon=True,
                )
                call.start()
                dialog = self.wait_for_dialog(0)
                try:
                    self.assertTrue(
                        parked.wait(10),
                        "the recursive deletion never reached a file",
                    )
                    self.cancel_when_answered(dialog, answered)
                finally:
                    release.set()

                call.join(10)
                self.assertFalse(
                    call.is_alive(),
                    "the cancelled recursive deletion never stopped",
                )
                self.assertTrue(worker, "the worker never ran")
                worker[0].join(10)
                self.assertFalse(
                    worker[0].is_alive(),
                    "the cancelled worker kept deleting inside the tree",
                )
                self.assertEqual(errors, [])

            remaining = self.count_files(top)
            self.assertGreater(
                remaining, 0, "the cancelled deletion emptied the whole tree"
            )
            self.assertLess(
                remaining,
                total,
                "the deletion stopped before it deleted anything",
            )
            self.assertTrue(top.exists(), "the cancelled tree was removed")
            self.assertEqual(len(alerts), 1)
            self.assertEqual(
                dialog.finish_calls,
                0,
                "the cancelled dialog was finished after it already closed",
            )


if __name__ == "__main__":
    unittest.main()
