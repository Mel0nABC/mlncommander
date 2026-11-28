# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from utilities.i18n import _
from entity.file_or_directory_info import (
    File_or_directory_info,
    name_sort_key,
    read_entry_metadata,
)
from entity.properties_enty import PropertiesEnty
from multiprocessing import Queue
from threading import Event, Thread
from queue import Empty
from time import monotonic
import subprocess
from pathlib import Path
import shutil
import pwd
import grp
import stat
import re
import os
import gi
from gi.repository import Gio, Gtk, GLib

gi.require_version("Gtk", "4.0")


# The mount table and the fstab are read to pick the icon of a folder, and one
# icon walks up several parents, so a visible panel used to read both files
# once per ancestor per cell. The parsed tables are kept for a moment instead:
# a mount that appears is still noticed, a second later, while painting a
# directory no longer pays for the reads (S28).
TABLE_TTL = 2.0
_TABLE_CACHE = {}


def read_table(path: str, skip_comments: bool = False) -> list:
    """
    Read the `(device, mount point)` pairs of one mount-like table.
    """
    rows = []
    with open(path) as table:
        for line in table:
            line_clean = line.strip()
            if skip_comments:
                if not line_clean or line_clean.startswith("#"):
                    continue
            dev, mount_point, *_rest = line_clean.split()
            rows.append((dev, Path(mount_point)))
    return rows


def cached_table(path: str, skip_comments: bool = False) -> list:
    """
    The rows of `path`, parsed at most once per `TABLE_TTL`.

    A read that fails raises, exactly as reading the file would, and nothing
    is cached in that case.
    """
    cached = _TABLE_CACHE.get(path)
    now = monotonic()
    if cached is not None and now < cached[0]:
        return cached[1]

    rows = read_table(path, skip_comments)
    _TABLE_CACHE[path] = (now + TABLE_TTL, rows)
    return rows


class Progressive_listing:
    """
    Names-first listing of one directory, with its metadata filling in later.

    Phase one (`build`) runs on the main thread and reads only names and
    directory entry types, so the rows that fit on screen can paint at once.
    Phase two (`enrich`) runs in a worker thread, reads each entry's metadata
    without following its symlink and hands ready rows to `publish` in bounded
    batches. `publish` is the only thing the worker calls, so it must be safe
    to call from another thread (the explorer passes its main-context
    dispatcher).

    Cancelling stops the walk at the next entry and is permanent: a cancelled
    listing never publishes again, so a directory the user already left can
    never touch the model of the one that replaced it. A listing that really
    reached its end calls `on_finished` once, after the last batch, so a view
    can settle the order the enriched values call for (S28).
    """

    # Bound for one delivery: at most this many rows, or whatever is ready
    # after this long, so the main loop never waits for a whole directory.
    BATCH_SIZE = 100
    BATCH_INTERVAL = 0.05

    def __init__(self, path: Path, publish, on_finished=None) -> None:
        self.path = Path(path)
        self.publish = publish
        # Called once, after the last batch, only when the walk reached its
        # end. Like `publish`, it is called from the worker thread.
        self.on_finished = on_finished
        self.store = None
        # (row, dir entry, path) for the entries whose metadata is still
        # pending. The worker reads nothing from the GObject: the path it
        # needs travels beside the row.
        self.entries = []
        self.stop_event = Event()
        self.thread = None

    def build(self):
        """
        Phase one: list the names of `path` and fill the store from them.

        Returns the store, or False when the directory cannot be read, the
        same answer `get_path_list` gives.
        """
        try:
            scanned_entries = []

            with os.scandir(self.path) as scanned:
                for entry in scanned:
                    is_directory = entry.is_dir(follow_symlinks=False)
                    scanned_entries.append(
                        (
                            entry,
                            is_directory,
                            "DIR" if is_directory else "FILE",
                        )
                    )

            # The initial order is the name order of the blocking listing
            # (S27): the back row, then directories, then files, each by
            # lower-case name with case ties ordered by the name itself. The
            # same key drives every column sorter, and sorting the names
            # before the rows exist keeps this off the rows.
            scanned_entries.sort(
                key=lambda item: name_sort_key(item[0].name, item[2])
            )

            store = Gio.ListStore.new(File_or_directory_info)

            if not self.path == Path("/"):
                back_row = File_or_directory_info(path="..")
                back_row.type = "BACK"
                back_row.size = ".."
                back_row.date_created_str = ".."
                back_row.permissions = ".."

                store.append(back_row)

            entries = []

            for entry, is_directory, type_str in scanned_entries:
                row = File_or_directory_info(
                    path=entry.path, names_only=True
                )
                row.is_directory = is_directory
                row.type = type_str
                entries.append((row, entry, row.path_file))
                store.append(row)

        except OSError as e:
            print(e)
            return False

        self.store = store
        self.entries = entries
        return store

    def start(self) -> None:
        """
        Start phase two in a worker thread.

        Main thread only: the worker never touches Gtk nor the rows, it only
        calls `publish`, which hands them to the main context.
        """
        if self.thread is not None or not self.entries:
            return

        self.thread = Thread(target=self.enrich, daemon=True)
        self.thread.start()

    def enrich(self) -> None:
        """
        Publish the pending metadata in bounded batches. Worker thread.
        """
        batch = []
        last = monotonic()

        for row, entry, entry_path in self.entries:
            if self.stop_event.is_set():
                return

            try:
                metadata = read_entry_metadata(entry_path, entry)
            except OSError:
                # The entry vanished between the two passes: keep the row as
                # phase one painted it instead of failing the listing.
                continue

            batch.append((row, metadata))
            now = monotonic()

            if (
                len(batch) >= self.BATCH_SIZE
                or now - last >= self.BATCH_INTERVAL
            ):
                if self.stop_event.is_set():
                    return

                self.publish(batch)
                batch = []
                last = now

        if batch and not self.stop_event.is_set():
            self.publish(batch)

        if not self.stop_event.is_set() and self.on_finished is not None:
            self.on_finished()

    def cancel(self) -> None:
        """Stop the enrichment; the listing never publishes afterwards."""
        self.stop_event.set()


class File_manager:

    # A sudo that keeps re-prompting never closes the pty, so the read needs
    # a deadline: `SUDO_TIMEOUT` bounds every wait for output, and a child
    # that exceeds it is terminated instead of hanging the caller thread.
    # A wrong password is caught by its re-prompt within milliseconds, so this
    # deadline is only the last-resort guard against a stuck sudo. It must stay
    # generous: killing a legitimate silent `chown -R` halfway leaves the tree
    # half-changed, which is worse than waiting for a real command to finish.
    SUDO_TIMEOUT = 300.0
    SUDO_KILL_GRACE = 5.0
    SUDO_READ_CHUNK = 1024
    # sudo asks for the password once, and asks again after rejecting it. The
    # prompt is recognised by its own shape, never by a phrase a command could
    # print, and `SUDO_CHILD_LOCALE` pins the child locale so this line is the
    # untranslated message whatever locale the user runs the application in.
    SUDO_PROMPT = re.compile(r"\[sudo\] password for [^\n:]*: ")
    SUDO_CHILD_LOCALE = {"LC_ALL": "C", "LANG": "C", "LANGUAGE": "C"}
    # The fixed locale above is for sudo itself. The command it runs must
    # report its own errors in the user's language again (S20), so the locale
    # is re-applied for that command only, as one `env` assignment inside the
    # argument vector. A locale is one token of letters, digits and `.@_-`
    # that starts with a letter or digit, so a value taken from the environment
    # can never split into extra arguments nor look like an `env` option and
    # never reaches a shell; anything else falls back to a fixed UTF-8 one.
    LOCALE_ENV_VARS = ("LC_ALL", "LC_MESSAGES", "LANG")
    LOCALE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9.@_-]{0,63}")
    LOCALE_FALLBACK = "C.UTF-8"
    # Locales that are already untranslated: sudo's forced locale is the
    # caller's locale, so there is nothing to restore and no assignment is
    # added to the vector.
    LOCALE_UNTRANSLATED = ("C", "POSIX")

    def __init__(self):
        self.STOP_PROCESS = False

    def get_path_list(self, path: Path) -> Gio.ListStore:
        """
        Returns io.ListStore of files and directorys from path "path"
        or False is have any problem.
        """
        list_content = Gio.ListStore.new(File_or_directory_info)

        try:
            if not path == Path("/"):
                back_row = File_or_directory_info(path="..")
                back_row.type = "BACK"
                back_row.size = ".."
                back_row.date_created_str = ".."
                back_row.permissions = ".."

                list_content.append(back_row)

            # Sorted list with, .., directorys and files

            q = Queue()
            p = Thread(target=self.get_sorted_dir, args=(path, q))
            p.start()

            try:
                msg = q.get(timeout=60)
            except Empty:
                # threading.Thread has no exitcode attribute and the previous
                # branch was unreachable with a blocking read
                print(f"Timeout listing {path}")
                return False

            if msg["status"]:
                ordered_list = msg["data"]
                for content in ordered_list:
                    new_info = File_or_directory_info(content.absolute())
                    list_content.append(new_info)
            else:
                return False

            return list_content
        except Exception as e:
            print(f"Excepción {e}")

    def custom_key(self, path: Path) -> tuple[int, str]:
        """
        Sort first list_content, '..' first, directorys on midle and files last
        """
        name = path.name
        if name == "..":
            group = 0
        elif path.is_dir():
            group = 1
        else:
            group = 2
        return (group, name.lower())

    def get_sorted_dir(self, path: Path, q: Queue):
        try:
            ordered_list = sorted(path.iterdir(), key=self.custom_key)

            q.put({"status": True, "data": ordered_list})
        except OSError as e:
            print(e)
            q.put({"status": False, "data": e})
        except Exception as e:
            print(e)
            q.put({"status": False, "data": e})

    def check_free_space(self, item_list: list, dst_dir: Path) -> bool:
        """
        Check if have space on destination location
        for copy or move all files and directorys
        """
        total_size = 0

        for item in item_list:
            if item.is_dir():
                for archivo in item.rglob("*"):
                    if archivo.exists():
                        total_size += archivo.stat().st_size
            else:
                total_size += item.stat().st_size

        dst_free_size = self.get_dst_free_size(dst_dir)

        if dst_free_size < total_size:
            return False

        return True

    def get_dst_free_size(self, dst_dir: Path):
        return shutil.disk_usage(dst_dir).free

    def get_type_folder(self, path: Path) -> str:
        """
        Go back through folders until you find what
        type of folder it is, network, local, other
        """
        tmp = path
        result = self.get_type_from_mounts(tmp)
        while not result["status"]:
            tmp = tmp.parent
            if path.is_relative_to(tmp):
                result = self.get_type_from_mounts(tmp)

        return result

    def get_type_from_mounts(self, path: Path) -> dict:
        """
        Gets information from /proc/mount, to know what type of folder it is
        """
        for dev, mount_point in cached_table("/proc/mounts"):
            if mount_point == path:
                if dev.startswith("/dev"):
                    return {"status": "mount", "msg": "local"}
                elif dev.startswith("//"):
                    return {"status": "mount", "msg": "network"}

        return self.get_types_from_fstab(path)

    def get_types_from_fstab(self, path: Path) -> dict:
        """
        Gets information from /etc/fstab, to know what type of folder it is
        """
        for dev, mount_point in cached_table(
            "/etc/fstab", skip_comments=True
        ):
            if mount_point == path:
                if dev.startswith("/dev") or dev.startswith("UUID"):
                    return {"status": "fstab", "msg": "local"}
                elif dev.startswith("//"):
                    return {"status": "fstab", "msg": "network"}

        return {"status": False, "msg": "nothing"}

    def get_permissions(self, path: Path) -> dict:
        try:
            if not path.exists():
                return {
                    "status": False,
                    "msg": _(
                        "La ruta no existe",
                    ),
                }

            mode = os.stat(path).st_mode
            file_permissions = stat.filemode(mode)
            file_permissions_filtered = file_permissions[1:]
        except PermissionError as e:
            return {"status": False, "msg": e}

        return {"status": True, "msg": file_permissions_filtered}

    def get_owner_group(self, path: Path) -> dict:

        try:

            if not path.exists():
                return {
                    "status": False,
                    "msg": _(
                        "La ruta no existe",
                    ),
                }

            st = os.stat(path)
            user_id = st.st_uid
            group_id = st.st_gid
            user_name = pwd.getpwuid(user_id).pw_name
            group_name = grp.getgrgid(group_id).gr_name

        except PermissionError as e:
            return {"status": False, "msg": e}

        return {
            "status": True,
            "msg": {
                "user_name": user_name,
                "group_name": group_name,
            },
        }

    def change_permissions(
        self, win: Gtk.Window = None, path_list: list[PropertiesEnty] = None
    ) -> bool:
        try:
            commands = []
            needs_password = False
            for propertieenty in path_list:
                path = Path(propertieenty.path)
                permissions = propertieenty.permissions
                mode = []
                n = 0
                for i in [3, 6, 9]:
                    mode.append(permissions[n:i])
                    n = i

                penalty_check = False
                if not path.exists():
                    continue

                for i, c in enumerate(mode):
                    if len(c) != 3:
                        penalty_check = True
                        break

                    listc = list(c)
                    if listc[0] not in ["r", "-"]:
                        penalty_check = True
                        break

                    if listc[1] not in ["w", "-"]:
                        penalty_check = True
                        break

                    if listc[2] not in ["x", "-", "s", "t"]:
                        penalty_check = True
                        break

                if penalty_check:
                    return {
                        "status": False,
                        "msg": _(
                            "Hay alguna incongruencia en los permisos",
                        ),
                    }

                mode_str = f"u={mode[0]},g={mode[1]},o={mode[2]}".replace(
                    "-", ""
                )

                if any(c.lower() not in ",=ugorwxst" for c in mode_str):
                    return {
                        "status": False,
                        "msg": _(
                            (
                                "El modo facilitado es incorrecto"
                                ", debe ser tipo entero 'u=rwx,g=rwx,o=rwx'"
                                " puede incluir sticky bit s o t"
                            ),
                        ),
                    }

                actual_user_id = os.getuid()
                st = os.stat(path)
                file_user_id = st.st_uid

                argv = ["chmod"]
                if propertieenty.recursive:
                    argv.append("-R")
                argv.extend([mode_str, str(path)])
                commands.append(argv)

                if actual_user_id != file_user_id:
                    needs_password = True

            if not commands:
                return {
                    "status": False,
                    "msg": _("No hay ninguna ruta válida"),
                }

            return self.execute_cmds(win, commands, needs_password)

        except PermissionError as e:
            return {"status": False, "msg": str(e)}

    def change_owner_group(
        self, win: Gtk.Window, path_list: list[Path]
    ) -> dict:
        try:
            filtered_list = []
            if not path_list:
                return {
                    "status": False,
                    "msg": _(
                        "La lista de rutas vino vacia",
                    ),
                }
            else:
                for propertyenty in path_list:
                    path = Path(propertyenty.path)
                    if not path.exists():
                        continue
                    else:
                        user_str = propertyenty.user_name
                        group_str = propertyenty.group_name
                        try:
                            pwd.getpwnam(user_str)
                        except KeyError:
                            return {
                                "status": False,
                                "msg": f"{_('El usuario no existe')}: "
                                f"{user_str}",
                            }

                        try:
                            grp.getgrnam(group_str)
                        except KeyError:
                            return {
                                "status": False,
                                "msg": f"{_('El grupo no existe')}: "
                                f"{group_str}",
                            }

                        filtered_list.append(propertyenty)

            commands = []
            for propertyenty in filtered_list:

                argv = ["chown"]
                if propertyenty.recursive:
                    argv.append("-R")

                argv.append(
                    f"{propertyenty.user_name}:{propertyenty.group_name}"
                )
                argv.append(str(propertyenty.path))
                commands.append(argv)

            if not commands:
                return {
                    "status": False,
                    "msg": _("No hay ninguna ruta válida"),
                }

            return self.execute_cmds(win, commands, True)

        except PermissionError as e:
            return {"status": False, "msg": str(e)}

    def execute_cmds(
        self, win: Gtk.Window, commands: list[list[str]], with_pass: bool
    ) -> dict:
        """
        Run several argument vectors in order, stopping at the first failure
        """
        for argv in commands:
            result = self.execute_cmd(win, argv, with_pass)

            if not result["status"]:
                return result

        return {"status": True, "msg": True}

    def ask_password(self, win: Gtk.Window) -> str | None:
        """
        Ask the user for a password. Returns None when cancelled.
        """
        q = Queue()

        def work(win: Gtk.Window, q: Queue) -> None:
            from views.pop_up_windows.password_entry import PasswordWindow

            PasswordWindow(win, q, _("Root privileges required"))

        GLib.idle_add(work, win, q)
        answer = q.get().get("msg") or ""

        if str(answer).strip().lower() in ("cancel", ""):
            return None

        return str(answer)

    def execute_cmd(
        self, win: Gtk.Window, argv: list[str], with_pass: bool
    ) -> dict:
        """
        Run a command without a shell.

        Only an argument vector is accepted: a file name containing `;`,
        `$(...)` or spaces stays a single argument and can never be
        interpreted as shell syntax.
        """
        if not isinstance(argv, (list, tuple)) or not argv:
            return {"status": False, "msg": _("Comando no válido")}

        argv = [str(part) for part in argv]

        if shutil.which("pkexec"):
            cmd = (["pkexec"] + argv) if with_pass else argv

            res = subprocess.run(cmd, capture_output=True, text=True)

            if res.returncode != 0:
                return {"status": False, "msg": res.stderr.strip()}

            return {"status": True, "msg": True}

        # No polkit available: ask for the password and feed it on stdin
        if with_pass:
            passwd = self.ask_password(win)

            if passwd is None:
                return {"status": False, "msg": _("Operación cancelada")}

            return self.run_with_sudo(argv, passwd)

        res = subprocess.run(argv, capture_output=True, text=True)

        if res.returncode != 0:
            return {"status": False, "msg": res.stderr.strip()}

        return {"status": True, "msg": True}

    def run_with_sudo(
        self, argv: list[str], passwd: str, spawn=None
    ) -> dict:
        """
        Run `argv` under sudo, writing the password to a pty.

        The password is never part of the command line nor of a shell
        string, so it cannot be exposed in the process list, and the pty echo
        is off so it never comes back in the output. A wrong password makes
        sudo ask for it again instead of closing the pty, so the read stops
        on that second prompt; every other wait is bounded by `SUDO_TIMEOUT`
        and the child is always reaped. Both pty descriptors are closed on
        every path, including a `spawn` that never starts.

        sudo keeps the fixed untranslated locale so its re-prompt stays
        recognisable, and the command itself gets the user's locale back
        through `privileged_argv`.
        """
        import pty

        spawn = spawn or subprocess.Popen
        master_fd, slave_fd = pty.openpty()

        try:
            try:
                self.disable_password_echo(slave_fd)
                process = spawn(
                    ["sudo", "-S", "-k", "--"]
                    + self.privileged_argv(argv),
                    stdin=slave_fd,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    text=True,
                    env=self.sudo_child_env(),
                )
            except Exception as error:
                # Any failure to start is reported, never raised, and still
                # leaves no descriptor behind.
                return {"status": False, "msg": str(error)}
            finally:
                # The child holds its own copy of the slave now. This copy is
                # closed here exactly once: keeping it open would stop the
                # master read from ever seeing EOF.
                self.close_descriptor(slave_fd)

            output, rejected = self.answer_password(
                master_fd, process, passwd
            )

            return self.sudo_result(process.returncode, output, rejected)
        finally:
            self.close_descriptor(master_fd)

    def answer_password(self, master_fd: int, process, passwd: str) -> tuple:
        """
        Write the password and read until the child ends or rejects it.

        The child is reaped here, so a rejected password, a stuck child and
        a clean exit all leave no zombie behind.
        """
        try:
            try:
                os.write(master_fd, (passwd + "\n").encode())
            except OSError:
                pass

            return self.read_sudo_output(master_fd, process)
        finally:
            self.reap_process(process)

    @staticmethod
    def close_descriptor(fd: int) -> None:
        """Close `fd`, ignoring a descriptor that is already gone."""
        try:
            os.close(fd)
        except OSError:
            pass

    def sudo_child_env(self) -> dict:
        """
        Environment of the sudo child: this process's, with a fixed locale.

        sudo translates its own messages in 34 locales, so a prompt-based
        detection would need a table of them. Instead the child runs with an
        untranslated locale (`LC_ALL` outranks every other locale variable)
        and sudo's prompt is the same English line everywhere. The password
        is never part of this environment, and the command gets the user's
        locale back through the argument vector, not through this mapping.
        """
        env = dict(os.environ)
        env.update(self.SUDO_CHILD_LOCALE)

        return env

    def requested_locale(self) -> str | None:
        """
        The locale the user runs the application in, or None when unset.

        `LC_ALL` outranks `LC_MESSAGES`, which outranks `LANG`, exactly as
        the C library resolves them. An empty value counts as unset.
        """
        for name in self.LOCALE_ENV_VARS:
            value = os.environ.get(name)
            if value:
                return value

        return None

    def command_locale(self) -> str | None:
        """
        The locale to restore for the privileged command, or None.

        A value is only used when it is a single safe token: anything else
        (shell syntax, whitespace, an option-looking value, an over-long
        value) falls back to a fixed locale instead of being passed on. An
        already untranslated locale is left alone, because sudo's forced
        locale already is the caller's locale.
        """
        requested = self.requested_locale()

        if requested is None:
            return None

        if not self.LOCALE_TOKEN.fullmatch(requested):
            return self.LOCALE_FALLBACK

        if requested in self.LOCALE_UNTRANSLATED:
            return None

        return requested

    def privileged_argv(self, argv: list[str]) -> list[str]:
        """
        The command vector to run after `sudo -S -k --`, with its locale.

        sudo keeps the untranslated locale, so the command is started through
        `env` with one validated `LC_ALL` assignment. The assignment is built
        here as a single argument: no shell is involved, user data is never
        interpolated, and an unsafe environment value becomes the fallback
        locale instead of extra arguments. The password is not part of it.
        """
        command = [str(part) for part in argv]
        locale = self.command_locale()

        if locale is None:
            return command

        return ["env", f"LC_ALL={locale}"] + command

    def disable_password_echo(self, slave_fd: int) -> None:
        """
        Stop the pty line discipline from echoing the password back.

        Without this the password written to the master would be echoed by
        the terminal and end up in the failure message shown to the user.
        """
        import termios

        try:
            attributes = termios.tcgetattr(slave_fd)
            attributes[3] &= ~(termios.ECHO | termios.ECHOE | termios.ECHOK)
            termios.tcsetattr(slave_fd, termios.TCSANOW, attributes)
        except termios.error:
            # Without a termios layer the read is still bounded below.
            pass

    def read_sudo_output(self, master_fd: int, process) -> tuple:
        """
        Read the child output until it ends, it stalls or it re-prompts.

        Every wait for output is bounded by `SUDO_TIMEOUT`, and a password
        re-prompt stops the read at once instead of waiting for input that
        will never be written. Returns the decoded output and whether sudo
        had already rejected the password.
        """
        import select

        collected = b""

        while True:
            try:
                ready, _, _ = select.select(
                    [master_fd], [], [], self.SUDO_TIMEOUT
                )
            except OSError:
                break

            if not ready:
                # No output within the deadline: the child is waiting for
                # something that will never arrive, such as a second
                # password. The caller terminates it.
                break

            try:
                chunk = os.read(master_fd, self.SUDO_READ_CHUNK)
            except OSError:
                break

            if not chunk:
                break

            collected += chunk
            output = collected.decode("utf-8", errors="replace")

            if self.answered_wrong_password(output):
                return output, True

        return collected.decode("utf-8", errors="replace"), False

    def answered_wrong_password(self, output: str) -> bool:
        """
        True when sudo already asked for the password again.

        sudo writes its prompt before reading the password and writes it
        again after rejecting it, so the rejection is a second prompt at the
        very end of the output: sudo is waiting for input, so nothing
        follows it. Command output that merely mentions a phrase sudo also
        uses, or even a command that prints a prompt-shaped line of its own,
        does not end that way, so neither can stop a running command nor turn
        a finished command into a wrong password.
        """
        prompts = list(self.SUDO_PROMPT.finditer(output))

        return len(prompts) > 1 and output.endswith(prompts[-1].group(0))

    def reap_process(self, process) -> None:
        """
        Terminate the child when it is still alive and always reap it.

        A killed but never waited child stays a zombie and keeps the pty
        open, so both the termination and the wait happen here.
        """
        if process.poll() is None:
            process.terminate()

            try:
                process.wait(timeout=self.SUDO_KILL_GRACE)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        else:
            process.wait()

    def sudo_result(
        self, returncode: int | None, output: str, rejected: bool = False
    ) -> dict:
        """Map the child result to the outcome the caller already shows."""
        if returncode == 0:
            return {"status": True, "msg": True}

        if rejected:
            return {"status": False, "msg": _("Password incorrecto")}

        return {
            "status": False,
            "msg": output.strip() or _("La operación falló"),
        }

    def properties_path_list(
        self, path_list: list[Path], progress_callback=None
    ) -> dict:
        folders = 0
        files = 0
        total_size = 0

        for path in path_list:
            if self.STOP_PROCESS:
                break
            result = self.properties_path(path, progress_callback)

            folders += result["folders"]
            files += result["files"]
            total_size += result["total_size"]

        return {"folders": folders, "files": files, "total_size": total_size}

    def properties_path(self, path: Path, progress_callback=None) -> dict:

        if path.is_dir():
            folders = 0
            files = 0
            size = 0

            for f in path.rglob("*"):
                if self.STOP_PROCESS:
                    break
                if progress_callback is not None:
                    progress_callback(str(f.name))
                if f.is_file():
                    size += f.stat().st_size
                    files += 1
                else:
                    folders += 1

            return {"folders": folders, "files": files, "total_size": size}
        else:
            return {
                "folders": 0,
                "files": 1,
                "total_size": path.stat().st_size,
            }

    def get_size_and_unit(self, bytes_int: int) -> str:
        """
        Transforms bytes to the unit immediately preceding having decimal
        type 0.9 and assigns the unit
        """
        KBYTES = 1024
        start = True
        count = 0
        unit = ""
        while start:

            if not bytes_int > KBYTES:
                start = False
                continue

            bytes_int = bytes_int / KBYTES
            if bytes_int > 1:
                count += 1
            else:
                start = False

        if count == 0:
            unit = "Bytes"

        if count == 1:
            unit = "KB"

        if count == 2:
            unit = "MB"

        if count == 3:
            unit = "GB"

        if count == 4:
            unit = "TB"

        return f"{round(bytes_int, 2)}{unit}"

    def set_stop(self, stop: bool) -> None:
        self.STOP_PROCESS = stop

    def mount_or_umount(
        self, win: Gtk.ApplicationWindow, path: Path, mount: bool
    ) -> dict:

        argv = ["mount" if mount else "umount", str(path)]

        return self.execute_cmd(win, argv, True)
