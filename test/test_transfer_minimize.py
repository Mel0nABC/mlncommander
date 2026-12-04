# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""Transfer minimization must attach its progress widget before hiding."""

import unittest
from types import SimpleNamespace
from unittest import mock

from views.pop_up_windows import transfering_data


class TransferMinimizeTests(unittest.TestCase):
    def test_transfer_widget_is_attached_before_dialog_is_hidden(self):
        # Copy, duplicate and move share this transfer window. Check both
        # destination panels; each must receive the progress widget first.
        for panel in ("explorer_1", "explorer_2"):
            with self.subTest(panel=panel):
                events = []
                grid = mock.MagicMock()
                parent = mock.MagicMock()
                grid.get_parent.return_value = parent
                parent.remove.side_effect = lambda widget: events.append(("unparent", widget))
                window = SimpleNamespace(
                    grid=grid,
                    win=SimpleNamespace(
                        scroll_margin=10,
                        to_down_explorer=lambda name, widget: events.append(
                            ("attach", name, widget)
                        ),
                    ),
                    dst_explorer=SimpleNamespace(name=panel),
                    lbl_src=mock.MagicMock(),
                    lbl_dst=mock.MagicMock(),
                    lbl_size=mock.MagicMock(),
                    progress=mock.MagicMock(),
                    progress_box=mock.MagicMock(),
                    btn_cancel=mock.MagicMock(),
                    btn_background=mock.MagicMock(),
                    set_child=lambda child: events.append(("detach", child)),
                    hide=lambda: events.append(("hide",)),
                )
                deferred = []
                with mock.patch.object(
                    transfering_data.GLib,
                    "idle_add",
                    side_effect=lambda callback, *args: deferred.append(
                        (callback, args)
                    ),
                ):
                    transfering_data.Transfering.to_background(window)
                self.assertIn(("attach", panel, grid), events)
                self.assertLess(
                    events.index(("unparent", grid)),
                    events.index(("attach", panel, grid)),
                )
                self.assertLess(
                    events.index(("attach", panel, grid)),
                    events.index(("hide",)),
                )
                self.assertFalse(
                    any(
                        callback == window.win.to_down_explorer
                        for callback, _ in deferred
                    )
                )


if __name__ == "__main__":
    unittest.main()
