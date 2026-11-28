# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from controls.actions import Actions
from pathlib import Path
from asyncio import Future
from utilities.access_control import AccessControl
from views.mlncommander_explorer import Explorer
from views.pop_up_windows.selected_for_delete import Selected_for_delete
from views.pop_up_windows.deleting import Deleting
import asyncio
import threading
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402


class Remove:

    def __init__(self):
        self.action = Actions()
        self.access_control = AccessControl()
        self.dialog_deleting = None

    def on_delete(
        self,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        parent: Gtk.ApplicationWindow,
    ) -> None:
        """
        Remove files or directory, no undo support

        """
        src_info = explorer_src.actual_path

        if not src_info.exists():
            self.action.show_msg_alert(
                parent,
                _(
                    """Ha surgido algún problema al
                 intentar eliminar la ubicacion seleccionada"""
                ),
            )
            return

        selected_items = explorer_src.get_selected_items_from_explorer()[1]

        if not selected_items:
            self.action.show_msg_alert(
                parent, _("Debe seleccionar algún archivo o directorio.")
            )
            return

        asyncio.ensure_future(
            self.delete_select(
                parent, explorer_src, explorer_dst, selected_items
            )
        )

    async def delete_select(
        self,
        parent: Gtk.ApplicationWindow,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        selected_items: list,
    ) -> None:
        """
        It asks for confirmation about what to delete and does
        so, deleting the contents of directories.
        """
        response = await self.create_dialog_selected_for_delete(
            parent, explorer_src, selected_items
        )
        if not response:
            return

        # Each deletion owns its cancellation token. A later deletion
        # cannot clear it, so a cancelled worker stays cancelled.
        cancel_deleting = threading.Event()

        response = await self.create_dialog_deleting(
            parent,
            explorer_src,
            explorer_dst,
            selected_items,
            cancel_deleting,
        )

        if not response:
            cancel_deleting.set()
            self.action.show_msg_alert(
                parent,
                _("Se detubo el proceso de borrado antes de finalizar."),
            )

    def delete_now(
        self,
        selected_items: list,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        parent: Gtk.ApplicationWindow,
        dialog_deleting: Deleting,
        cancel_deleting: threading.Event,
    ) -> None:
        """
        Proccess to delete files or directorys, no undo option
        """

        def delete_worker(
            selected_items: list,
            explorer_src: Explorer,
            explorer_dst: Explorer,
            parent: Gtk.ApplicationWindow,
        ):

            for item in selected_items:

                if not self.access_control.validate_src_write(
                    selected_items,
                    explorer_src,
                    explorer_dst,
                    item.parent,
                    parent,
                ):

                    self.stop_remove_dialog(
                        explorer_src, explorer_dst, dialog_deleting
                    )
                    return

                # Validates When a browser is inside a subdirectory
                # of what is to be deleted
                if item.is_dir():
                    folder = item.resolve()
                    subfolder = explorer_dst.actual_path.resolve()
                    if subfolder.is_relative_to(folder):
                        GLib.idle_add(
                            explorer_dst.load_new_path,
                            explorer_src.actual_path,
                        )

                # To stop this deletion if it was canceled. The token
                # belongs to this worker only.
                if cancel_deleting.is_set():
                    return

                GLib.idle_add(dialog_deleting.update_labels, item)

                # A symlink must be removed as a link. Following it would
                # delete the contents of whatever it points at.
                if item.is_symlink():
                    try:
                        item.unlink()
                    except Exception as e:
                        self.show_delete_error(parent, "archivo", e)
                    continue

                if item.exists():
                    if item.is_dir():
                        try:
                            contents = list(item.iterdir())
                            if contents:
                                delete_worker(
                                    contents,
                                    explorer_src,
                                    explorer_dst,
                                    parent,
                                )
                                if cancel_deleting.is_set():
                                    return
                            item.rmdir()
                        except Exception as e:
                            self.show_delete_error(parent, "directorio", e)

                    else:
                        try:
                            item.unlink()
                        except Exception as e:
                            self.show_delete_error(parent, "archivo", e)

        delete_worker(selected_items, explorer_src, explorer_dst, parent)
        for item in selected_items:
            if not item.exists():
                explorer_src.insert_log_line("DELETED", item, None)
        self.stop_remove_dialog(
            explorer_src,
            explorer_dst,
            dialog_deleting,
            finish_deleting=not cancel_deleting.is_set(),
        )
        GLib.idle_add(
            self.action.set_explorer_to_focused, explorer_src, parent
        )  # noqa : F501

    def show_delete_error(
        self,
        parent: Gtk.ApplicationWindow,
        kind: str,
        error: Exception,
    ) -> None:
        """
        Report a failed deletion without leaking an untranslatable message
        """
        print(f"Error al eliminar {kind}: {error}")
        GLib.idle_add(
            self.action.show_msg_alert,
            parent,
            f"{_('Error al eliminar')} {kind}:\n{error}",
        )

    def stop_remove_dialog(
        self,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        dialog_deleting: Deleting,
        finish_deleting: bool = True,
    ) -> None:
        # A cancelled dialog is already closed by its cancel response;
        # finishing it again would touch a widget that no longer exists.
        if finish_deleting:
            GLib.idle_add(dialog_deleting.finish_deleting)
        GLib.idle_add(explorer_src.load_new_path, explorer_src.actual_path)
        GLib.idle_add(explorer_src.scroll_to, 0, None, explorer_src.flags)

        if explorer_src.actual_path == explorer_dst.actual_path:
            GLib.idle_add(explorer_dst.load_new_path, explorer_dst.actual_path)

    async def create_dialog_selected_for_delete(
        self,
        parent: Gtk.ApplicationWindow,
        explorer_src: Explorer,
        selected_items: list,
    ) -> Future[bool]:
        """
        Displays the confirmation dialog before calling delete_now()
        """
        selected_for_delete = Selected_for_delete(
            parent, explorer_src, selected_items
        )
        response = await selected_for_delete.wait_response_async()
        return response

    async def create_dialog_deleting(
        self,
        parent: Gtk.ApplicationWindow,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        selected_items: list,
        cancel_deleting: threading.Event,
    ) -> Future[bool]:
        """
        Creates dialog showing information about the file being deleted
        """
        self.dialog_deleting = Deleting(
            parent, explorer_src.actual_path
        )
        dialog_deleting = self.dialog_deleting
        self.thread_update_deleting = threading.Thread(
            target=self.delete_now,
            args=(
                selected_items,
                explorer_src,
                explorer_dst,
                parent,
                dialog_deleting,
                cancel_deleting,
            ),
        )
        self.thread_update_deleting.start()
        dialog_deleting.update_labels(explorer_src.actual_path)
        response = await dialog_deleting.wait_response_async()
        return response
