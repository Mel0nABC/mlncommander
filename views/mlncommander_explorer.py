# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from utilities.safe_path import safe_child, sanitize_download_name
from views.pop_up_windows.contextual_menu import ContextBox
from utilities.file_manager import File_manager, Progressive_listing
from entity.file_or_directory_info import compare_rows
from utilities.log_manager import LogManager
from icons.icon_manager import IconManager
from utilities.access_control import AccessControl
from controls.actions import Actions
from utilities.my_watchdog import My_watchdog
from views.properties.mlncommander_information import (
    Main_thread_dispatcher,
)
from pathlib import Path
import shutil
import threading
import time
import os
import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk, Gdk, GLib, Gio, GObject, Pango  # noqa: E402


class Explorer(Gtk.ColumnView):
    def __init__(
        self,
        name: str,
        win: Gtk.ApplicationWindow,
        initial_path: Path,
        APP_USER_PATH: Path,
        add_fav_btn,
    ):
        super().__init__()
        self.win = win
        self.APP_USER_PATH = APP_USER_PATH
        self.name = name
        self.focused = False
        self.actual_path = Path(initial_path)
        self.actual_path_old = None
        self.entry_box = None
        self.my_watchdog = None
        self.log_manager = LogManager(self.win)
        self.action = Actions()
        self.selection = None
        self.n_row = 0
        self.path_history = {}
        self.search_str = ""
        self.thread_reset_str = threading.Thread(target=self.str_search_start)
        self.count_rst_int = 0
        self.COUNT_RST_TIME = 5000
        self.search_str_entry = None
        self.store = None
        self.sorter = None
        self.sort_model = None
        self.name_column = None
        self.sort_columns = []
        self.progressive_listing = None
        self.listing_dispatcher = None
        self.img_box = None
        self.click_handler = 0
        self.background_list = self.get_last_child()
        self.handler_id_connect = 0
        self.window = None
        self.flags = (
            Gtk.ListScrollFlags.SELECT
            | Gtk.ListScrollFlags.NONE
            | Gtk.ListScrollFlags.FOCUS
        )
        self.access_control = AccessControl()
        self.fav_path_list = []
        self.fav_path_btn_list = []
        type_list = [
            "type_str",
            "name",
            "size",
            "date_created_str",
            "permissions",
        ]
        self.icon_manager = IconManager(win)
        self.label_gesture_list = {}
        self.row_gesture_right_list = {}
        self.add_fav_btn = add_fav_btn
        self.popovermenu = None
        self.widget_popovermenu = None

        for property_name in type_list:

            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", self.setup, property_name)
            factory.connect("bind", self.bind, property_name)
            factory.connect("unbind", self.unbind, property_name)

            column_header_title = ""
            customSortType = ""

            if property_name == "type_str":
                column_header_title = _("TIPO")
            if property_name == "name":
                column_header_title = _("NOMBRE")
                customSortType = "name"
            if property_name == "size":
                column_header_title = _("TAMAÑO")
                customSortType = "size_number"
            if property_name == "date_created_str":
                column_header_title = _("FECHA CREACIÓN")
                customSortType = "date_created_float"
            if property_name == "permissions":
                column_header_title = _("PERMISOS")
                customSortType = "permissions"
            sorter = None
            if customSortType:
                # One comparator, shared with the phase-one order: directories
                # first, then by the column value, ties by name (S27).
                sorter = Gtk.CustomSorter.new(compare_rows, customSortType)

            column = Gtk.ColumnViewColumn.new(column_header_title, factory)

            column.set_sorter(sorter)

            if customSortType:
                self.sort_columns.append((column, customSortType))

            if property_name == "name":
                self.name_column = column

            # Column visual configuration

            if property_name == "type_str":
                column.set_expand(False)
                column.set_resizable(False)
            else:
                column.set_expand(True)
                column.set_resizable(True)

            self.append_column(column)

        # Header text configure, with al_SeveR @Chete

        first_row = self.get_first_child()
        list_list_model = first_row.observe_children()

        for column_title in list_list_model:
            box = column_title.get_first_child()
            box.set_halign(Gtk.Align.CENTER)

        # Configure Gtk.ColumnView

        self.set_show_column_separators(True)
        self.set_can_focus(True)
        self.set_focusable(True)
        self.set_vexpand(True)
        self.set_hexpand(True)
        # self.set_enable_rubberband(True)  # Mouse selection

        self.activate_drop_source()

        # Load css

        if self.name == "explorer_1":
            class_name = "explorer_background_left"
        else:
            class_name = "explorer_background_right"

        self.background_list.get_style_context().add_class(class_name)
        self.get_style_context().add_class("column_view_borders")

        self.get_style_context().add_class("font-color")

        # Focus event
        self.focus_explorer = Gtk.EventControllerFocus()
        self.focus_explorer.connect(
            "enter",
            lambda controller: self.set_explorer_focus(),
        )
        self.add_controller(self.focus_explorer)

        # Activate focus in explorer
        gesture_explorer_left = Gtk.GestureClick()
        gesture_explorer_left.set_button(1)
        self.gesture_click_int = gesture_explorer_left.connect(
            "pressed", self.set_explorer_focus
        )

        self.add_controller(gesture_explorer_left)

        self.activate_drag_source(self)

        # Activate watchdog on startup
        if self.win.config.SWITCH_WATCHDOG_STATUS:
            self.start_watchdog(self.actual_path, self)

        self.activate_gesture_click_label_right_click(None, self)

        # A column view that is going away must stop its enrichment at once,
        # so no queued batch can outlive the widgets it binds to.
        self.connect("destroy", self.on_destroy)

    def on_destroy(self, widget: Gtk.Widget) -> None:
        """
        Stop the background listing of a view that is being destroyed.
        """
        self.stop_progressive_listing()

    def setup(
        self,
        signal: Gtk.SignalListItemFactory,
        cell: Gtk.ColumnViewCell,
        property_name: str,
    ) -> None:
        """
        Configure type columnview Cell
        """
        main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)

        if property_name == "type_str":
            img = Gtk.Image()
            img.set_hexpand(True)
            main_box.append(img)
        else:

            label = Gtk.Label(xalign=0)
            label.set_margin_top(0)
            # These two do not depend on the row, so they are set once per
            # cell here instead of on every bind of it.
            label.set_hexpand(True)
            label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            main_box.append(label)

        cell.set_child(main_box)
        gesture_int, gesture = self.activate_gesture_click_label(
            cell, main_box
        )
        self.label_gesture_list[gesture_int] = gesture

        gesture_int_right, gesture_right = (
            self.activate_gesture_click_label_right_click(cell, main_box)
        )
        self.row_gesture_right_list[gesture_int_right] = gesture_right

    def activate_gesture_click_label(
        self, cell: Gtk.ColumnViewCell, widget: Gtk.Widget
    ) -> dict:
        """
        Active gesture click on labels from columnview
        """

        gesture_row_left = Gtk.GestureClick()
        gesture_row_left.set_button(1)
        gesture_int = gesture_row_left.connect(
            "pressed", self.set_focus_pressed, cell
        )
        widget.add_controller(gesture_row_left)

        return gesture_int, gesture_row_left

    def activate_gesture_click_label_right_click(
        self, cell: Gtk.ColumnViewCell, widget: Gtk.Widget
    ) -> dict:
        """
        Active gesture click on labels from columnview
        """
        gesture_row_right = Gtk.GestureClick()
        gesture_row_right.set_button(3)
        gesture_int_right = gesture_row_right.connect(
            "pressed", self.select_gesture_right_click, cell, widget
        )

        widget.add_controller(gesture_row_right)

        return gesture_int_right, gesture_row_right

    def set_focus_pressed(
        self,
        obj: Gtk.GestureClick,
        n_press: int,
        x: float,
        y: float,
        cell: Gtk.ColumnViewCell,
    ) -> None:
        selected_items = self.get_selected_items_from_explorer()[1]
        list_size = len(selected_items)
        if list_size <= 1:
            self.scroll_to(
                cell.get_position(), None, Gtk.ListScrollFlags.SELECT
            )

    def stop_focus_pressed(self) -> None:
        """
        Stop all connects on labels when push ctrl left or shift left
        """
        for key, gesture in self.label_gesture_list.items():
            gesture.disconnect(key)

    def bind(
        self,
        signal: Gtk.SignalListItemFactory,
        cell: Gtk.ColumnViewCell,
        property_name: str,
    ) -> None:
        """
        Set the value a cell shows, and keep following it (S28).

        The text columns bind the row property they display, so a value the
        background enrichment writes reaches a cell that is already on
        screen instead of waiting for the user to scroll; the icon column
        follows the row type, which turns a symlink from FILE into DIR. A
        recycled cell drops the binding of its previous row first, in
        `unbind` and again here, so it can never show two rows at once.
        """
        item = cell.get_item()
        if item is None:
            return

        main_box = cell.get_child()

        if property_name == "type_str":
            image = main_box.get_first_child()
            self.release_cell(cell)
            self.set_type_icon(image, item)
            cell.type_handler = (
                item,
                item.connect("type-changed", self.on_row_type_changed, image),
            )
            return

        label = main_box.get_first_child()
        self.release_cell(cell)

        if property_name == "name":
            # A row never changes its name after phase one, so its cell is
            # filled once instead of binding a property nobody updates.
            label.set_text(item.name)
            return

        cell.value_binding = item.bind_property(
            property_name,
            label,
            "label",
            GObject.BindingFlags.SYNC_CREATE,
        )

    def unbind(
        self,
        signal: Gtk.SignalListItemFactory,
        cell: Gtk.ColumnViewCell,
        property_name: str,
    ) -> None:
        """
        Stop a recycled cell from following the row it showed before.
        """
        self.release_cell(cell)

    def release_cell(self, cell: Gtk.ColumnViewCell) -> None:
        """
        Drop the binding and the type handler this cell carries, if any.
        """
        binding = getattr(cell, "value_binding", None)
        if binding is not None:
            binding.unbind()
            cell.value_binding = None

        handler = getattr(cell, "type_handler", None)
        if handler is not None:
            item, handler_id = handler
            item.disconnect(handler_id)
            cell.type_handler = None

    def set_type_icon(self, image: Gtk.Image, item) -> None:
        """
        Show the icon of the type the row has now.
        """
        if item.type == "DIR":
            pintable = self.icon_manager.get_folder_icon(item.path_file)
        elif item.type == "FILE":
            pintable = self.icon_manager.get_icon_for_file(item.path_file)
        else:
            pintable = self.icon_manager.get_back_icon()

        image.set_from_paintable(pintable)

    def on_row_type_changed(self, item, image: Gtk.Image) -> None:
        """
        Redraw the icon of a row whose type the enrichment changed.
        """
        self.set_type_icon(image, item)

    def set_explorer_focus(
        self,
        obj: Gtk.GestureClick = None,
        n_press: int = None,
        x: float = None,
        y: float = None,
        win: Gtk.ApplicationWindow = None,
    ) -> None:
        """
        Bring focus to the browser when clicking
        anywhere in it. Terminates the search engine if enabled.
        """
        # Validation for detect is multiple
        # selection, for drag multiple selection
        selected = self.get_selected_items_from_explorer()[1]
        if len(selected) > 1:
            return

        if self.count_rst_int > 0:
            self.count_rst_int = self.COUNT_RST_TIME
        else:
            self.action.set_explorer_to_focused(self, self.win)

    def load_data(self, path: Path, store: Gio.ListStore) -> None:
        """
        Load information from the current directory
        """
        if self.selection:
            self.selection.unselect_all()

        # Leaving this directory stops its enrichment before any of its rows
        # can reach the model that replaces them.
        self.stop_progressive_listing()

        if store:
            self.store = store
        else:
            self.store = self.start_progressive_listing(path)
            if self.actual_path != path:
                self.start_watchdog(path, self)

        self.actual_path = path

        if self.name == "explorer_1":
            self.win.path_bar_1.actual_path_temp = self.actual_path
        else:
            self.win.path_bar_2.actual_path_temp = self.actual_path

        self.entry_box.change_entry_text(str(path))

        self.sorter = Gtk.ColumnView.get_sorter(self)
        self.sort_model = Gtk.SortListModel.new(self.store, self.sorter)
        self.selection = Gtk.MultiSelection.new(self.sort_model)
        self.set_model(self.selection)

        # The names of phase one are on screen from here on: the metadata of
        # the rest of the directory arrives in batches from a worker thread.
        if self.progressive_listing is not None:
            self.progressive_listing.start()

    def start_progressive_listing(self, path: Path) -> Gio.ListStore:
        """
        Build the names-only view of `path` and queue its enrichment
        (S25). Must run on the main thread: it creates the rows.
        """
        dispatcher = Main_thread_dispatcher()
        apply_batch = self.apply_metadata_batch
        finish = self.on_enrichment_finished
        listing = Progressive_listing(
            path,
            lambda batch: dispatcher.post(apply_batch, batch),
            lambda: dispatcher.post(finish),
        )
        store = listing.build()

        if not store:
            dispatcher.invalidate()
            return Gio.ListStore.new(File_or_directory_info)

        self.listing_dispatcher = dispatcher
        self.progressive_listing = listing

        return store

    def stop_progressive_listing(self) -> None:
        """
        Stop the enrichment of the previous directory, and drop anything it
        has already queued for the main context.
        """
        if self.progressive_listing is not None:
            self.progressive_listing.cancel()
            self.progressive_listing = None

        if self.listing_dispatcher is not None:
            self.listing_dispatcher.invalidate()
            self.listing_dispatcher = None

    def apply_metadata_batch(self, batch: list) -> None:
        """
        Apply one enriched batch. Main thread only: the worker hands over
        plain metadata, never a Gtk object nor a row it has touched.

        Nothing is re-spliced: each row notifies the cells that display it,
        so a value that arrives while the row is on screen is shown without
        the user scrolling and without handing the whole store back to the
        view (S28).
        """
        for row, metadata in batch:
            row.apply_metadata(metadata)

    def on_enrichment_finished(self) -> None:
        """
        The whole directory has been enriched: settle the order.
        """
        self.resort_after_enrichment()

    def resort_after_enrichment(self) -> None:
        """
        Give an active sort the order its enriched values call for (S28).

        A name never changes, so a name sort is already right. Every other
        sortable column reads a field the enrichment wrote, and this GTK
        caches the sort keys of a `Gtk.ColumnViewSorter` for as long as the
        view lives: writing a value, emitting `changed` on the sorter or
        re-applying the same sort all keep the cached keys, so nothing
        re-sorts on its own. Replacing the sorted column's sorter and
        re-applying that sort is the deterministic trigger, and it runs once
        per directory instead of once per batch, so the main loop never pays
        for a re-sort 50 times while the metadata is arriving.
        """
        model = self.sort_model
        if model is None:
            return

        sorter = model.get_sorter()
        if sorter.get_n_sort_columns() == 0:
            return

        primary = sorter.get_primary_sort_column()
        if primary is None:
            return

        attribute = self.sort_attribute(primary)
        if attribute in (None, "name"):
            return

        order = sorter.get_primary_sort_order()
        primary.set_sorter(Gtk.CustomSorter.new(compare_rows, attribute))
        self.sort_by_column(primary, order)

    def sort_attribute(self, column: Gtk.ColumnViewColumn) -> str:
        """
        The row field one sortable column sorts by, or None.
        """
        for known_column, attribute in self.sort_columns:
            if known_column is column:
                return attribute
        return None

    def start_watchdog(self, path: Path, explorer: "Explorer") -> None:
        """
        Create another watchdog with other path
        """
        if self.win.config.SWITCH_WATCHDOG_STATUS:
            self.stop_watchdog()
            self.my_watchdog = My_watchdog(
                self.win, str(path), self.APP_USER_PATH, explorer
            )
            self.watchdog_thread = threading.Thread(
                target=self.my_watchdog.start
            )
            self.watchdog_thread.start()

    def stop_watchdog(self) -> None:
        if self.my_watchdog:
            self.my_watchdog.stop()

    def load_new_path(self, path: Path, store: Gio.ListStore = None) -> None:
        """
        Load data and display the contents
        of the current directory in the browser
        """
        # Management to save the row number when advancing a directory

        if not store:
            if not self.access_control.validate_src_read(path, self.win):
                return

        self.load_data(path, store)

        for k in list(self.path_history.keys()):
            if k.is_relative_to(path):
                if k != path:
                    del self.path_history[k]
                    continue

        if path not in self.path_history:
            self.path_history[path] = 0

        GLib.idle_add(
            self.scroll_to, self.path_history[path], None, self.flags
        )

        # We reconnect if it was disconnected when entering new folder

        if not self.selection.handler_is_connected(self.handler_id_connect):
            self.handler_id_connect = self.selection.connect(
                "selection-changed", self.on_item_change, self.win
            )

        if self.count_rst_int > 0:
            self.stop_background_search()
            self.stop_search_mode()

        self.set_on_path_fav_button()

    def on_item_change(
        self,
        obj: Gtk.MultiSelection = None,
        n_press: int = None,
        x: int = None,
        win: Gtk.ApplicationWindow = None,
    ) -> None:
        """
        Selecting another row in a browser changes
        the value of the self.path_history variable.
        Update bottom information, selected files and size
        """

        selected = self.get_selected_items_from_explorer()
        selected_items = list(selected[1])
        selected_size = len(selected_items)
        if selected_size == 1:
            self.n_row = selected[0]

        self.update_info_explorer(selected_items, selected_size, win)

        if self.win.config.SWITCH_IMG_STATUS:
            if len(list(selected_items)) <= 1:
                self.open_img_preview(selected_items)
        else:
            self.disable_img_box()

        self.path_history[self.actual_path] = self.n_row

    def update_info_explorer(
        self,
        selected_items: list,
        selected_size: int,
        win: Gtk.ApplicationWindow,
    ) -> None:
        store = self.store
        if not store:
            return

        items_list_size = len(list(store)) - 1

        total_size_items = 0
        for item in selected_items:
            if not item.is_dir():
                if not item.is_symlink():
                    if item.exists():
                        total_size_items += item.stat().st_size

        total_size_items_reduced = File_manager().get_size_and_unit(
            total_size_items
        )

        selecteds = _("Seleccionados")
        of = _("de")
        info_selected_files = (
            f"{selected_size} {of} {items_list_size} "
            f"{selecteds}, {total_size_items_reduced}"
        )

        if self.name == "explorer_1":
            win.label_left_selected_files.set_text(info_selected_files)

        if self.name == "explorer_2":
            win.label_right_selected_files.set_text(info_selected_files)

    def get_selected_items_from_explorer(self) -> list:
        """
        Gets the selection list of an explorer
        """
        selected_items = []
        item = None
        index_return = 0
        for index in range(self.selection.get_n_items()):
            item = self.selection.get_item(index).path_file
            if self.selection.is_selected(index):
                item = self.selection.get_item(index).path_file
                if not str(item) == "..":
                    index_return = index
                    selected_items.append(item)

        return index_return, selected_items

    def set_str_search(self, search_word: str) -> str:
        """
        The search word is changed by
        adding characters and the timer is reset.
        """
        self.search_str = search_word

        if not self.thread_reset_str.is_alive():
            self.thread_reset_str = threading.Thread(
                target=self.str_search_start
            )
            self.thread_reset_str.start()
        self.count_rst_int = 0
        self.search_str_entry.set_text(self.search_str)
        return self.search_str

    def set_str_search_backspace(self, text: str) -> None:
        """
        The search word is changed by deleting
        characters and resetting the timer.
        """
        self.count_rst_int = 0
        self.search_str = text
        self.search_str_entry.set_text(self.search_str)

    def str_search_start(self) -> None:
        """
        Initialize proccess to search word in explorer list
        """
        self.set_background_search()

        while self.count_rst_int < self.COUNT_RST_TIME:
            time.sleep(0.001)
            self.count_rst_int += 1
            if not self.focused:
                self.stop_search_mode()
        self.search_str = ""
        self.search_str_entry.set_text("")
        self.count_rst_int = 0
        GLib.idle_add(self.load_new_path, self.actual_path)
        self.stop_background_search()

    def set_background_search(self) -> None:
        """
        Search colors are activated
        """
        if self.selection.handler_is_connected(self.handler_id_connect):
            self.selection.disconnect(self.handler_id_connect)

        self.handler_id_connect = self.selection.connect(
            "selection-changed", self.reset_count_rst_int
        )

        self.get_style_context().remove_class("font-color")
        self.get_style_context().add_class("background_search")

        self.scroll_to(0, None, self.flags)

    def stop_background_search(self):
        """
        Search colors are desactivated
        """
        if self.selection.handler_is_connected(self.handler_id_connect):
            self.selection.disconnect(self.handler_id_connect)

        if not self.selection.handler_is_connected(self.handler_id_connect):
            self.handler_id_connect = self.selection.connect(
                "selection-changed", self.on_item_change, self.win
            )

        self.get_style_context().remove_class("background_search")
        self.get_style_context().add_class("font-color")

    def reset_count_rst_int(
        self,
        obj: Gtk.MultiSelection = None,
        n_press: int = None,
        x: int = None,
    ) -> None:
        """
        Restablecer la temporización al escribir y seleccionar otra fila
        """
        self.count_rst_int = 0

    def stop_search_mode(self) -> None:
        """
        Finish str_search_start(self) while loop
        """
        self.count_rst_int = self.COUNT_RST_TIME

    def activate_drag_source(self, item: Gtk.Widget) -> None:
        """
        Prepare drag method
        """
        self.drag_source = Gtk.DragSource.new()
        self.drag_source.set_actions(Gdk.DragAction.COPY)
        self.drag_source.connect("prepare", self.on_drag_prepare)
        self.drag_source.connect("drag-begin", self.on_drag_begin)
        item.add_controller(self.drag_source)

    def on_drag_prepare(
        self, source: Gtk.DragSource, x: float, y: float
    ) -> Gdk.ContentProvider:
        """
        How the file is returned
        """
        widget = source.get_widget()
        selected_items = widget.get_selected_items_from_explorer()[1]
        uris_text = "\r\n".join(p.as_uri() for p in selected_items) + "\r\n"

        return Gdk.ContentProvider.new_for_bytes(
            "text/uri-list", GLib.Bytes.new(uris_text.encode("utf-8"))
        )

    def on_drag_begin(self, source: Gtk.DragSource, x: float):
        source.set_icon(self.icon_manager.get_drag_and_drop_icon(), -15, -15)

    def activate_drop_source(self) -> None:
        """
        Prepare drop method
        """
        drop_target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop_target.connect("drop", self.on_drop_files)
        self.add_controller(drop_target)

    def on_drop_files(
        self, target: Gtk.DropTarget, value: Gdk.FileList, x: float, y: float
    ) -> bool:
        """
        filter type of source to download url or file path
        """
        files = value.get_files()

        if GObject.type_name(files[0]) == "GLocalFile":
            try:
                self.drop_from_local_file(value)
            except Exception as e:

                self.action.show_msg_alert(
                    self.win,
                    (
                        _(
                            "Ha ocurrido un problema"
                            f" al intentar copiar el archivo: \n\n{e}"
                        )
                    ),
                )

        elif GObject.type_name(files[0]) == "GDaemonFile":
            try:
                self.drop_from_url(files[0])
            except Exception:
                self.action.show_msg_alert(
                    self.win,
                    (
                        _(
                            "Puede que tenga que avanzar más en"
                            " la url para poder descargar este fichero"
                        )
                    ),
                )

    def drop_from_url(self, value: Gdk.FileList) -> None:
        import urllib.request
        from urllib.parse import urlparse

        url = value.get_uri()
        url_name = urlparse(url).path.split("/")[-1]

        req = urllib.request.Request(url, method="HEAD")

        with urllib.request.urlopen(req, timeout=30) as resp:
            headers = resp.headers
            content_disp = headers.get("Content-Disposition")
            raw_size = headers.get("Content-Length")

            if content_disp and "filename=" in content_disp:
                raw_name = content_disp.split("filename=", 1)[1]
            else:
                raw_name = urlparse(resp.geturl()).path.split("/")[-1]

        # The server decides this name: reduce it to a safe file name before
        # it ever reaches the destination path.
        file_name = sanitize_download_name(raw_name, url_name)

        if not file_name:
            self.action.show_msg_alert(
                self.win, _("La url no llega a un archivo")
            )
            return

        dst_file = safe_child(self.actual_path, file_name)

        if dst_file is None:
            self.action.show_msg_alert(
                self.win, _("El nombre del archivo no es válido")
            )
            return

        dst_dir = dst_file.parent

        if dst_file.exists():
            self.action.show_msg_alert(
                self.win,
                _("El fichero que intenta descarga ya existe"),
            )
            return

        try:
            file_size = int(raw_size) if raw_size else 0
        except (TypeError, ValueError):
            file_size = 0

        if file_size:
            dst_free_size = shutil.disk_usage(dst_dir).free

            if dst_free_size < file_size:
                self.action.show_msg_alert(
                    self.win,
                    _(
                        "No tiene espacio suficiente para descargar"
                        " este fichero"
                    ),
                )
                return

        # Downloading inside the handler froze the window for the whole
        # transfer; the refresh now happens from the worker.
        threading.Thread(
            target=self.download_url_file,
            args=(url, dst_file, dst_dir),
            daemon=True,
        ).start()

    def download_url_file(
        self, url: str, dst_file: Path, dst_dir: Path
    ) -> None:
        """
        Download `url` into `dst_file` off the main loop

        The main loop checks whether the destination exists before the
        worker starts, so two drops of the same name can both pass that
        check. The worker therefore claims the destination itself with
        O_EXCL: only the worker that created the file may write it, and
        only that worker may remove it when the transfer fails.
        """
        import urllib.request

        try:
            # 0o666 is what urlretrieve would create the file with
            fd = os.open(
                dst_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666
            )
        except FileExistsError:
            # Another drop already owns this name; leave its file alone
            GLib.idle_add(
                self.action.show_msg_alert,
                self.win,
                _("El fichero que intenta descarga ya existe"),
            )
            return
        except OSError as e:
            GLib.idle_add(
                self.action.show_msg_alert,
                self.win,
                f"{_('No se pudo descargar el archivo')}\n{e}",
            )
            return

        os.close(fd)

        try:
            urllib.request.urlretrieve(url, dst_file)
        except Exception as e:
            # Only the destination this worker claimed is removed
            dst_file.unlink(missing_ok=True)
            GLib.idle_add(
                self.action.show_msg_alert,
                self.win,
                f"{_('No se pudo descargar el archivo')}\n{e}",
            )
            return

        if dst_file.exists():
            GLib.idle_add(self.load_new_path, dst_dir)

    def drop_from_local_file(self, value: Gdk.FileList) -> None:
        from utilities.my_copy_or_move import MyCopyMove

        files = value.get_files()
        selected_items = []

        for file in files:
            selected_items.append(Path(file.get_path()))

        src_info = Path(files[0].get_path())
        src_dir = Path(src_info.parent.as_posix())

        explorer_dst = self
        explorer_src = self.win.get_other_explorer_with_name(self.name)
        old_src_path = explorer_src.actual_path
        explorer_src.load_new_path(src_dir)
        mycopymove = MyCopyMove()
        mycopymove.on_copy_or_move(
            explorer_src,
            explorer_dst,
            selected_items,
            self.win,
            "copiar",
            True,
        )

        GLib.idle_add(explorer_src.load_new_path, old_src_path)

    def open_img_preview(self, selected_items: list) -> None:
        """
        When show preview image is True,
        insert Gtk.Picture in other explorer
        """

        # Set explorer scroll min size
        self.win.scroll_1.set_size_request(1, self.get_allocated_height() / 2)
        self.win.scroll_2.set_size_request(1, self.get_allocated_height() / 2)

        if not selected_items:
            self.disable_img_box()
            return

        path = selected_items[0]

        if self.action.is_path_compressed_file(path):
            return

        if path.is_dir() or not selected_items:
            self.disable_img_box()
            return

        if not self.filter_image_type(path.suffix):
            self.disable_img_box()
            return

        if self.img_box:
            self.vert_screen_preview.remove(self.img_box)
            self.img_box = None

        if not self.img_box:

            self.img_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.img_box.get_style_context().add_class("to_down_explorer")
            self.img_box.set_vexpand(True)

            self.lbl_info = Gtk.Label.new()
            self.lbl_info.set_margin_top(10)
            self.lbl_info.set_hexpand(True)

            # Set box margins
            if self.name == "explorer_1":
                self.vert_screen_preview = self.win.vertical_screen_2
                self.img_box.set_margin_top(self.win.scroll_margin / 2)
                self.img_box.set_margin_start(self.win.scroll_margin / 2)
                self.img_box.set_margin_end(self.win.scroll_margin)
                self.img_box.get_style_context().add_class(
                    "explorer_background_left"
                )
            else:
                self.vert_screen_preview = self.win.vertical_screen_1
                self.img_box.set_margin_top(self.win.scroll_margin / 2)
                self.img_box.set_margin_start(self.win.scroll_margin)
                self.img_box.set_margin_end(self.win.scroll_margin / 2)
                self.img_box.get_style_context().add_class(
                    "explorer_background_right"
                )

        from gi.repository import GdkPixbuf

        box_width = self.win.explorer_1.get_allocated_width()
        self.img_file = GdkPixbuf.Pixbuf.new_from_file(str(path))

        img_width = self.img_file.get_width()
        img_height = self.img_file.get_height()
        img_ratio = img_width / img_height

        new_height = box_width / img_ratio

        if img_width < box_width:
            box_width = img_width
            new_height = img_height

        self.img_file = self.img_file.scale_simple(
            box_width,
            new_height,
            GdkPixbuf.InterpType.BILINEAR,
        )

        self.lbl_info.set_text(
            _(f"Resolución imagen original: {img_width} x {img_height} px")
        )

        paintable = Gdk.Texture.new_for_pixbuf(self.img_file)
        self.img_preview = Gtk.Picture.new_for_paintable(paintable)
        self.img_preview.set_vexpand(True)
        self.img_preview.set_hexpand(True)
        self.img_preview.get_style_context().add_class("image-preview")

        self.img_box.append(self.img_preview)
        self.img_box.append(self.lbl_info)

        self.vert_screen_preview.append(self.img_box)

    def disable_img_box(self):
        if self.img_box:
            self.vert_screen_preview.remove(self.img_box)
            self.img_box = None

    def filter_image_type(self, ext: str) -> bool:
        """
        Filter if ext is a image extension
        """
        ext = ext.lstrip(".")
        dictionari = self.icon_manager.load_mime_types()
        for key, value in dictionari.items():
            if "image/" in value:
                if ext == key:
                    return True

        return False

    def insert_log_line(
        self, operation: str, src_path: Path, dst_path: Path
    ) -> None:
        self.log_manager.print_status_on_log(operation, src_path, dst_path)

    def set_on_path_fav_button(self) -> None:
        for fav_btn in self.fav_path_btn_list:
            btn_path = Path(
                fav_btn.get_child().get_text().split(":")[1].strip()
            )
            if self.actual_path == btn_path:
                fav_btn.get_style_context().add_class("fav")
            else:
                fav_btn.get_style_context().remove_class("fav")

    def select_gesture_right_click(
        self,
        gesture=None,
        n_press=None,
        x=None,
        y=None,
        cell=None,
        widget=None,
    ):

        if self.popovermenu:
            self.popovermenu.unparent()

        # Stop all events
        if gesture:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

        contextbox = None
        if cell:
            contextbox = self.open_file_contextual_menu(cell)
        else:
            contextbox = self.open_explorer_contextual_menu()

        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1

        self.popovermenu = Gtk.PopoverMenu.new_from_model(contextbox)
        self.popovermenu.get_style_context().add_class("contextual_menu")

        self.popovermenu.set_has_arrow(False)  # no show arrow
        self.popovermenu.set_autohide(True)
        self.popovermenu.set_cascade_popdown(True)

        self.popovermenu.set_parent(widget)
        self.popovermenu.set_pointing_to(rect)

        time.sleep(0.1)

        self.popovermenu.popup()

    def open_file_contextual_menu(self, cell) -> None:
        # Open with file clicked
        path_list = self.get_selected_items_from_explorer()[1]
        if cell:
            # Files selected
            path_list = self.get_selected_items_from_explorer()[1]

            if not self.focused:
                self.action.set_explorer_to_focused(self, self.win)
                self.scroll_to(
                    cell.get_position(), None, Gtk.ListScrollFlags.SELECT
                )
                path_list = self.get_selected_items_from_explorer()[1]
            else:
                if len(path_list) > 1:
                    path_list = self.get_selected_items_from_explorer()[1]
                else:
                    self.scroll_to(
                        cell.get_position(),
                        None,
                        Gtk.ListScrollFlags.SELECT,
                    )
                    path_list = self.get_selected_items_from_explorer()[1]

            if path_list:
                return ContextBox(
                    self.win,
                    True,
                    self,
                    path_list,
                    self,
                    self.win.get_other_explorer_with_name(self.name),
                )

    def open_explorer_contextual_menu(self) -> None:
        # Explorer menú, no files selected
        if not self.focused:
            self.action.set_explorer_to_focused(self, self.win)
        return ContextBox(
            self.win,
            False,
            self,
            None,
            self,
            self.win.get_other_explorer_with_name(self.name),
        )

    def find_row_number_from_name(self, name: str) -> bool:
        for index, row in enumerate(list(self.store)):
            if row.name == name:
                return index
