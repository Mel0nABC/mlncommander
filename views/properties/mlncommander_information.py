# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from utilities.file_manager import File_manager
from functools import partial
from pathlib import Path
import threading
import gi
from gi.repository import Gtk, GLib, Pango

gi.require_version("Gtk", "4.0")


class Main_thread_dispatcher:
    """
    Hand widget updates from worker threads to the GTK main context.

    Worker threads only ever post callables here. Each callable runs later
    inside the main context and only while the view is alive, so a window
    that closes in the middle of a scan never lets a queued callback touch
    a destroyed widget.
    """

    def __init__(self, idle_add=None):
        self._idle_add = GLib.idle_add if idle_add is None else idle_add
        self._alive = True

    @property
    def alive(self) -> bool:
        return self._alive

    def post(self, callback, *args) -> bool:
        """
        Queue callback(*args) on the main context.

        Safe to call from any thread. Returns False when the view is
        already gone, in which case nothing is queued at all.
        """
        if not self._alive:
            return False

        self._idle_add(self.deliver, callback, args)
        return True

    def deliver(self, callback, args) -> bool:
        """
        Run one queued callback, unless the view was invalidated first.

        This runs in the main context.
        """
        if not self._alive:
            return GLib.SOURCE_REMOVE

        callback(*args)
        return GLib.SOURCE_REMOVE

    def invalidate(self) -> None:
        """
        Drop every queued and future delivery.
        """
        self._alive = False


class Path_row:
    """
    Widgets and data of one path of the per-path list.

    `progress` is a main-context callable taking the name being scanned; the
    worker never receives the label itself.
    """

    def __init__(
        self,
        path: Path,
        main_box: Gtk.Box,
        loading_box: Gtk.Box,
        spinner: Gtk.Spinner,
        progress,
    ):
        self.path = path
        self.main_box = main_box
        self.loading_box = loading_box
        self.spinner = spinner
        self.progress = progress


class Properties_scanner:
    """
    Filesystem-only half of the properties view.

    The worker threads run this class and nothing else: it never imports nor
    touches Gtk. Every progress update and every result is published through
    `dispatcher`, which delivers it in the main context.
    """

    def __init__(
        self,
        file_manager: File_manager,
        path_list: list[Path],
        dispatcher: Main_thread_dispatcher,
    ):
        self.file_manager = file_manager
        self.path_list = list(path_list)
        self.dispatcher = dispatcher

    def progress(self, target) -> "function":
        """
        Build a progress callback that only queues target(name).
        """

        def report(name: str) -> None:
            self.dispatcher.post(target, name)

        return report

    def scan_summary(self, target) -> dict:
        """
        Scan every path of the summary. Returns None when the view closed.
        """
        result = self.file_manager.properties_path_list(
            self.path_list, self.progress(target)
        )

        if not self.dispatcher.alive:
            return None

        return result

    def scan_paths(self, rows: list[Path_row], publish=None) -> list[tuple]:
        """
        Scan one path per row, publishing each result as it is ready.
        """
        results = []

        for row in rows:
            if not self.dispatcher.alive:
                break

            result = self.file_manager.properties_path(
                row.path, self.progress(row.progress)
            )
            permissions = self.file_manager.get_permissions(row.path)["msg"]

            if not self.dispatcher.alive:
                break

            item = (row.path, result, permissions)
            results.append(item)

            if publish is not None:
                publish(*item)

        return results


class Information(Gtk.Box):

    def __init__(self, win: Gtk.Window, path_list: list[Path]):
        super().__init__()
        self.win = win
        self.path_list = path_list

        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.set_vexpand(True)
        self.set_hexpand(True)
        self.set_margin_top(20)
        self.set_margin_end(20)
        self.set_margin_bottom(20)
        self.set_margin_start(20)

        self.result_total_files = None
        self.list_done = False

        self.spinner_list = []
        self.lbl_loading_header_list = []
        self.file_manager = File_manager()
        self.dispatcher = Main_thread_dispatcher()
        self.scanner = Properties_scanner(
            self.file_manager, self.path_list, self.dispatcher
        )
        # Close latch: every worker waits on it instead of sleeping in a
        # loop, and every page that follows this scan hears about the close.
        self._stop_event = threading.Event()
        self._stop_listeners = []
        self.path_rows = []
        # The worker publishes rows in order, so duplicates of the same path
        # are filled one row at a time instead of both hitting the first.
        self.path_cursor = 0

        self.header_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.header_box.get_style_context().add_class("border-style")
        self.header_box.set_size_request(-1, 200)
        self.header_box.set_margin_bottom(20)
        self.header_box.set_vexpand(False)

        self.loading_header_box = self.add_loading_box()
        self.loading_header_spinner = self.spinner_list[-1]
        self.loading_header_label = self.lbl_loading_header_list[-1]
        self.header_box.append(self.loading_header_box)

        self.list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.list_box.get_style_context().add_class("border-style")
        self.list_box.set_vexpand(True)

        self.append(self.header_box)
        self.append(self.list_box)
        self.append(self.create_bottom_menu())

        # Empty per-path containers are built here, in the main context, so
        # the workers always have a loading label to report progress to.
        self.create_path_rows()

        self.header_thread = None
        self.list_thread = None
        self.start_workers()

    def start_workers(self) -> None:
        """
        Start both scans.

        The threads are daemons and are never joined from the main context:
        closing the window stops them through `stop()` instead.
        """
        self.header_thread = threading.Thread(
            target=self.worker_summary,
            name="properties-summary",
            daemon=True,
        )
        self.list_thread = threading.Thread(
            target=self.worker_paths,
            name="properties-paths",
            daemon=True,
        )

        self.header_thread.start()
        self.list_thread.start()

    def stop(self) -> None:
        """
        Stop both workers, drop every queued UI update and close the latch.

        Idempotent, so the pages that follow this scan stop exactly once.
        """
        self.file_manager.set_stop(True)
        self.dispatcher.invalidate()

        if self._stop_event.is_set():
            return

        self._stop_event.set()
        listeners = self._stop_listeners
        self._stop_listeners = []

        for listener in listeners:
            listener()

    def add_stop_listener(self, listener) -> None:
        """
        Run `listener` when this view stops, at once if it already did.
        """
        if self._stop_event.is_set():
            listener()
            return

        self._stop_listeners.append(listener)

    # Worker side: filesystem work only, no Gtk object is created here.

    def worker_summary(self) -> None:
        result = self.scanner.scan_summary(
            partial(self.show_progress, self.loading_header_label)
        )

        if result is None:
            return

        # Hand the result over only: `show_summary` owns this attribute and
        # stores it in the main context, so there is one writer.
        self.dispatcher.post(self.show_summary, result)

    def worker_paths(self) -> None:
        self.scanner.scan_paths(self.path_rows, self.publish_path_row)
        self.dispatcher.post(self.finish_paths)

    def publish_path_row(
        self, path: Path, result: dict, permissions: str
    ) -> None:
        self.dispatcher.post(self.show_path_row, path, result, permissions)

    # Main context side: every Gtk widget is created and mutated here.

    def show_progress(self, label: Gtk.Label, name: str) -> None:
        label.set_text(name)

    def show_summary(self, result: dict) -> None:
        # Single owner of the summary: this runs in the main context, so
        # the permissions page can read the value without racing a worker.
        self.result_total_files = result

        self.loading_header_spinner.stop()
        self.header_box.append(self.create_header_resumen(result))
        self.header_box.remove(self.loading_header_box)

    def show_path_row(
        self, path: Path, result: dict, permissions: str
    ) -> None:
        if self.path_cursor >= len(self.path_rows):
            return

        row = self.path_rows[self.path_cursor]
        self.path_cursor += 1

        if row.path != path:
            return

        row.spinner.stop()
        row.main_box.remove(row.loading_box)
        row.main_box.append(self.create_path_icon(path))
        row.main_box.append(
            self.create_path_details(path, result, permissions)
        )

    def finish_paths(self) -> None:
        self.list_done = True

    # Widget builders, main context only.

    def create_header_resumen(self, result_total_files: dict) -> Gtk.Box:

        header_content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5
        )

        header_content.set_valign(Gtk.Align.CENTER)
        header_content.set_vexpand(True)

        title_label = Gtk.Label.new(_("Resumen total de las ubicaciones"))
        title_label.set_halign(Gtk.Align.START)
        title_label.set_margin_bottom(20)

        header_content.append(title_label)

        folders_str_lsb = Gtk.Label.new(_("Subcarpetas totales:"))
        files_str_lsb = Gtk.Label.new(_("Archivos totales:"))
        total_size_str_lsb = Gtk.Label.new(_("Tamaño total:"))

        folders_str_lsb.set_xalign(0.0)
        files_str_lsb.set_xalign(0.0)
        total_size_str_lsb.set_xalign(0.0)

        folders_str_lsb.set_width_chars(25)
        files_str_lsb.set_width_chars(25)
        total_size_str_lsb.set_width_chars(25)

        folders_lsb = Gtk.Label.new(str(result_total_files["folders"]))
        files_lsb = Gtk.Label.new(str(result_total_files["files"]))
        total_size_lsb = Gtk.Label.new(
            self.file_manager.get_size_and_unit(
                result_total_files["total_size"]
            )
        )

        grid = Gtk.Grid(column_spacing=10, row_spacing=5)

        grid.attach(folders_str_lsb, 0, 0, 1, 1)
        grid.attach(files_str_lsb, 0, 1, 1, 1)
        grid.attach(total_size_str_lsb, 0, 2, 1, 1)
        grid.attach(folders_lsb, 1, 0, 1, 1)
        grid.attach(files_lsb, 1, 1, 1, 1)
        grid.attach(total_size_lsb, 1, 2, 1, 1)

        grid.set_halign(Gtk.Align.CENTER)
        title_label.set_halign(Gtk.Align.CENTER)

        header_content.append(grid)

        return header_content

    def create_path_rows(self) -> None:

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        content.set_halign(Gtk.Align.CENTER)

        scrolled = Gtk.ScrolledWindow.new()
        scrolled.set_hexpand(True)
        scrolled.set_vexpand(True)
        scrolled.set_margin_top(20)
        scrolled.set_margin_end(20)
        scrolled.set_margin_bottom(20)
        scrolled.set_margin_start(20)

        scrolled.set_child(content)
        self.list_box.append(scrolled)

        for path in self.path_list:

            main_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=5
            )

            content.append(main_box)

            loading_box = self.add_loading_box()
            loading_box.set_hexpand(True)
            loading_box.set_halign(Gtk.Align.CENTER)

            spinner = self.spinner_list[-1]
            lbl_loading = loading_box.get_last_child()

            main_box.append(loading_box)

            self.path_rows.append(
                Path_row(
                    Path(path),
                    main_box,
                    loading_box,
                    spinner,
                    partial(self.show_progress, lbl_loading),
                )
            )

    def create_path_icon(self, path: Path) -> Gtk.Box:

        icon_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)

        from icons.icon_manager import IconManager

        icon_manager = IconManager(self.win)

        if path.is_dir():
            icon = icon_manager.get_folder_icon(path)
        else:
            icon = icon_manager.get_icon_for_file(str(path))

        image = Gtk.Image.new_from_paintable(icon)
        image.set_size_request(100, 100)
        image.set_margin_top(20)
        image.set_margin_end(20)
        image.set_margin_bottom(20)
        image.set_margin_start(20)
        image.set_vexpand(False)
        image.set_hexpand(False)
        image.set_valign(Gtk.Align.CENTER)
        image.set_halign(Gtk.Align.CENTER)

        icon_box.append(image)

        return icon_box

    def create_path_details(
        self, path: Path, result_dict: dict, permissions: str
    ) -> Gtk.Box:

        file_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)

        file_box.set_margin_top(20)
        file_box.set_margin_end(20)
        file_box.set_margin_bottom(20)
        file_box.set_margin_start(20)
        file_box.set_vexpand(False)
        file_box.set_hexpand(False)
        file_box.set_valign(Gtk.Align.CENTER)
        file_box.set_halign(Gtk.Align.CENTER)

        path_lbl = Gtk.Label.new(str(path))
        path_lbl.set_wrap(True)
        path_lbl.set_max_width_chars(100)
        path_lbl.set_xalign(0)

        folders_str_lbl = Gtk.Label.new(_("Subcarpetas totales:"))
        files_str_lbl = Gtk.Label.new(_("Archivos totales:"))
        total_size_str_lbl = Gtk.Label.new(_("Tamaño total:"))

        folders_str_lbl.set_xalign(0.0)
        files_str_lbl.set_xalign(0.0)
        total_size_str_lbl.set_xalign(0.0)

        folders_str_lbl.set_width_chars(25)
        files_str_lbl.set_width_chars(25)
        total_size_str_lbl.set_width_chars(25)

        folders_lbl = Gtk.Label.new(str(result_dict["folders"]))
        files_lbl = Gtk.Label.new(str(result_dict["files"]))
        total_size_lbl = Gtk.Label.new(
            self.file_manager.get_size_and_unit(result_dict["total_size"])
        )

        permission_str_lbl = Gtk.Label.new(_("Permisos:"))
        permission_str_lbl.set_xalign(0.0)
        permission_str_lbl.set_width_chars(25)

        permission_lbl = Gtk.Label.new(permissions)

        grid = Gtk.Grid()

        grid.attach(folders_str_lbl, 0, 2, 1, 1)
        grid.attach(files_str_lbl, 0, 3, 1, 1)
        grid.attach(total_size_str_lbl, 0, 4, 1, 1)
        grid.attach(permission_str_lbl, 0, 5, 1, 1)
        grid.attach(folders_lbl, 1, 2, 1, 1)
        grid.attach(files_lbl, 1, 3, 1, 1)
        grid.attach(total_size_lbl, 1, 4, 1, 1)
        grid.attach(permission_lbl, 1, 5, 1, 1)

        file_box.append(path_lbl)
        file_box.append(grid)

        return file_box

    def create_bottom_menu(self) -> Gtk.Box:

        horizontal_btn_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=5
        )

        horizontal_btn_box.set_halign(Gtk.Align.END)
        horizontal_btn_box.set_hexpand(True)
        horizontal_btn_box.set_margin_top(20)
        horizontal_btn_box.set_margin_start(20)

        btn_accept = Gtk.Button.new_with_label(_("Aceptar"))

        def on_accept(button: Gtk.Button):
            self.win.destroy()
            self.win.win.get_explorer_focused().grab_focus()

        btn_accept.connect("clicked", on_accept)

        horizontal_btn_box.append(btn_accept)
        return horizontal_btn_box

    def add_loading_box(self) -> Gtk.Box:
        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        spinner_header = Gtk.Spinner.new()
        spinner_header.set_size_request(50, 50)
        spinner_header.set_vexpand(True)
        spinner_header.set_valign(Gtk.Align.CENTER)
        spinner_header.start()

        lbl_loading_header = Gtk.Label.new(_("Cargando ..."))
        lbl_loading_header.set_ellipsize(Pango.EllipsizeMode.START)
        lbl_loading_header.set_max_width_chars(200)
        lbl_loading_header.set_margin_bottom(20)

        self.spinner_list.append(spinner_header)
        self.lbl_loading_header_list.append(lbl_loading_header)

        loading_box.append(spinner_header)
        loading_box.append(lbl_loading_header)

        return loading_box
