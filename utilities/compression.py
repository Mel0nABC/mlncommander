# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from multiprocessing import Queue
from pathlib import Path
from queue import Empty
import threading
import shutil
import subprocess
import re
import pty
import os

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib  # noqa : E402


class CompressionManager:

    #: Seconds to wait for the password dialog before the extraction is
    #: cancelled. The dialog is built through the main context, so a window
    #: that closes without answering it would otherwise block the worker and
    #: leave the caller waiting for a result that never comes.
    PASSWORD_TIMEOUT = 300.0

    def __init__(self, compression_win: Gtk.Window = None):  # noqa : F821

        self.uncompress_popen = None
        self.compression_win = compression_win
        self.last_path = None
        self.last_dst_folder = None
        self.EXEC_SEVEN_Z_TYPE = self.validate_7zip_installed()

    def stop_uncompress(self) -> None:
        if self.uncompress_popen:
            self.uncompress_popen.kill()

    def delete_last_uncompress(self):
        if self.last_dst_folder.exists():
            # Delete directory when cancel extract
            threading.Thread(
                target=shutil.rmtree, args=(str(self.last_dst_folder),)
            ).start()

    def uncompress(self, file: Path, dst_dir: Path, q: Queue) -> dict:
        """
        Extract `file` into `dst_dir` and post exactly one result to `q`.

        Every exit path must answer the queue: the caller blocks on it and
        an unanswered queue froze the whole window. The password prompt is
        part of that promise: when it does not answer within
        `PASSWORD_TIMEOUT` seconds the extraction is reported as cancelled
        instead of waiting forever.
        """
        try:
            result = self.uncompress_worker(file, dst_dir)
        except Exception as e:
            result = {
                "status": False,
                "msg": f"{_('Ha ocurrido algún error')}:\n{e}",
            }

        q.put(result)
        return result

    def uncompress_worker(self, file: Path, dst_dir: Path) -> dict:
        """
        Do the extraction work and return the result
        """
        if not self.EXEC_SEVEN_Z_TYPE:
            return {
                "status": False,
                "msg": _(
                    "No se encontró el binario 7z necesario para"
                    " descomprimir"
                ),
            }

        if file.is_dir():
            return {
                "status": False,
                "msg": _(("Ha seleccionado una carpeta,")),
            }

        if self.check_file_compressed_ratio(file):
            return {
                "status": False,
                "msg": _(
                    (
                        "El ratio de compresión es demasiado elevado,"
                        " por seguridad, no se descomprimirá"
                    )
                ),
            }

        cmd = [
            self.EXEC_SEVEN_Z_TYPE,
            "l",
            file,
        ]
        p = subprocess.run(cmd, capture_output=True, text=True)

        if p.returncode != 0:
            return {
                "status": False,
                "msg": _("El archivo no es compatible con 7z"),
            }

        # Only test password to check if the file have
        cmd = [self.EXEC_SEVEN_Z_TYPE, "t", file, "-pNothingTheNothing123"]

        check_pass = subprocess.run(cmd, capture_output=True, text=True)

        password = ""

        if "password" in check_pass.stderr:
            to_work = Queue()
            self.compression_win.get_archivo_password(to_work, file)

            try:
                pass_response = to_work.get(timeout=self.PASSWORD_TIMEOUT)
            except Empty:
                # The dialog never answered: same outcome as cancelling it,
                # and `uncompress` still posts it to the caller.
                return {
                    "status": False,
                    "msg": _("Cancelado en la solicitud de contraseña"),
                }

            if pass_response["status"]:
                password = pass_response["msg"]
            else:
                return {
                    "status": False,
                    "msg": _("Cancelado en la solicitud de contraseña"),
                }

        return self.uncompress_file_with_7z(file, dst_dir, password)

    def uncompress_file_with_7z(
        self, path: Path, dst_dir: Path, password: str
    ) -> None:

        import secrets
        import string

        dst_zip_folder = Path(f"{dst_dir}/{path.stem}")

        while dst_zip_folder.exists():
            text = "".join(
                secrets.choice(string.ascii_letters + string.digits)
                for _ in range(1)
            )
            dst_zip_folder = Path(f"{dst_zip_folder}{text}")

        cmd = [
            self.EXEC_SEVEN_Z_TYPE,
            "x",
            path,
            f"-o{dst_zip_folder}",
            f"-p{password}",
            "-aou",
        ]

        master_df, slave_fd = pty.openpty()
        self.uncompress_popen = subprocess.Popen(
            cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd, text=True
        )
        os.close(slave_fd)

        self.last_path = path
        self.last_dst_folder = dst_zip_folder

        while self.uncompress_popen.poll() is None:
            try:
                output = os.read(master_df, 1024)
                if not output:
                    break
                texto = output.decode("utf-8")

                if "Wrong password" in texto:
                    if self.uncompress_popen:
                        self.uncompress_popen.kill()
                    return {
                        "status": False,
                        "msg": _("contraseña errónea"),
                    }

                match = re.search(r"(.{2})%", texto)
                if match:
                    percent = int(match.group(1))
                    self.compression_win.set_percent(percent)
            except OSError:
                continue
        return {
            "status": True,
            "msg": _("El proceso finalizó satisfactoriamente"),
        }

    def compress_work(
        self,
        compress_win: Gtk.Window,
        win: Gtk.ApplicationWindow,
        progress: Gtk.ProgressBar,
        cmd: str,
        file_name: str,
        output_file: str,
        dst_explorer: "explorer",  # noqa: F821
    ) -> None:

        if win.config.SWITCH_COMPRESS_STATUS:
            GLib.idle_add(compress_win.to_background, None)

        master_df, slave_fd = pty.openpty()
        compress_win.compress_popen = subprocess.Popen(
            cmd, stdin=slave_fd, stdout=slave_fd, stderr=slave_fd, text=True
        )
        os.close(slave_fd)

        while compress_win.compress_popen.poll() is None:
            try:
                output = os.read(master_df, 1024)
                if not output:
                    break
                texto = output.decode("utf-8")

                if "Everything is Ok" in texto:
                    GLib.idle_add(progress.set_fraction, 1)
                    GLib.idle_add(
                        dst_explorer.load_new_path, compress_win.dst_dir
                    )

                match = re.search(r"(.{2})%", texto)
                if match:
                    fraction = int(match.group(1)) / 100
                    GLib.idle_add(progress.set_fraction, fraction)
                    if dst_explorer.actual_path == compress_win.dst_dir:
                        GLib.idle_add(
                            dst_explorer.load_new_path, compress_win.dst_dir
                        )
            except OSError:
                continue

        if compress_win.stop_compress:
            GLib.idle_add(progress.set_fraction, 0)
            for i in compress_win.dst_dir.iterdir():
                if file_name in str(i) and output_file in str(i):
                    i.unlink()
        else:
            GLib.idle_add(progress.set_fraction, 1)
            compress_win.compress_activate = False
            compress_win.stop_compress = False
            compress_win.btn_extract.set_label(label=_("Comprimir"))

        compress_win.compress_popen = None

    def get_dst_suficient_space(self, file_list: list, dst_dir: Path) -> bool:
        total_size_uncompressed_all_files = 0
        for file in file_list:
            cmd = [self.EXEC_SEVEN_Z_TYPE, "l", file]
            res = subprocess.run(cmd, capture_output=True, text=True)

            if res.returncode != 0:
                continue

            total_size = None

            for line in res.stdout.splitlines():
                m = re.search(r"\s+(\d+)\s+(\d+)\s+\d+\s+files", line)
                if m:
                    total_size = int(m.group(1))
                    total_size_uncompressed_all_files += total_size
                    break

        free_space = shutil.disk_usage(dst_dir).free
        return total_size_uncompressed_all_files < free_space

    def check_file_compressed_ratio(self, file: Path) -> bool:
        """
        True when the archive expands to an unsafe ratio.

        An archive whose sizes cannot be read is not treated as unsafe:
        returning None here silently disabled the guard and could raise
        TypeError on the division.
        """
        if not self.EXEC_SEVEN_Z_TYPE:
            return False

        cmd = [self.EXEC_SEVEN_Z_TYPE, "l", file]
        res = subprocess.run(cmd, capture_output=True, text=True)

        if res.returncode != 0:
            return False

        total_size_uncompressed = None
        total_size_compressed = None

        for line in res.stdout.splitlines():
            m = re.search(r"\s+(\d+)\s+(\d+)\s+\d+\s+files", line)
            if m:
                total_size_uncompressed = int(m.group(1))
                total_size_compressed = int(m.group(2))
                break

        if total_size_uncompressed is None or total_size_compressed is None:
            return False

        if total_size_compressed == 0:
            total_size_compressed = 0.1

        return (total_size_uncompressed / total_size_compressed) > 500

    def validate_7zip_installed(self) -> str:
        """
        Return the 7z binary to use, or an empty string when none is usable.

        Returning a path without checking that it exists and is executable
        made every later call fail inside a worker thread with
        FileNotFoundError, leaving the caller waiting forever.
        """
        import App

        on_path = shutil.which("7z")

        if on_path:
            return on_path

        bundled = Path(f"{App.APP_HOME}/files/7zip/7z")

        if bundled.is_file() and os.access(bundled, os.X_OK):
            return str(bundled)

        return ""
