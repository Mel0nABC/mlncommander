# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from __future__ import annotations
from utilities.i18n import _
from utilities.safe_path import safe_child
from controls.actions import Actions
from pathlib import Path
from views.pop_up_windows.create_dir_window import CreateDirWindow
from views.mlncommander_explorer import Explorer
import asyncio
import os
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa:E402


class Create:

    def __init__(self):
        self.action = Actions()

    def on_create_dir(
        self,
        explorer_dst: Explorer,
        other_explorer: Explorer,
        parent: Gtk.ApplicationWindow,
        button=None,
    ) -> None:
        """
        To create directory. if dir exist, warns
        """

        if not explorer_dst:
            self.action.show_msg_alert(
                parent, _("Debe seleccionar explorador.")
            )
            return

        dst_dir = explorer_dst.actual_path

        if not os.access(dst_dir, os.W_OK):
            self.action.show_msg_alert(
                parent,
                (
                    _(
                        f"No tienes permiso de escritura en el directorio de"
                        f" destino:\n\n{dst_dir}"
                    )
                ),
            )
            return False

        asyncio.ensure_future(
            self.on_create_dir_async(explorer_dst, other_explorer, parent)
        )

    async def on_create_dir_async(
        self,
        explorer_dst: Explorer,
        other_explorer: Explorer,
        parent: Gtk.ApplicationWindow,
    ) -> None:
        """
        Launches the dialog window to create a new directory
        """

        create_dir = CreateDirWindow(parent, explorer_dst)
        response = await create_dir.wait_response_async()

        if not response or not str(response).strip():
            self.action.show_msg_alert(
                parent, _("Debes introducir algún nombre válido.")
            )
            return

        dst_dir = safe_child(explorer_dst.actual_path, response)

        if dst_dir is None:
            self.action.show_msg_alert(
                parent, _("El nombre no es válido.")
            )
            return

        if dst_dir.exists():
            self.action.show_msg_alert(
                parent, _("El directorio que quiere crear, ya existe.")
            )
            return

        try:
            dst_dir.mkdir()
        except OSError as e:
            self.action.show_msg_alert(parent, f"{e}")
            return

        if dst_dir.exists():
            explorer_dst.insert_log_line("CREATED", dst_dir, None)
            explorer_dst.load_new_path(explorer_dst.actual_path)

        if other_explorer.actual_path == explorer_dst.actual_path:
            other_explorer.load_new_path(explorer_dst.actual_path)

        self.action.set_explorer_to_focused(explorer_dst, parent)

        new_n_row = 0
        for i, item in enumerate(explorer_dst.store):
            if dst_dir.name == item.name:
                new_n_row = i

        GLib.idle_add(
            explorer_dst.scroll_to, new_n_row, None, explorer_dst.flags
        )
