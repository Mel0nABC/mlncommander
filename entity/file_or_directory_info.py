# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
from pathlib import Path
from datetime import datetime
import os
import stat
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GObject  # noqa: E402


# The explorer shows one date format and one placeholder for a symlink whose
# target is gone; both live here so an eagerly built row and a row enriched
# later cannot disagree.
DATE_FORMAT = "%d/%m/%Y %H:%M"
BROKEN_LINK_DATE = "01/01/1970 00:00"
BROKEN_LINK_SIZE = "0 bytes"
BROKEN_LINK_PERMISSIONS = "l---"


def read_entry_metadata(path: Path, entry=None) -> dict:
    """
    Read the metadata the explorer shows for one path.

    This is the single owner of the per-path rules: the eager constructor and
    the background enrichment of the progressive listing both call it, so a
    row built in one pass and a row filled later always match.

    `entry` is the `os.DirEntry` of the names-only pass. Its stat is taken
    with `follow_symlinks=False`, which is served from the directory entry
    type without an extra syscall; only a symlink is looked at through its
    target, because that is what the explorer shows for one.

    Only reads the filesystem: call it from any thread, but apply its result
    on the main thread (`File_or_directory_info.apply_metadata`).
    """
    from controls.actions import Actions
    from utilities.file_manager import File_manager

    path = Path(path)

    if entry is not None:
        link_stat = entry.stat(follow_symlinks=False)
        is_sys_link = entry.is_symlink()
    else:
        link_stat = os.lstat(path)
        is_sys_link = stat.S_ISLNK(link_stat.st_mode)

    if is_sys_link:
        try:
            if entry is not None:
                shown_stat = entry.stat(follow_symlinks=True)
            else:
                shown_stat = os.stat(path)
            is_directory = stat.S_ISDIR(shown_stat.st_mode)
            link_broken = False
        except OSError:
            is_directory = False
            link_broken = True
    else:
        shown_stat = link_stat
        is_directory = stat.S_ISDIR(link_stat.st_mode)
        link_broken = False

    is_compressed = Actions().is_path_compressed_file(path)

    if link_broken:
        return {
            "is_directory": False,
            "is_sys_link": True,
            "is_compressed": is_compressed,
            "type": "LN BREAK",
            "size": BROKEN_LINK_SIZE,
            "size_number": 0,
            "date_created_str": BROKEN_LINK_DATE,
            "date_created_float": 0.0,
            "permissions": BROKEN_LINK_PERMISSIONS,
        }

    date_created_float = shown_stat.st_ctime

    if is_directory:
        size = "DIR"
        size_number = 0
        type_str = "DIR"
    else:
        size_number = int(shown_stat.st_size)
        size = File_manager().get_size_and_unit(size_number)
        type_str = "FILE"

    return {
        "is_directory": is_directory,
        "is_sys_link": is_sys_link,
        "is_compressed": is_compressed,
        "type": type_str,
        "size": size,
        "size_number": size_number,
        "date_created_str": datetime.fromtimestamp(
            date_created_float
        ).strftime(DATE_FORMAT),
        "date_created_float": date_created_float,
        "permissions": stat.filemode(shown_stat.st_mode)[1:],
    }


class File_or_directory_info(GObject.Object):

    __gtype_name__ = "File_or_directory_info"

    # `path` is the only GObject property left: the selected-items views read
    # it with `get_property("path")`. Every other field is a plain attribute,
    # because a GObject property write costs a few microseconds and one entry
    # needs nine of them: that alone was most of the model construction of a
    # directory with thousands of entries (S24). The column view reads the
    # rest with `getattr`.
    path = GObject.Property(type=GObject.TYPE_STRING, default="")

    def __init__(
        self,
        path: Path,
        zip_type: bool = False,
        names_only: bool = False,
    ):
        super().__init__()
        self.path: str = str(path)
        self.path_file = Path(path)
        self.name: str = self.path_file.name
        self.full_path = None
        self.type = ""
        self.is_compressed = False
        self.is_directory: bool = False
        self.is_sys_link: bool = False
        self.size = ""
        self.size_number = 0
        self.date_created_str = ""
        self.date_created_float = 0.0
        self.permissions = ""

        # Phase one of the progressive listing (S25): only the name is known
        # here, so this path may not stat the entry, probe for a compressed
        # file nor look a permission up. The caller sets the type from the
        # directory entry and the enrichment fills the rest later.
        if names_only:
            return

        self.is_directory: bool = Path(path).is_dir()
        self.is_sys_link: bool = self.path_file.is_symlink()

        from controls.actions import Actions

        action = Actions()
        self.is_compressed = action.is_path_compressed_file(Path(path))

        if not zip_type:
            self.filter_file_or_sys_link()

    def filter_file_or_sys_link(self) -> None:
        """
        Fill type, size, date and permissions of one path.
        """

        self.apply_metadata(read_entry_metadata(self.path_file))

    def apply_metadata(self, metadata: dict) -> None:
        """
        Apply metadata read by `read_entry_metadata`.

        Main thread only: this mutates the GObject the column view binds to.
        """

        self.is_directory = metadata["is_directory"]
        self.is_sys_link = metadata["is_sys_link"]
        self.is_compressed = metadata["is_compressed"]
        self.type = metadata["type"]
        self.size = metadata["size"]
        self.size_number = metadata["size_number"]
        self.date_created_str = metadata["date_created_str"]
        self.date_created_float = metadata["date_created_float"]
        self.permissions = metadata["permissions"]

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "name": self.name,
            "is_directory": self.is_directory,
            "is_sys_link": self.is_sys_link,
            "type": self.type,
            "size": self.size,
            "date_created_str": self.date_created_str,
            "permissions": self.permissions,
        }
