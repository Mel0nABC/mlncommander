# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""Archive workers must leave GTK widget creation to the main context."""

import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from views.pop_up_windows import uncompress as extraction
from views.pop_up_windows import compress as compression
from utilities import compression as manager_module


class ExtractionThreadBoundaryTests(unittest.TestCase):
    def test_completion_widgets_are_created_and_removed_on_main_thread(self):
        main_thread = threading.current_thread()
        callbacks = []
        events = []
        label = mock.MagicMock()

        def create_label(text):
            self.assertIs(threading.current_thread(), main_thread)
            events.append(("label", text))
            return label

        def remove(widget):
            self.assertIs(threading.current_thread(), main_thread)
            events.append(("remove", widget))

        window = SimpleNamespace(
            win=SimpleNamespace(
                config=SimpleNamespace(SWITCH_UNCOMPRESS_STATUS=False)
            ),
            selected_items=[],
            horizontal_button=mock.MagicMock(),
            vertical_files=mock.MagicMock(),
            btn_extract=object(),
            btn_background=object(),
            on_stop_uncompress=lambda: events.append(("stopped",)),
        )
        window.finish_uncompress = lambda text: (
            extraction.UncompressWindow.finish_uncompress(window, text)
        )
        window.horizontal_button.remove.side_effect = remove
        errors = []

        def run_worker():
            try:
                extraction.UncompressWindow.start_uncompress(window)
            except Exception as error:
                errors.append(error)

        with mock.patch.object(
            extraction.GLib, "idle_add",
            side_effect=lambda fn, *args: callbacks.append((fn, args)),
        ), mock.patch.object(
            extraction.Gtk.Label, "new", side_effect=create_label
        ):
            worker = threading.Thread(target=run_worker)
            worker.start()
            worker.join(timeout=3)
            self.assertFalse(worker.is_alive())
            self.assertFalse(errors, errors)
            for callback, args in callbacks:
                callback(*args)

        self.assertIn(("remove", window.btn_extract), events)
        self.assertIn(("remove", window.btn_background), events)
        window.vertical_files.append.assert_called_once_with(label)


class CompressionThreadBoundaryTests(unittest.TestCase):
    def test_stale_confirmation_cannot_cancel_next_process(self):
        events = []
        old = SimpleNamespace(kill=lambda: events.append("old"))
        new = SimpleNamespace(kill=lambda: events.append("new"))
        window = SimpleNamespace(
            win=object(), compress_popen=old, compress_activate=True,
            stop_compress=False,
        )
        confirmation = SimpleNamespace(
            wait_response_async=lambda: asyncio.sleep(0, result=True)
        )
        pending = []
        with mock.patch.object(
            compression, "ConfirmWindow", return_value=confirmation
        ), mock.patch.object(
            compression.asyncio, "ensure_future", side_effect=pending.append
        ):
            compression.CompressWindow.verify_on_exit(window, False)
        window.compress_popen = new
        asyncio.run(pending[0])
        self.assertEqual(events, [])
        self.assertFalse(window.stop_compress)

    def test_cancel_keeps_job_active_until_worker_completion(self):
        events = []
        window = SimpleNamespace(
            stop_compress=False,
            compress_activate=True,
            compress_popen=SimpleNamespace(kill=lambda: events.append("kill")),
            win=object(),
            btn_extract=SimpleNamespace(
                set_label=lambda value: events.append(value)
            ),
            enable_grid_pannel=lambda: events.append("enable"),
            in_background=False,
        )
        confirmation = SimpleNamespace(
            wait_response_async=lambda: asyncio.sleep(0, result=True)
        )
        with mock.patch.object(
            compression, "ConfirmWindow", return_value=confirmation
        ), mock.patch.object(
            compression.asyncio, "ensure_future",
            side_effect=lambda coro: asyncio.run(coro),
        ), mock.patch.object(
            compression.GLib, "idle_add",
            side_effect=lambda fn, *args: fn(*args),
        ):
            compression.CompressWindow.verify_on_exit(window, False)
        self.assertEqual(events, ["kill"])
        self.assertTrue(window.compress_activate)
        compression.CompressWindow.finish_compress(window)
        self.assertFalse(window.compress_activate)
        self.assertIn(compression._("Comprimir"), events)

    def test_manager_completion_and_cancellation(self):
        main = threading.current_thread()
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                callbacks, labels, fractions, errors = [], [], [], []

                def set_label(label):
                    labels.append((threading.current_thread(), label))

                window = SimpleNamespace(
                    stop_compress=cancelled, compress_activate=True,
                    btn_extract=SimpleNamespace(set_label=set_label),
                    dst_dir=SimpleNamespace(iterdir=lambda: iter(())),
                    compress_popen=None,
                )
                win = SimpleNamespace(
                    config=SimpleNamespace(SWITCH_COMPRESS_STATUS=False)
                )
                progress = SimpleNamespace(set_fraction=fractions.append)
                manager = manager_module.CompressionManager.__new__(
                    manager_module.CompressionManager
                )

                def run():
                    try:
                        manager.compress_work(
                            window, win, progress, ['7z'], 'archive', '.zip',
                            object(),
                        )
                    except Exception as error:
                        errors.append(error)

                process = SimpleNamespace(poll=lambda: 0)
                with mock.patch.object(
                    manager_module.pty, 'openpty', return_value=(10, 11)
                ), mock.patch.object(
                    manager_module.os, 'close'
                ), mock.patch.object(
                    manager_module.subprocess, 'Popen', return_value=process
                ), mock.patch.object(
                    manager_module.GLib, 'idle_add',
                    side_effect=lambda fn, *args, **kwargs: callbacks.append(
                        (fn, args, kwargs)
                    ),
                ):
                    thread = threading.Thread(target=run)
                    thread.start()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
                    self.assertFalse(errors, errors)
                    self.assertEqual(labels, [])
                    self.assertIsNone(window.compress_popen)
                    self.assertTrue(window.compress_activate)
                    self.assertEqual(window.stop_compress, cancelled)
                    for fn, args, kwargs in callbacks:
                        fn(*args, **kwargs)
                self.assertEqual(fractions, [0 if cancelled else 1])
                self.assertEqual(labels, [])

    def test_capture_and_completion_run_on_main_thread(self):
        main = threading.current_thread()
        callbacks = []
        events = []
        commands = []

        def ui(name, result=None):
            def call(*args, **kwargs):
                self.assertIs(threading.current_thread(), main, name)
                events.append(name)
                return result
            return call

        entry = SimpleNamespace(
            get_text=ui('name', 'archive'), set_text=ui('set_name')
        )
        model = SimpleNamespace(get_string=ui('type', '.zip'))
        size_model = SimpleNamespace(get_string=ui('size_type', 'Bytes'))
        window = SimpleNamespace(
            compress_activate=False,
            btn_background=SimpleNamespace(set_sensitive=ui('background')),
            file_name_entry=entry,
            password_entry_1=SimpleNamespace(get_text=ui('password', '')),
            password_entry_2=SimpleNamespace(get_text=ui('password2', '')),
            spin_button=SimpleNamespace(get_value_as_int=ui('level', 5)),
            drop_drow=SimpleNamespace(
                get_model=ui('model', model), get_selected=ui('selected', 0)
            ),
            spin_button_size=SimpleNamespace(get_value_as_int=ui('size', 0)),
            drop_drown_size_type=SimpleNamespace(
                get_model=ui('size_model', size_model),
                get_selected=ui('size_selected', 0),
            ),
            drop_size_dict={'Bytes': 'b'},
            multithread_checkbox=SimpleNamespace(
                get_active=ui('multi', False)
            ),
            selected_items=['input'], EXEC_SEVEN_Z_TYPE='7z',
            dst_dir='/nonexistent', progress=object(),
            vertical_main=SimpleNamespace(insert_child_after=ui('insert')),
            grid=object(), win=object(), dst_explorer=object(),
            in_background=True,
            horizontal_button=SimpleNamespace(remove=ui('remove')),
            btn_extract=SimpleNamespace(set_label=ui('reset_label')),
            compression_manager=SimpleNamespace(
                compress_work=lambda *args: (
                    events.append('worker'), commands.append(args[3])
                )
            ),
        )
        window.disable_grid_pannel = ui('disable')
        window.enable_grid_pannel = ui('enable')
        window.prepare_compress = lambda: (
            compression.CompressWindow.prepare_compress(window)
        )
        window.start_compress = lambda *args: (
            compression.CompressWindow.start_compress(window, *args)
        )
        window.finish_compress = lambda: (
            compression.CompressWindow.finish_compress(window)
        )
        button = SimpleNamespace(set_label=ui('label'))
        threads = []
        real_thread = threading.Thread

        def make_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            threads.append(thread)
            return thread

        with mock.patch.object(
            compression.GLib, 'idle_add',
            side_effect=lambda fn, *args: callbacks.append((fn, args)),
        ), mock.patch.object(
            compression.threading, 'Thread', side_effect=make_thread
        ):
            compression.CompressWindow.compress(window, button)
            for thread in threads:
                thread.join(3)
                self.assertFalse(thread.is_alive())
            self.assertTrue(window.compress_activate)
            for fn, args in callbacks:
                fn(*args)
        self.assertFalse(window.compress_activate)
        self.assertIn('worker', events)
        self.assertEqual(
            commands,
            [[
                '7z', 'a', '-tzip', '-mx=5', '-mmt=off', '-y',
                '/nonexistent/archive.zip', 'input',
            ]],
        )
        self.assertIn('enable', events)
        self.assertIn('remove', events)
        self.assertLess(events.index('disable'), events.index('worker'))


if __name__ == "__main__":
    unittest.main()
