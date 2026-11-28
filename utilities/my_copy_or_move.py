# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from controls.actions import Actions
from pathlib import Path
from queue import Empty
from datetime import datetime
from views.pop_up_windows.overwrite_window import OverwriteWindow
from views.pop_up_windows.selected_for_copy_move import Selected_for_copy_move
from views.pop_up_windows.transfering_data import Transfering
from views.mlncommander_explorer import Explorer
from utilities.rename import Rename_Logic
from utilities.access_control import AccessControl
from utilities.file_manager import File_manager
from multiprocessing import Queue
from asyncio import Future
import gi
import os
import shutil
import asyncio
import threading
import time


gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402


class MyCopyMove:

    #: Seconds to wait for the copy worker before treating it as stuck.
    #: The wait runs in a transfer thread, never in the GTK main context.
    RESULT_TIMEOUT = 300.0
    #: Seconds between two reads of the result queue.
    RESULT_POLL = 0.2
    #: Bytes per read/write when copying a file. `shutil.copy` hands the
    #: whole file to the kernel with sendfile: 276-284 MB/s on the CIFS share
    #: this was reported from, against 716-737 MB/s for a 256 KiB buffered
    #: loop and 776-806 MB/s at 4 MiB. The buffered loop is the win there;
    #: the block size adds about 9% more and plateaus at 1-4 MiB.
    COPY_BUFFER_SIZE = 4 * 1024 * 1024
    #: Seconds between two progress refreshes of the transfer window.
    #: The loop used to run with no pause at all.
    PROGRESS_INTERVAL = 0.5
    #: Seconds between two directory listings that look for a lost mount.
    #: A listing costs about a second per 1000 entries on a share mounted
    #: with actimeo=0, so it never runs per iteration nor during a copy.
    PROGRESS_LIST_INTERVAL = 5.0
    #: True when the last wait gave up because the worker stayed silent.
    #: A silent wait is not proof that the copy failed: the worker may still
    #: be writing, so its destination must never be deleted.
    copy_wait_timed_out = False

    def __init__(self):
        self.action = Actions()
        self.transfering_window = None
        self.response_dic = {}
        self.rename_response = None
        self.cancel_rename = False
        self.new_name = None
        self.all_files = False
        self.stop_all = False
        self.access_control = AccessControl()
        self.parent = None
        self.thread_copy = None
        self.explorer_src = None
        self.explorer_dst = None
        self.showed_msg_network_problem = False
        self.action_to_exec = None
        self.duplicate = None
        self.q = None
        self.overwrite_response = None
        self.progress_on = False
        #: Wakes the progress thread instead of letting it sleep out an
        #: interval when the transfer ends.
        self.progress_tick = threading.Event()
        #: Set while a file is being written, so the progress loop reads the
        #: destination size instead of listing directories.
        self.copy_in_progress = threading.Event()
        #: Explorers already reloaded by the current copy, one entry each.
        self.refreshed_explorers = set()
        self.transfering_closed = False

    def on_copy_or_move(
        self,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        selected_items: list = None,
        parent: Gtk.ApplicationWindow = None,
        action_str: str = None,
        action_copy: bool = True,
        duplicate: bool = None,
    ) -> None:
        """
        Start to copy files or directories.
        """
        self.action_to_exec = action_str
        self.parent = parent
        self.explorer_src = explorer_src
        self.explorer_dst = explorer_dst
        self.action_copy = action_copy
        self.duplicate = duplicate
        if not selected_items:
            selected_items = explorer_src.get_selected_items_from_explorer()[1]

        src_dir = explorer_src.actual_path
        dst_dir = explorer_dst.actual_path

        if not File_manager().check_free_space(selected_items, dst_dir):
            self.action.show_msg_alert(
                parent, _("No hay suficiente espacio en destino")
            )
            return

        if not self.access_control.validate_dst_write(
            selected_items,
            explorer_src,
            explorer_dst,
            dst_dir,
            parent,
        ):
            return

        if not duplicate:
            if src_dir == dst_dir:
                text = _("un archivo a él mismo")
                self.action.show_msg_alert(
                    parent,
                    (f"{_("Intenta ")}{action_str} {text}"),
                )
                return

        asyncio.ensure_future(
            self.copy_proccess(
                parent,
                selected_items,
                dst_dir,
                explorer_src,
                explorer_dst,
                duplicate,
            ),
        )

    async def copy_proccess(
        self,
        parent: Gtk.ApplicationWindow,
        selected_items: list,
        dst_dir: Path,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        duplicate: bool,
    ) -> None:
        """
        It scans the files or directories in the received list
        (selected_items) and filters them according to what is
        in the destination.
        """

        dst_dir = explorer_dst.actual_path

        response = await self.create_dialog_selected_for_copy_move(
            parent, explorer_src, explorer_dst, selected_items
        )
        if not response:
            return

        self.progress_on = True
        self.copy_in_progress.clear()
        self.progress_tick.clear()
        self.refreshed_explorers = set()
        self.transfering_closed = False

        self.iterator_thread = threading.Thread(
            target=self.iterate_folders,
            args=(
                parent,
                selected_items,
                dst_dir,
                explorer_src,
                explorer_dst,
                duplicate,
            ),
        )
        # Daemon: the loop may be inside a directory listing of a mount that
        # stopped answering, and it must never keep the application alive.
        self.thread_update_dialog = threading.Thread(
            target=self.update_dialog_transfering,
            args=(parent,),
            daemon=True,
        )
        self.thread_update_dialog.start()
        result = await self.create_dialog_transfering(parent)

        self.progress_on = False
        if not result:
            self.stop_all = True
            self.cancel_current_copy()

    def iterate_folders(
        self,
        parent: Gtk.ApplicationWindow,
        selected_items: list,
        dst_dir: Path,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        duplicate: bool,
    ) -> None:
        """
        It scans all directories and copies and creates them
        if they don't exist.It copies files that don't exist,
        and asks what to do if they do.

        """

        def iterate_folders_worker(
            parent: Gtk.ApplicationWindow,
            selected_items: list,
            dst_dir: Path,
            explorer_src: Explorer,
            explorer_dst: Explorer,
            duplicate: bool,
        ) -> None:
            for src_info in selected_items:

                if not self.access_control.validate_src_read(
                    src_info,
                    parent,
                ):
                    self.close_dialog_transfering_proccess()
                    return

                # On push cancel, return all
                if self.stop_all:
                    return

                # Set name when use copy or duplicate option
                if duplicate:
                    if src_info.is_dir():
                        dst_info = Path(f"{dst_dir}/{src_info.name}_copy")
                    else:
                        file_name = src_info.name
                        split_name = list(file_name.rpartition("."))
                        split_name[0] = f"{split_name[0]}_copy"
                        return_name = "".join(split_name)
                        dst_info = Path(f"{dst_dir}/{return_name}")
                else:
                    dst_info = Path(f"{dst_dir}/{src_info.name}")

                bucle_src_error = Path(f"{src_info}/{src_info.name}")

                if dst_info.resolve().is_relative_to(
                    bucle_src_error.resolve()
                ):

                    GLib.idle_add(
                        self.action.show_msg_alert,
                        parent,
                        _(
                            "No se puede copiar en esta ruta,"
                            " se genera bucle infinito."
                        ),
                    )
                    continue

                # move section
                try:
                    if not self.action_copy:
                        os.rename(src_info, dst_info)
                        self.explorer_src.insert_log_line(
                            "MOVED", src_info, dst_info
                        )
                        continue
                except OSError:
                    pass

                if src_info.is_dir():
                    if not dst_info.exists():
                        os.mkdir(dst_info)

                    if dst_info.exists():
                        new_selected_items = list(src_info.iterdir())
                        duplicate = False
                        iterate_folders_worker(
                            parent,
                            new_selected_items,
                            dst_info,
                            explorer_src,
                            explorer_dst,
                            duplicate,
                        )
                else:
                    self.transfering_window.set_labels(src_info, dst_info)
                    if not dst_info.exists():
                        result = self.copy_file(src_info, dst_info)

                        # On stop copy, delete the last file,
                        # posible corruption
                        if self.stop_all:
                            if dst_info.exists():
                                dst_info.unlink()
                                pass
                        if not result:
                            return
                    else:
                        self.event_overwrite = threading.Event()
                        if not self.all_files:
                            GLib.idle_add(
                                lambda: (
                                    asyncio.ensure_future(
                                        self.overwrite_window(
                                            parent, src_info, dst_info
                                        )
                                    ),
                                    False,
                                )[1]
                            )

                            self.event_overwrite.wait()

                            self.response_type = self.response_dic["response"]
                            self.all_files = self.response_dic["all_files"]

                        if self.response_type == "skip":
                            continue

                        self.overwrite_with_type(
                            parent,
                            src_info,
                            dst_info,
                            explorer_src,
                            explorer_dst,
                            self.response_type,
                        )
                if not self.action_copy:
                    if not self.stop_all:
                        if src_info.is_dir():
                            src_info.rmdir()
                        else:
                            src_info.unlink()
                        self.explorer_src.insert_log_line(
                            "MOVED", src_info, dst_info
                        )

        iterate_folders_worker(
            parent,
            selected_items,
            dst_dir,
            explorer_src,
            explorer_dst,
            duplicate,
        )

        # A single copy reloads each panel once, and never synchronously on
        # the main thread: reloading a network directory there froze the
        # window for about a second per 1000 entries.
        self.refresh_explorer_once(
            explorer_src, self.source_refresh_path(explorer_src)
        )
        if explorer_dst.actual_path == dst_dir:
            self.refresh_explorer_once(explorer_dst)
        GLib.idle_add(self.close_dialog_transfering_proccess)

    def refresh_explorer_once(self, explorer: Explorer, path: Path = None):
        """
        Schedule one reload of `explorer` for the current copy.

        The reload is queued in the main context instead of running where the
        copy happens, and a panel already reloaded by this copy is skipped,
        so one copy cannot list the same directory twice.
        """
        if explorer is None:
            return

        which = id(explorer)
        if which in self.refreshed_explorers:
            return

        self.refreshed_explorers.add(which)
        GLib.idle_add(explorer.load_new_path, path or explorer.actual_path)

    def source_refresh_path(self, explorer: Explorer) -> Path:
        """
        Where the source panel lands once the transfer ended.

        A source directory emptied by a move is replaced by its parent, which
        is the same choice the transfer always made.
        """
        try:
            if not any(explorer.actual_path.iterdir()):
                return explorer.actual_path.parent
        except OSError:
            return explorer.actual_path

        return explorer.actual_path

    def close_dialog_transfering_proccess(self):
        """
        Close the transfer window and stop its progress thread.

        The thread is signalled, never joined: it may be inside a directory
        listing that takes a second per 1000 entries on a network mount, and
        waiting for it on the main thread is what froze the window. It is a
        daemon and leaves as soon as it reads progress_on again.
        """
        self.progress_on = False
        self.progress_tick.set()

        if self.transfering_window is None or self.transfering_closed:
            return

        self.transfering_closed = True
        self.transfering_window.on_finish_close()

    async def overwrite_window(
        self, parent: Gtk.ApplicationWindow, src_info: Path, dst_info: Path
    ) -> None:
        """
        Opens dialog to answer what to do if the file exists
        """

        dialog_response = await self.create_response_overwrite(
            parent, src_info, dst_info
        )

        self.response_dic["response"] = dialog_response["response"]
        self.response_dic["all_files"] = dialog_response["all_files"]
        self.event_overwrite.set()

    async def create_response_overwrite(
        self, parent: Gtk.ApplicationWindow, src_info: Path, dst_info: Path
    ) -> asyncio.Future:
        self.overwrite_response = OverwriteWindow(parent, src_info, dst_info)
        response = await self.overwrite_response.wait_response_async()
        return response

    def cancel_current_copy(self) -> None:
        """
        Ask the running copy to stop.

        threading.Thread cannot be killed: cancellation is cooperative
        through stop_all, and a caller blocked on the queue is released
        with an explicit cancelled result instead of a fake success.
        """
        if self.q is None:
            return

        try:
            self.q.put({"ok": False, "error": None, "cancelled": True})
        except Exception as e:
            print(f"No se pudo notificar la cancelación: {e}")

    def wait_copy_result(self) -> dict | None:
        """
        Read the copy worker result without ever blocking forever.

        Returns None when the worker died without posting a result, when
        the copy was asked to stop, or when the worker stayed alive but
        made no progress for `RESULT_TIMEOUT` seconds, which is what a
        call blocked in a network filesystem looks like. Progress is the
        destination growing: a long copy that keeps writing is not silent
        and is never reported as stuck.

        The caller turns None into a visible outcome, so a copy always ends
        with one. Only a timeout leaves the destination in place, because
        the worker may still hold it open.
        """
        self.copy_wait_timed_out = False
        deadline = time.monotonic() + self.RESULT_TIMEOUT
        watched_size = self.copy_progress_size()

        while True:
            try:
                # A short bounded read: the queue flushes through a feeder
                # thread, so the result of a finished worker can land a
                # moment after it dies.
                return self.q.get(timeout=self.RESULT_POLL)
            except Empty:
                if self.stop_all:
                    return None

                if self.thread_copy is None or not self.thread_copy.is_alive():
                    try:
                        return self.q.get(timeout=self.RESULT_POLL)
                    except Empty:
                        return None

                current_size = self.copy_progress_size()
                if current_size != watched_size:
                    # Still writing: give it another full window.
                    watched_size = current_size
                    deadline = time.monotonic() + self.RESULT_TIMEOUT

                if time.monotonic() >= deadline:
                    # Alive and making no progress: do not loop forever,
                    # but do not claim the copy failed either.
                    self.copy_wait_timed_out = True
                    return None

    def copy_progress_size(self) -> int:
        """
        Bytes of the destination currently on disk, or -1 when unknown.
        """
        target = getattr(self, "copy_destination", None)

        if target is None:
            return -1

        try:
            return target.stat().st_size
        except OSError:
            return -1

    def copy_file(
        self,
        src_info: Path,
        dst_info: Path,
    ) -> bool:
        """
        copies files from a src to its dst, returns true if
        copied, false otherwise.
        """
        self.q = Queue()
        self.copy_destination = dst_info
        self.thread_copy = threading.Thread(
            target=self.copy_file_worker, args=(src_info, dst_info, self.q)
        )
        self.thread_copy.start()

        msg = self.wait_copy_result()

        if msg is None and self.copy_wait_timed_out:
            # The worker may still be writing this file: report the stall,
            # but never delete what it is writing.
            GLib.idle_add(
                self.action.show_msg_alert,
                self.parent,
                _(
                    "La copia dejó de responder. El archivo de destino no se "
                    "borró porque la operación puede seguir en curso."
                ),
            )
            return False

        if msg is None:
            GLib.idle_add(
                self.action.show_msg_alert,
                self.parent,
                _("No se pudo completar la copia del archivo."),
            )
            if dst_info.exists():
                dst_info.unlink()
            return False

        # A cancelled copy is not an error: silence is the expected outcome
        if msg.get("cancelled"):
            if dst_info.exists():
                dst_info.unlink()
            return False

        if msg["ok"]:
            if self.action_copy:
                if not self.stop_all:
                    if not self.duplicate:
                        self.explorer_src.insert_log_line(
                            "COPIED", src_info, dst_info
                        )
                    else:
                        self.explorer_src.insert_log_line(
                            "DUPLICATED", src_info, dst_info
                        )

            return True
        else:
            GLib.idle_add(
                self.action.show_msg_alert,
                self.parent,
                f"{_("Error al copiar:")} {msg["error"]}",
            )
            if dst_info.exists():
                dst_info.unlink()
            return False

    def copy_file_worker(
        self, src_info: Path, dst_info: Path, q: Queue
    ) -> dict:
        """
        copies files from a src to its dst, return dictionary

        The data is staged in COPY_BUFFER_SIZE chunks instead of letting
        `shutil.copy` hand the file to the kernel with sendfile. On the CIFS
        share this was reported from, sendfile measured 276-284 MB/s, a
        256 KiB buffered loop 716-737 MB/s and a 4 MiB one 776-806 MB/s: the
        buffered loop is the dominant factor, the block size adds about 9%
        and then plateaus. The trade-off is about 11% on a local disk (4432
        MB/s with sendfile against 3948 MB/s buffered), so a buffered loop is
        roughly 2.8x faster on this network share and a little slower
        locally.

        Plain `shutil` machinery is used on purpose: no filesystem detection
        and no private helpers, so the same cost is paid everywhere instead of
        guessing from the mount what a copy is running on.

        The failure result and the destination handling stay the same: the
        caller still decides what to do with the file, and cancellation is
        still cooperative through `stop_all`.
        """
        self.copy_in_progress.set()

        try:
            with open(src_info, "rb") as src_file:
                with open(dst_info, "wb") as dst_file:
                    shutil.copyfileobj(
                        src_file, dst_file, self.COPY_BUFFER_SIZE
                    )
            # shutil.copy copies the permission bits as well
            shutil.copymode(src_info, dst_info)
            q.put({"ok": True, "error": None})
        except OSError as e:
            q.put({"ok": False, "error": e})
        except Exception as e:
            q.put({"ok": False, "error": e})
        finally:
            self.copy_in_progress.clear()

    def overwrite_with_type(
        self,
        parent: Gtk.ApplicationWindow,
        src_info: Path,
        dst_info: Path,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        response_type: str,
    ) -> None:
        """
        Based on the value of response_type, perform one action or another
        """

        if response_type == "overwrite":
            self.overwrite(parent, src_info, dst_info, explorer_dst)

        if response_type == "overwrite_date":
            src_file_date = datetime.fromtimestamp(src_info.stat().st_ctime)
            dst_file_date = datetime.fromtimestamp(dst_info.stat().st_ctime)
            if src_file_date > dst_file_date:
                self.overwrite(parent, src_info, dst_info, explorer_dst)

        if response_type == "overwrite_diff":
            if src_info.stat().st_size != dst_info.stat().st_size:
                self.overwrite(parent, src_info, dst_info, explorer_dst)

        if response_type == "rename":
            self.rename_event = threading.Event()

            GLib.idle_add(
                lambda: (
                    asyncio.ensure_future(
                        self.create_rename_window(parent, dst_info)
                    ),
                    False,
                )[1]
            )

            # Event to generate pause in the thread
            self.rename_event.wait()

            # Skips item if renaming a file or folder is canceled
            if self.cancel_rename:
                return

            self.new_name = Path(f"{dst_info.parent}/{self.rename_response}")

            if self.new_name.exists():
                self.emergency_name = Path(f"{self.new_name}.copy")
                while self.emergency_name.exists():
                    self.emergency_name = Path(f"{self.emergency_name}.copy")
                self.transfering_window.set_labels(src_info, self.new_name)
                self.copy_file(src_info, self.emergency_name)
                GLib.idle_add(
                    self.action.show_msg_alert,
                    parent,
                    _(
                        f"""El nombre del fichero ya existe\n
                    Destino:{self.new_name}\n
                    Se ha hecho  una copia con:\n
                    Source: {self.emergency_name}"""
                    ),
                )
            else:
                self.transfering_window.set_labels(src_info, self.new_name)
                self.copy_file(src_info, self.new_name)

    def overwrite(
        self,
        parent: Gtk.ApplicationWindow,
        src_info: Path,
        dst_info: Path,
        explorer_dst: Explorer,
    ) -> None:
        """
        When you overwrite, it renames the old file until
        the new one is copied successfully.
        """
        # A pre-existing `<name>.old` belongs to the user: never delete it
        dst_old_file = Path(f"{dst_info}.old")
        counter = 1

        while dst_old_file.exists():
            dst_old_file = Path(f"{dst_info}.old.{counter}")
            counter += 1

        os.rename(dst_info, dst_old_file)

        result = self.copy_file(src_info, dst_info)

        if result:
            os.remove(dst_old_file)
        else:
            os.remove(dst_info)
            os.rename(dst_old_file, dst_info)

    async def create_dialog_selected_for_copy_move(
        self,
        parent: Gtk.ApplicationWindow,
        explorer_src: Explorer,
        explorer_dst: Explorer,
        selected_items: list,
    ) -> Future[bool]:
        """
        Create dialog from the selected list to copy
        """

        selected_for_copy = Selected_for_copy_move(
            parent,
            explorer_src,
            explorer_dst,
            selected_items,
            self.action_to_exec,
        )
        response = await selected_for_copy.wait_response_async()
        return response

    async def create_dialog_transfering(
        self, parent: Gtk.ApplicationWindow
    ) -> Future[bool]:
        """
        Creates dialog showing information about the file being copied
        """
        self.transfering_window = Transfering(
            parent, self.action_to_exec, self.explorer_src, self.explorer_dst
        )

        if (
            parent.config.SWITCH_COPY_STATUS
            and self.action_to_exec == "copy"
            and not self.duplicate
        ):
            GLib.idle_add(self.transfering_window.to_background, None)
        elif (
            parent.config.SWITCH_DUPLICATE_STATUS
            and self.action_to_exec == "copy"
            and self.duplicate
        ):
            GLib.idle_add(self.transfering_window.to_background, None)
        elif (
            parent.config.SWITCH_MOVE_STATUS and self.action_to_exec == "move"
        ):
            GLib.idle_add(self.transfering_window.to_background, None)
        else:
            self.transfering_window.present()

        self.iterator_thread.start()
        response = await self.transfering_window.wait_response_async()
        return response

    async def create_rename_window(
        self, parent: Gtk.ApplicationWindow, dst_info: Path
    ) -> None:
        rename_logic = Rename_Logic()
        self.rename_response = await rename_logic.create_rename_window(
            parent, dst_info
        )
        if not self.rename_response:
            self.cancel_rename = True
        self.rename_event.set()

    def update_dialog_transfering(self, parent: Gtk.ApplicationWindow) -> None:
        """
        Actualiza la  información que muestra el dialog Copying()
        Update information to show dialog Copying() and move

        The loop is paced by PROGRESS_INTERVAL. It used to re-list both
        directories with no pause at all, which cost about a second per 1000
        entries on a mount with actimeo=0. While a file is being copied the
        progress comes from the destination size, and the listing that looks
        for a lost mount runs at most once per PROGRESS_LIST_INTERVAL.
        """
        last_listing = time.monotonic()

        while self.progress_on:
            try:
                if self.transfering_window is not None:
                    src_info, dst_info = self.transfer_targets()

                    if (
                        time.monotonic() - last_listing
                        >= self.PROGRESS_LIST_INTERVAL
                        and not self.copy_in_progress.is_set()
                    ):
                        last_listing = time.monotonic()
                        self.check_transfer_paths(src_info, dst_info)

                    src_size_text = 0
                    dst_size_text = 0

                    if src_info:
                        src_size_text = f"{src_info.stat().st_size}"
                    if dst_info:
                        dst_size_text = f"{dst_info.stat().st_size}"

                    GLib.idle_add(
                        self.transfering_window.update_labels,
                        src_size_text,
                        dst_size_text,
                    )
            except FileNotFoundError as e:
                print(f"Very fast I dont have time to update!!: {e}")

            self.progress_tick.wait(self.PROGRESS_INTERVAL)
            self.progress_tick.clear()

    def transfer_targets(self) -> tuple[Path | None, Path | None]:
        """
        The file the transfer window shows and where it is being written.

        The destination follows the overwrite answer, as the labels did: the
        old file while an overwrite is pending, the new name after a rename.
        """
        src_info = self.transfering_window.src_info
        dst_info = self.transfering_window.dst_info

        if self.overwrite_response and self.response_dic:
            response_type = self.response_dic["response"]

            if "overwrite" in response_type:
                if Path(f"{src_info}.old").exists():
                    dst_info = self.transfering_window.dst_info

            if response_type == "rename":
                dst_info = self.new_name

        return src_info, dst_info

    def check_transfer_paths(
        self, src_info: Path | None, dst_info: Path | None
    ) -> bool:
        """
        Look for a lost mount by listing both panels, at most once per
        PROGRESS_LIST_INTERVAL and never while a file is being copied: a
        listing of a network directory is far more expensive than the stat
        the progress needs, and a copy that loses the network reports it
        itself as a failure.

        Returns False when one of the listings failed: the transfer is
        stopped and the panel that lost its mount jumps to the root.
        """
        src_store = True
        dst_store = True

        if src_info:
            src_store = File_manager().get_path_list(src_info.parent)

        if dst_info:
            dst_store = File_manager().get_path_list(dst_info.parent)

        if src_store and dst_store:
            return True

        if not self.showed_msg_network_problem:
            GLib.idle_add(
                self.action.show_msg_alert,
                self.parent,
                (
                    f"{_("Error al copiar:")} {dst_info}\n\n"
                    f"{_("Puede deberse a una pérdida de red.")}"  # noqa: E501
                    f"\n\n{_("si se recupera, se borrará")}"
                    f"{_(" automáticamente el archivo corrupto.")}"  # noqa: E501
                ),
            )
            self.showed_msg_network_problem = True
        else:
            self.showed_msg_network_problem = False

        self.stop_all = True
        self.cancel_current_copy()

        # Through the per-copy helper: a panel that lost its mount must not
        # be reloaded a second time when the transfer ends.
        if not src_store:
            self.refresh_explorer_once(self.explorer_src, Path("/"))
        if not dst_store:
            self.refresh_explorer_once(self.explorer_dst, Path("/"))

        return False
