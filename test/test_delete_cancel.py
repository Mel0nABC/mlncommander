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


if __name__ == "__main__":
    unittest.main()
