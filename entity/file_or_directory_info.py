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

# Groups of the documented listing order: the back row first, then
# directories, then files (S27). Phase one and every column sorter read the
# same groups, so clicking a column header cannot invent a different order.
BACK_GROUP = 0
DIRECTORY_GROUP = 1
FILE_GROUP = 2


def listing_group(name: str, type_str: str) -> int:
    """The group of one row in the documented explorer order."""
    if name == "..":
        return BACK_GROUP
    if type_str == "DIR":
        return DIRECTORY_GROUP
    return FILE_GROUP


def name_sort_key(name: str, type_str: str) -> tuple:
    """
    The documented order of a directory listing (S27).

    The back row comes first, then directories, then files, each by
    lower-case name. Names that only differ in case are ordered by the name
    itself, so the order no longer depends on the order the directory
    happened to be read in.
    """
    return (listing_group(name, type_str), name.lower(), name)


def compare_rows(first, second, attribute: str) -> int:
    """
    Compare two rows for one column, as a `Gtk.CustomSorter` does.

    Directories come before files and the back row before both, whatever the
    column; within a group the values decide, and equal values fall back to
    `name_sort_key`, so a column sorted against phase-one placeholders (all
    equal) shows exactly the phase-one order, and the comparison is always
    antisymmetric as a `GtkSorter` requires.
    """
    group_first = listing_group(first.name, first.type)
    group_second = listing_group(second.name, second.type)
    if group_first != group_second:
        return -1 if group_first < group_second else 1
    if group_first == BACK_GROUP:
        return 0

    if attribute == "name":
        return _compare_names(first.name, second.name)

    value_first = getattr(first, attribute)
    value_second = getattr(second, attribute)
    if value_first != value_second:
        return -1 if value_first < value_second else 1
    return _compare_names(first.name, second.name)


def _compare_names(first: str, second: str) -> int:
    """Compare two names the way `name_sort_key` orders them."""
    lower_first = first.lower()
    lower_second = second.lower()
    if lower_first != lower_second:
        return -1 if lower_first < lower_second else 1
    return (first > second) - (first < second)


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

    # The fields a cell displays are GObject properties, so a cell can bind
    # one with `bind_property(..., SYNC_CREATE)` and follow the background
    # enrichment without the view re-splicing the whole store (S28).
    # `size`, `date_created_str` and `permissions` are written only by the
    # enrichment (and by the eager constructor), never by phase one, so
    # binding them costs a big directory nothing.
    path = GObject.Property(type=GObject.TYPE_STRING, default="")
    size = GObject.Property(type=GObject.TYPE_STRING, default="")
    date_created_str = GObject.Property(
        type=GObject.TYPE_STRING, default=""
    )
    permissions = GObject.Property(type=GObject.TYPE_STRING, default="")

    # `type` is written once for every row of phase one, and a property write
    # costs a few microseconds: 5000 of them are ~15 ms of the model build of
    # a big directory (S24). It stays a plain attribute, and the only cell
    # that has to follow it listens to this signal, which is emitted only
    # when the enrichment really changes the type (a symlink to a directory
    # arrives as a file).
    __gsignals__ = {
        "type-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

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
        self.size_number = 0
        self.date_created_float = 0.0

        # `size`, `date_created_str` and `permissions` are properties with an
        # empty default, so they are not written here: a property write is
        # the expensive part of building one row.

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
        Only a value that really changed is written, so an enriched row that
        matches what phase one painted does not notify the cells that show
        it.
        """

        self.is_directory = metadata["is_directory"]
        self.is_sys_link = metadata["is_sys_link"]
        self.is_compressed = metadata["is_compressed"]
        self.size_number = metadata["size_number"]
        self.date_created_float = metadata["date_created_float"]

        if self.type != metadata["type"]:
            self.type = metadata["type"]
            self.emit("type-changed")

        for field in ("size", "date_created_str", "permissions"):
            value = metadata[field]
            if getattr(self, field) != value:
                setattr(self, field, value)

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
