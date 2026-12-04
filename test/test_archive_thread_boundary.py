# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""Archive workers must leave GTK widget creation to the main context."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from views.pop_up_windows import uncompress as extraction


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
            win=SimpleNamespace(config=SimpleNamespace(SWITCH_UNCOMPRESS_STATUS=False)),
            selected_items=[],
            horizontal_button=mock.MagicMock(),
            vertical_files=mock.MagicMock(),
            btn_extract=object(),
            btn_background=object(),
            on_stop_uncompress=lambda: events.append(("stopped",)),
        )
        window.finish_uncompress = lambda text: extraction.UncompressWindow.finish_uncompress(window, text)
        window.horizontal_button.remove.side_effect = remove
        errors = []

        def run_worker():
            try:
                extraction.UncompressWindow.start_uncompress(window)
            except Exception as error:
                errors.append(error)

        with mock.patch.object(extraction.GLib, "idle_add", side_effect=lambda fn, *args: callbacks.append((fn, args))), mock.patch.object(extraction.Gtk.Label, "new", side_effect=create_label):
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


if __name__ == "__main__":
    unittest.main()
