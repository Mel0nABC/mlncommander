# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Checks for the progressive listing of the explorer (S24-S28).

Entering a directory with thousands of entries must paint its rows from a
names-only pass that never stats an entry, in the order the blocking listing
used (directories first, then files, both by name), and the metadata must
arrive in bounded batches published from a worker thread and show up in the
cells that are already bound. The listing, the order and the row
notifications need no display; the cell rebinding is also checked through a
real `Gtk.ColumnView` when a display is available, and those cases skip
otherwise.
"""

import functools
import os
import stat
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio, GObject  # noqa: E402

from entity.file_or_directory_info import (  # noqa: E402
    File_or_directory_info,
    compare_rows,
    name_sort_key,
    read_entry_metadata,
)
from utilities.file_manager import File_manager, Progressive_listing  # noqa

DISPLAY_AVAILABLE = bool(
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
)


def explorer_module():
    """Import the explorer lazily, so the headless suite stays importable."""
    import views.mlncommander_explorer as module

    return module


def pump_main_context(milliseconds: int = 200) -> None:
    """Run the default main context for a bounded time."""
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + milliseconds * 1000
    while GLib.get_monotonic_time() < deadline:
        while context.iteration(False):
            pass
        time.sleep(0.002)


def pump_until(predicate, milliseconds: int = 4000) -> bool:
    """Run the main context until `predicate` holds, or the time is out."""
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = GLib.get_monotonic_time() + milliseconds * 1000
    while GLib.get_monotonic_time() < deadline:
        if predicate():
            return True
        while context.iteration(False):
            pass
        time.sleep(0.002)
    return bool(predicate())


def enriched_metadata(row, **overrides) -> dict:
    """A complete metadata dictionary for an already listed row."""
    metadata = {
        "is_directory": row.type == "DIR",
        "is_sys_link": False,
        "is_compressed": False,
        "type": "DIR" if row.type == "DIR" else "FILE",
        "size": "DIR" if row.type == "DIR" else "1.00KB",
        "size_number": 0 if row.type == "DIR" else 1024,
        "date_created_str": "01/01/2024 00:00",
        "date_created_float": 1704067200.0,
        "permissions": "rw-r--r--",
    }
    metadata.update(overrides)
    return metadata


def _stat_result(mode: int, size: int, ctime: float) -> os.stat_result:
    return os.stat_result(
        (mode, 1, 1, 1, 1000, 1000, size, ctime, ctime, ctime)
    )


class FakeDirEntry:
    """`os.DirEntry` stand-in that records every stat taken on it."""

    def __init__(
        self,
        name: str,
        directory: bool = False,
        symlink: bool = False,
        size: int = 4096,
        target_exists: bool = True,
        stat_delay: float = 0.0,
        ctime: float = 1700000000.0,
    ):
        self.name = name
        self.path = f"/fake/listing/{name}"
        self.directory = directory
        self.symlink = symlink
        self.size = size
        self.target_exists = target_exists
        self.stat_delay = stat_delay
        self.ctime = ctime
        self.stat_calls = []

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        if not follow_symlinks:
            return self.directory and not self.symlink
        return self.directory and (self.target_exists or not self.symlink)

    def is_symlink(self) -> bool:
        return self.symlink

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        self.stat_calls.append(follow_symlinks)
        if self.stat_delay:
            time.sleep(self.stat_delay)
        if self.symlink and follow_symlinks:
            if not self.target_exists:
                raise FileNotFoundError(2, "No such file", self.path)
            return _stat_result(stat.S_IFREG | 0o644, self.size, self.ctime)
        if self.symlink:
            return _stat_result(
                stat.S_IFLNK | 0o777, len(self.name), self.ctime
            )
        mode = stat.S_IFDIR if self.directory else stat.S_IFREG
        size = 0 if self.directory else self.size
        return _stat_result(mode | 0o644, size, self.ctime)


class FakeScandir:
    """Directory iterator over fake entries, used to patch `os.scandir`."""

    def __init__(self, entries):
        self.entries = list(entries)

    def __call__(self, path):
        return self

    def __enter__(self):
        return iter(self.entries)

    def __exit__(self, *exc_info):
        return False


class Progressive_listing_tests(unittest.TestCase):
    def build(self, entries, publish=None):
        """Build phase one over fake entries and count every stat."""
        calls = []

        def publish_batch(batch):
            if publish is not None:
                publish(batch)

        listing = Progressive_listing(Path("/fake/listing"), publish_batch)
        with (
            mock.patch.object(os, "scandir", FakeScandir(entries)),
            mock.patch.object(os, "stat", wraps=os.stat) as stat_calls,
            mock.patch.object(os, "lstat", wraps=os.lstat) as lstat_calls,
        ):
            store = listing.build()

        for call in stat_calls.call_args_list:
            if call.args and "/fake/listing/" in str(call.args[0]):
                calls.append(call)
        for call in lstat_calls.call_args_list:
            if call.args and "/fake/listing/" in str(call.args[0]):
                calls.append(call)

        return listing, store, calls

    def start_and_wait(self, listing, timeout=10.0):
        listing.start()
        self.assertIsNotNone(listing.thread)
        listing.thread.join(timeout)
        self.assertFalse(
            listing.thread.is_alive(), "the enrichment never finished"
        )

    def apply_batch(self, batch):
        """Apply one published batch the way the main context does."""
        for row, metadata in batch:
            row.apply_metadata(metadata)

    # Phase one: names only, no stat per entry (S25)

    def test_first_phase_lists_names_without_statting_entries(self):
        entries = [
            FakeDirEntry("beta", directory=True),
            FakeDirEntry("alpha.txt"),
            FakeDirEntry("gamma.log"),
        ]
        listing, store, path_calls = self.build(entries)

        self.assertEqual(path_calls, [], "phase one stat'ed an entry")
        for entry in entries:
            self.assertEqual(
                entry.stat_calls,
                [],
                f"phase one stat'ed {entry.name}",
            )

        self.assertIsInstance(store, Gio.ListStore)
        names = [store[i].name for i in range(store.get_n_items())]
        self.assertEqual(names, ["..", "beta", "alpha.txt", "gamma.log"])

        back_row = store[0]
        self.assertEqual(back_row.type, "BACK")

        row = store[1]
        self.assertEqual(row.type, "DIR")
        self.assertTrue(row.is_directory)
        self.assertEqual(row.size, "")
        self.assertEqual(row.permissions, "")
        self.assertEqual(row.date_created_str, "")
        self.assertFalse(row.is_compressed)

        file_row = store[2]
        self.assertEqual(file_row.type, "FILE")
        self.assertFalse(file_row.is_directory)

        self.assertEqual(listing.store, store)
        self.assertEqual(len(listing.entries), 3)

    def test_first_phase_keeps_the_name_order_directories_first(self):
        entries = [
            FakeDirEntry("Zulu.txt"),
            FakeDirEntry("delta", directory=True),
            FakeDirEntry("Alpha.txt"),
            FakeDirEntry("bravo", directory=True),
        ]
        _listing, store, _calls = self.build(entries)

        names = [store[i].name for i in range(store.get_n_items())]
        self.assertEqual(
            names, ["..", "bravo", "delta", "Alpha.txt", "Zulu.txt"]
        )

    def test_first_phase_order_is_the_documented_one(self):
        # S27: the same order the blocking listing showed, and now
        # deterministic for names that only differ in case.
        entries = [
            FakeDirEntry("mpicc"),
            FakeDirEntry("Zulu.txt"),
            FakeDirEntry("delta", directory=True),
            FakeDirEntry("Alpha.txt"),
            FakeDirEntry("mpiCC"),
            FakeDirEntry("bravo", directory=True),
            FakeDirEntry("alpha.txt"),
            FakeDirEntry("ALPHA.txt"),
            FakeDirEntry("xdir", directory=True, symlink=True),
        ]
        _listing, store, _calls = self.build(entries)
        names = [store[i].name for i in range(store.get_n_items())]

        self.assertEqual(
            names,
            [
                "..",
                "bravo",
                "delta",
                "ALPHA.txt",
                "Alpha.txt",
                "alpha.txt",
                "mpiCC",
                "mpicc",
                "xdir",
                "Zulu.txt",
            ],
        )

        documented = sorted(
            [("..", "BACK")]
            + [
                (
                    entry.name,
                    "DIR" if entry.is_dir(follow_symlinks=False) else "FILE",
                )
                for entry in entries
            ],
            key=lambda row: name_sort_key(*row),
        )
        self.assertEqual(names, [name for name, _type in documented])

    def test_first_phase_reports_an_unreadable_directory(self):
        listing = Progressive_listing(Path("/fake/listing"), lambda *a: None)

        def denied(path):
            raise PermissionError(13, "Permission denied", str(path))

        with (
            mock.patch.object(os, "scandir", denied),
            mock.patch("builtins.print") as printed,
        ):
            self.assertIs(listing.build(), False)

        self.assertIn("Permission denied", str(printed.call_args))

    # Phase two: bounded batches from a worker (S25, S26)

    def test_metadata_arrives_in_several_bounded_batches(self):
        entries = [FakeDirEntry(f"file{i:03d}.txt") for i in range(250)]
        batches = []
        idents = []

        def publish(batch):
            batches.append([row.name for row, _meta in batch])
            idents.append(threading.get_ident())

        listing, _store, _calls = self.build(entries, publish)
        self.start_and_wait(listing)

        self.assertGreaterEqual(
            len(batches), 3, "the metadata arrived in one blocking pass"
        )
        self.assertLessEqual(
            max(len(batch) for batch in batches),
            Progressive_listing.BATCH_SIZE,
        )
        self.assertEqual(sum(len(batch) for batch in batches), 250)
        self.assertNotIn(
            threading.get_ident(),
            idents,
            "a batch was published on the main thread",
        )
        self.assertTrue(listing.thread.daemon)

    def test_slow_entries_are_batched_by_time(self):
        entries = [
            FakeDirEntry(f"slow{i:02d}.bin", stat_delay=0.005)
            for i in range(20)
        ]
        batches = []

        def publish(batch):
            batches.append(len(batch))

        listing, _store, _calls = self.build(entries, publish)
        with (
            mock.patch.object(type(listing), "BATCH_SIZE", 10_000),
            mock.patch.object(type(listing), "BATCH_INTERVAL", 0.005),
        ):
            self.start_and_wait(listing)

        self.assertGreaterEqual(
            len(batches), 2, "a slow directory was delivered in one pass"
        )
        self.assertLess(max(batches), 20)
        self.assertEqual(sum(batches), 20)

    def test_enrichment_stats_each_entry_once_without_following(self):
        entries = [
            FakeDirEntry("plain.txt", size=4096),
            FakeDirEntry("folder", directory=True),
            FakeDirEntry("link", symlink=True),
        ]
        batches = []

        listing, _store, _calls = self.build(entries, batches.append)
        self.start_and_wait(listing)
        for batch in batches:
            self.apply_batch(batch)

        plain, folder, link = entries
        self.assertEqual(plain.stat_calls, [False])
        self.assertEqual(folder.stat_calls, [False])
        self.assertEqual(
            link.stat_calls,
            [False, True],
            "a symlink must be read first as a link, then as its target",
        )

        rows = {row.name: row for row, _meta in batches[0]}
        expected_size = File_manager().get_size_and_unit(4096)
        expected_date = datetime.fromtimestamp(plain.ctime).strftime(
            "%d/%m/%Y %H:%M"
        )
        self.assertEqual(rows["plain.txt"].size, expected_size)
        self.assertEqual(rows["plain.txt"].permissions, "rw-r--r--")
        self.assertEqual(rows["plain.txt"].size_number, 4096)
        self.assertEqual(rows["plain.txt"].date_created_str, expected_date)
        self.assertEqual(rows["plain.txt"].type, "FILE")
        self.assertEqual(rows["folder"].size, "DIR")
        self.assertEqual(rows["folder"].type, "DIR")
        self.assertEqual(rows["folder"].size_number, 0)
        self.assertTrue(rows["link"].is_sys_link)
        self.assertEqual(rows["link"].permissions, "rw-r--r--")

    def test_broken_symlink_keeps_its_placeholder_row(self):
        entries = [
            FakeDirEntry("gone", symlink=True, target_exists=False),
        ]
        batches = []

        listing, store, _calls = self.build(entries, batches.append)
        self.start_and_wait(listing)
        for batch in batches:
            self.apply_batch(batch)

        row = store[1]
        self.assertEqual(row.type, "LN BREAK")
        self.assertEqual(row.size, "0 bytes")
        self.assertEqual(row.permissions, "l---")
        self.assertEqual(row.date_created_str, "01/01/1970 00:00")
        self.assertEqual(row.date_created_float, 0.0)

    def test_metadata_does_not_need_one_stat_per_entry_either(self):
        entries = [FakeDirEntry(f"file{i}.txt") for i in range(10)]
        listing, _store, _calls = self.build(entries)
        self.start_and_wait(listing)

        for entry in entries:
            self.assertEqual(entry.stat_calls, [False])

    # Cancellation (S26: leaving the directory stops the enrichment)

    def test_cancelling_stops_the_enrichment_promptly(self):
        entries = [
            FakeDirEntry(f"file{i:03d}.txt", stat_delay=0.001)
            for i in range(400)
        ]
        first_batch = threading.Event()
        published = []

        def publish(batch):
            published.append(len(batch))
            first_batch.set()

        listing, _store, _calls = self.build(entries, publish)
        listing.start()
        self.assertTrue(
            first_batch.wait(5.0), "the enrichment never published a batch"
        )

        listing.cancel()
        started = time.monotonic()
        listing.thread.join(2.0)
        elapsed = time.monotonic() - started

        self.assertFalse(listing.thread.is_alive(), "cancel did not stop it")
        self.assertLess(elapsed, 1.0, "cancel was not prompt")
        after_cancel = len(published)
        time.sleep(0.1)
        self.assertEqual(
            len(published), after_cancel, "a cancelled listing kept publishing"
        )
        self.assertLess(sum(published), 400)

    def test_a_cancelled_listing_never_publishes_into_the_new_one(self):
        old_entries = [
            FakeDirEntry(f"old{i:03d}.txt", stat_delay=0.001)
            for i in range(400)
        ]
        new_entries = [FakeDirEntry(f"new{i}.txt") for i in range(6)]
        old_rows = set()
        new_batches = []

        def new_publish(batch):
            new_batches.append(batch)

        old_listing, old_store, _calls = self.build(
            old_entries, lambda *a: None
        )
        old_rows.update(
            old_store[i] for i in range(old_store.get_n_items())
        )
        old_listing.start()

        new_listing, new_store, _calls = self.build(
            new_entries, new_publish
        )
        old_listing.cancel()
        self.start_and_wait(new_listing)

        new_rows = {new_store[i] for i in range(new_store.get_n_items())}
        published_rows = {
            row for batch in new_batches for row, _meta in batch
        }
        self.assertTrue(published_rows.issubset(new_rows | old_rows))
        self.assertEqual(len(published_rows & old_rows), 0)
        self.assertEqual(len(published_rows), 6)

    def test_the_listing_reports_its_end_once(self):
        entries = [FakeDirEntry(f"file{index:02d}.txt") for index in range(5)]
        finished = []
        listing = Progressive_listing(
            Path("/fake/listing"),
            lambda batch: None,
            lambda: finished.append(True),
        )
        with mock.patch.object(os, "scandir", FakeScandir(entries)):
            listing.build()
        self.start_and_wait(listing)

        self.assertEqual(
            finished, [True], "the view never learned the listing was done"
        )

    def test_a_cancelled_listing_never_reports_its_end(self):
        entries = [
            FakeDirEntry(f"file{index:03d}.txt", stat_delay=0.001)
            for index in range(400)
        ]
        finished = []
        published = threading.Event()
        listing = Progressive_listing(
            Path("/fake/listing"),
            lambda batch: published.set(),
            lambda: finished.append(True),
        )
        with mock.patch.object(os, "scandir", FakeScandir(entries)):
            listing.build()
        listing.start()
        self.assertTrue(published.wait(5.0))

        listing.cancel()
        listing.thread.join(2.0)

        self.assertEqual(
            finished, [], "a cancelled listing reported a finished enrichment"
        )

    # Search mode keeps filtering while the metadata arrives (S26)

    def test_search_filters_while_the_metadata_is_pending(self):
        entries = [
            FakeDirEntry(f"report{i:02d}.txt", stat_delay=0.002)
            for i in range(30)
        ]
        entries += [
            FakeDirEntry(f"other{i:02d}.log", stat_delay=0.002)
            for i in range(30)
        ]
        pending = []
        lock = threading.Lock()

        def publish(batch):
            with lock:
                pending.append(batch)

        listing, store, _calls = self.build(entries, publish)
        listing.start()

        # The search entry point removes every row that does not match
        # (`find_name_path` in controls/action_keys.py). Do it while the
        # enrichment is still running, then keep applying batches.
        filtered = False
        deadline = time.monotonic() + 10.0
        while listing.thread.is_alive() and time.monotonic() < deadline:
            with lock:
                ready, pending[:] = list(pending), []
            for batch in ready:
                self.apply_batch(batch)
            if not filtered and store.get_n_items() > 1:
                for index in reversed(range(store.get_n_items())):
                    name = store[index].name
                    if "report" not in name and name != "..":
                        store.remove(index)
                filtered = True
                self.assertEqual(store.get_n_items(), 31)
            time.sleep(0.002)

        self.assertTrue(filtered)
        listing.thread.join(5.0)
        with lock:
            ready, pending[:] = list(pending), []
        for batch in ready:
            self.apply_batch(batch)

        self.assertEqual(
            store.get_n_items(),
            31,
            "the enrichment put filtered rows back",
        )
        for index in range(store.get_n_items()):
            row = store[index]
            if row.name == "..":
                continue
            self.assertIn("report", row.name)
            self.assertNotEqual(
                row.size, "", f"{row.name} never received its metadata"
            )
            self.assertNotEqual(row.permissions, "")

    def test_a_row_keeps_the_path_property_its_readers_use(self):
        # views/pop_up_windows/selected_for_copy_move.py and
        # selected_for_delete.py read the path with get_property("path").
        row = File_or_directory_info(
            path="/fake/listing/x.txt", names_only=True
        )
        self.assertEqual(row.get_property("path"), "/fake/listing/x.txt")
        for field in (
            "path_file",
            "name",
            "type",
            "size",
            "size_number",
            "date_created_str",
            "date_created_float",
            "permissions",
            "is_directory",
            "is_sys_link",
            "is_compressed",
        ):
            self.assertTrue(hasattr(row, field), field)

    # Preserved behaviour of the blocking listing

    def test_full_listing_still_returns_a_complete_store(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "file.txt").write_text("hello")
            store = File_manager().get_path_list(root)

            self.assertIsInstance(store, Gio.ListStore)
            names = [store[i].name for i in range(store.get_n_items())]
            self.assertEqual(names, ["..", "sub", "file.txt"])

            self.assertEqual(store[0].type, "BACK")
            self.assertEqual(store[1].type, "DIR")
            self.assertEqual(store[1].size, "DIR")
            self.assertEqual(store[2].type, "FILE")
            self.assertEqual(store[2].size_number, 5)
            self.assertEqual(store[2].permissions, "rw-r--r--")
            self.assertNotEqual(store[2].date_created_str, "")

    def test_enriched_rows_match_the_eager_constructor(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "file.txt").write_text("hello")
            (root / "archive.zip").write_text("zip")
            (root / "valid_link").symlink_to(root / "file.txt")
            (root / "broken_link").symlink_to(root / "missing")

            batches = []
            eager = {}
            for path in root.iterdir():
                eager[path.name] = File_or_directory_info(path)

            listing = Progressive_listing(root, batches.append)
            store = listing.build()
            self.assertIsInstance(store, Gio.ListStore)
            listing.start()
            listing.thread.join(10.0)
            for batch in batches:
                self.apply_batch(batch)

            enriched = {}
            for index in range(1, store.get_n_items()):
                enriched[store[index].name] = store[index]

            self.assertEqual(set(enriched), set(eager))
            for name, eager_row in eager.items():
                enriched_row = enriched[name]
                self.assertEqual(
                    enriched_row.to_dict(),
                    eager_row.to_dict(),
                    f"{name} differs between eager and enriched rows",
                )
                self.assertEqual(
                    enriched_row.size_number, eager_row.size_number
                )
                self.assertEqual(
                    enriched_row.is_compressed, eager_row.is_compressed
                )
                self.assertEqual(
                    enriched_row.date_created_float,
                    eager_row.date_created_float,
                )


class Row_notification_tests(unittest.TestCase):
    """S28: a row tells its bound cells when an enriched value changes."""

    def row(self):
        row = File_or_directory_info(
            path="/fake/listing/t19.txt", names_only=True
        )
        row.type = "FILE"
        return row

    def test_a_row_exposes_the_values_its_cells_display(self):
        row = self.row()
        row.apply_metadata(enriched_metadata(row, size="42 bytes"))

        # `bind_property` can only bind a GObject property, so the values a
        # text cell shows have to be readable through one.
        self.assertEqual(row.get_property("size"), "42 bytes")
        self.assertEqual(
            row.get_property("date_created_str"), "01/01/2024 00:00"
        )
        self.assertEqual(row.get_property("permissions"), "rw-r--r--")
        # The type is a plain attribute, because phase one writes it for
        # every row and a property write there would slow down a big
        # directory; the icon cell follows the `type-changed` signal instead.
        self.assertEqual(row.type, "FILE")
        self.assertTrue(row.find_property("type") is None)
        self.assertTrue(GObject.signal_lookup("type-changed", type(row)))
        # The name never changes after phase one, so it stays a plain
        # attribute too: no cell has to follow it.
        self.assertEqual(row.name, "t19.txt")

    def test_applying_metadata_notifies_the_fields_it_changes(self):
        row = self.row()
        notified = []
        for field in ("size", "date_created_str", "permissions"):
            # GObject property names are canonical, so `date_created_str` is
            # registered (and notified) as `date-created-str`; reading and
            # binding accept the underscored name, a signal detail does not.
            row.connect(
                f"notify::{field.replace('_', '-')}",
                lambda obj, pspec: notified.append(
                    pspec.name.replace("-", "_")
                ),
            )
        row.connect("type-changed", lambda obj: notified.append("type"))

        row.apply_metadata(
            enriched_metadata(row, type="DIR", is_directory=True)
        )

        self.assertEqual(
            sorted(notified),
            ["date_created_str", "permissions", "size", "type"],
            "a bound cell would keep the phase-one value",
        )

    def test_applying_the_same_values_again_notifies_nothing(self):
        row = self.row()
        metadata = enriched_metadata(row)
        row.apply_metadata(metadata)

        notified = []
        for field in ("size", "date_created_str", "permissions"):
            row.connect(
                f"notify::{field.replace('_', '-')}",
                lambda obj, pspec: notified.append(pspec.name),
            )
        row.connect("type-changed", lambda obj: notified.append("type"))
        row.apply_metadata(metadata)

        self.assertEqual(
            notified, [], "an unchanged value re-notified its bound cell"
        )


class _Splice_recorder:
    """A store proxy that records any attempt to re-splice its rows."""

    def __init__(self, store):
        self.store = store
        self.splices = 0

    def get_n_items(self):
        return self.store.get_n_items()

    def __getitem__(self, index):
        return self.store[index]

    def splice(self, *args, **kwargs):
        self.splices += 1


class _Fake_sorter:
    def __init__(self, primary=None, count=0, order=None):
        self.primary = primary
        self.count = count
        self.order = order

    def get_n_sort_columns(self):
        return self.count

    def get_primary_sort_column(self):
        return self.primary

    def get_primary_sort_order(self):
        return self.order


class _Fake_sort_model:
    def __init__(self, sorter):
        self.sorter = sorter

    def get_sorter(self):
        return self.sorter


class _Fake_column:
    def __init__(self, attribute):
        self.attribute = attribute
        self.sorters = []

    def set_sorter(self, sorter):
        self.sorters.append(sorter)


def batch_host(sort_model=None):
    """The explorer's batch entry points, without the window around them."""
    explorer = explorer_module().Explorer

    class Batch_host:
        apply_metadata_batch = explorer.apply_metadata_batch
        on_enrichment_finished = explorer.on_enrichment_finished

    host = Batch_host()
    host.sort_model = sort_model
    return host


def sort_host(sorter, sort_columns=None):
    """The explorer's re-sort entry points, without the window around them."""
    explorer = explorer_module().Explorer

    class Sort_host:
        resort_after_enrichment = explorer.resort_after_enrichment
        on_enrichment_finished = explorer.on_enrichment_finished
        sort_attribute = explorer.sort_attribute

        def __init__(self):
            self.sort_model = _Fake_sort_model(sorter)
            self.sort_columns = list(sort_columns or [])
            self.reapplied = []

        def sort_by_column(self, column, order):
            self.reapplied.append((column, order))

    return Sort_host()


class Metadata_batch_tests(unittest.TestCase):
    """S28: a batch reaches the rows in place, never through a re-splice."""

    def rows_and_store(self, count=3):
        store = Gio.ListStore.new(File_or_directory_info)
        rows = []
        for index in range(count):
            row = File_or_directory_info(
                path=f"/fake/listing/file{index}.txt", names_only=True
            )
            row.type = "FILE"
            store.append(row)
            rows.append(row)
        return rows, store

    def test_a_batch_updates_the_rows_without_re_splicing_the_store(self):
        rows, store = self.rows_and_store()
        host = batch_host()
        host.store = _Splice_recorder(store)

        host.apply_metadata_batch(
            [(row, enriched_metadata(row)) for row in rows]
        )

        self.assertEqual(
            host.store.splices,
            0,
            "the batch replaced the whole store instead of notifying cells",
        )
        self.assertTrue(
            all(store[index] is row for index, row in enumerate(rows)),
            "the rows of the store are no longer the rows that were enriched",
        )
        for row in rows:
            self.assertEqual(row.size, "1.00KB")
            self.assertEqual(row.permissions, "rw-r--r--")


class Resort_after_enrichment_tests(unittest.TestCase):
    """S28: an active sort is settled once, and only when it needs it."""

    def test_an_unsorted_view_is_never_re_sorted(self):
        size_column = _Fake_column("size_number")
        host = sort_host(_Fake_sorter(), [(size_column, "size_number")])

        host.on_enrichment_finished()

        self.assertEqual(host.reapplied, [])
        self.assertEqual(size_column.sorters, [])

    def test_a_name_sort_is_not_re_sorted(self):
        # A name never changes, so its sorted order is already right.
        name_column = _Fake_column("name")
        host = sort_host(
            _Fake_sorter(primary=name_column, count=1),
            [(name_column, "name")],
        )
        host.name_column = name_column

        host.on_enrichment_finished()

        self.assertEqual(host.reapplied, [])
        self.assertEqual(name_column.sorters, [])

    def test_a_value_sort_is_re_applied_with_a_fresh_sorter(self):
        size_column = _Fake_column("size_number")
        host = sort_host(
            _Fake_sorter(primary=size_column, count=1, order="ascending"),
            [(size_column, "size_number")],
        )

        host.on_enrichment_finished()

        self.assertEqual(
            host.reapplied,
            [(size_column, "ascending")],
            "the enriched sizes never reached the sort",
        )
        self.assertEqual(
            len(size_column.sorters),
            1,
            "the stale sort keys of the column were reused",
        )


class Column_sorter_tests(unittest.TestCase):
    """S27: the column sorters agree with the phase-one order."""

    def rows(self):
        entries = [
            FakeDirEntry("mpicc"),
            FakeDirEntry("Zulu.txt"),
            FakeDirEntry("delta", directory=True),
            FakeDirEntry("Alpha.txt"),
            FakeDirEntry("mpiCC"),
            FakeDirEntry("bravo", directory=True),
        ]
        listing = Progressive_listing(Path("/fake/listing"), lambda *a: None)
        with mock.patch.object(os, "scandir", FakeScandir(entries)):
            store = listing.build()
        return [store[index] for index in range(store.get_n_items())]

    def sorted_by(self, rows, attribute):
        return sorted(
            rows,
            key=functools.cmp_to_key(
                lambda a, b: compare_rows(a, b, attribute)
            ),
        )

    def test_sorting_by_name_is_the_documented_order(self):
        rows = self.rows()
        documented = [row.name for row in rows]

        self.assertEqual(
            [row.name for row in self.sorted_by(rows, "name")], documented
        )

        # Enriched values must not move a name sort away from that order.
        for row in rows:
            if row.type == "BACK":
                continue
            row.apply_metadata(enriched_metadata(row))
        self.assertEqual(
            [row.name for row in self.sorted_by(rows, "name")], documented
        )

    def test_every_sortable_column_keeps_directories_first(self):
        rows = self.rows()
        for row in rows:
            if row.type == "BACK":
                continue
            row.apply_metadata(
                enriched_metadata(row, size_number=len(row.name))
            )

        for attribute in ("size_number", "date_created_float", "permissions"):
            ordered = self.sorted_by(rows, attribute)
            self.assertEqual(ordered[0].name, "..")
            groups = [
                1 if row.type == "DIR" else 2
                for row in ordered[1:]
            ]
            self.assertEqual(
                groups,
                sorted(groups),
                f"{attribute} put a file before a directory",
            )

    def test_the_sorter_is_consistent_in_both_directions(self):
        rows = self.rows()
        for attribute in (
            "name",
            "size_number",
            "date_created_float",
            "permissions",
        ):
            for first in rows:
                for second in rows:
                    self.assertEqual(
                        compare_rows(first, second, attribute),
                        -compare_rows(second, first, attribute),
                        f"{attribute} is not antisymmetric for "
                        f"{first.name}/{second.name}",
                    )
            for row in rows:
                self.assertEqual(compare_rows(row, row, attribute), 0)


class _Fake_icon_manager:
    """Records the icon each cell asks for, without a window."""

    def __init__(self):
        self.calls = []

    def get_folder_icon(self, path):
        self.calls.append(("folder", str(path)))
        return None

    def get_icon_for_file(self, path):
        self.calls.append(("file", str(path)))
        return None

    def get_back_icon(self):
        self.calls.append(("back", ""))
        return None


def cell_host_class():
    """The explorer methods one cell needs, without the window around them."""
    explorer = explorer_module().Explorer

    class Cell_host:
        setup = explorer.setup
        bind = explorer.bind
        unbind = explorer.unbind
        release_cell = explorer.release_cell
        set_type_icon = explorer.set_type_icon
        on_row_type_changed = explorer.on_row_type_changed
        activate_gesture_click_label = explorer.activate_gesture_click_label
        activate_gesture_click_label_right_click = (
            explorer.activate_gesture_click_label_right_click
        )
        set_focus_pressed = explorer.set_focus_pressed
        select_gesture_right_click = explorer.select_gesture_right_click

        def __init__(self):
            self.label_gesture_list = {}
            self.row_gesture_right_list = {}
            self.icon_manager = _Fake_icon_manager()
            self.bound_cells = []

        def record_bind(self, factory, cell, property_name):
            self.bind(factory, cell, property_name)
            self.bound_cells.append((property_name, cell))

        def cells(self, property_name):
            return [
                cell
                for name, cell in self.bound_cells
                if name == property_name and cell.get_item() is not None
            ]

        def texts(self, property_name):
            return [
                cell.get_child().get_first_child().get_text()
                for cell in self.cells(property_name)
            ]

    return Cell_host


@unittest.skipUnless(DISPLAY_AVAILABLE, "needs a GDK display")
class Column_view_tests(unittest.TestCase):
    """S27/S28 through a real `Gtk.ColumnView` and its real cells."""

    def setUp(self):
        from gi.repository import Gtk

        try:
            Gtk.init()
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"no GDK display: {exc}")
        self.Gtk = Gtk
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window.destroy()
        self.windows = []
        pump_main_context(50)

    def build_view(self, store, attributes):
        """A column view with the explorer's cells and column sorters."""
        Gtk = self.Gtk
        host = cell_host_class()()
        view = Gtk.ColumnView()
        columns = {}
        for attribute in attributes:
            factory = Gtk.SignalListItemFactory()
            factory.connect("setup", host.setup, attribute)
            factory.connect("bind", host.record_bind, attribute)
            factory.connect("unbind", host.unbind, attribute)
            column = Gtk.ColumnViewColumn.new(attribute, factory)
            if attribute != "type_str":
                sorter = Gtk.CustomSorter.new(compare_rows, attribute)
                column.set_sorter(sorter)
            view.append_column(column)
            columns[attribute] = column

        sorter = Gtk.ColumnView.get_sorter(view)
        model = Gtk.SortListModel.new(store, sorter)
        view.set_model(Gtk.MultiSelection.new(model))

        window = Gtk.Window()
        window.set_child(view)
        self.windows.append(window)
        pump_main_context(150)
        return view, model, host, columns

    def names(self, model):
        return [
            model.get_item(index).name
            for index in range(model.get_n_items())
        ]

    def test_an_enriched_value_reaches_a_bound_cell(self):
        row = File_or_directory_info(
            path="/fake/listing/t19.txt", names_only=True
        )
        row.type = "FILE"
        store = Gio.ListStore.new(File_or_directory_info)
        store.append(row)

        _view, _model, host, _columns = self.build_view(
            store, ["size", "date_created_str"]
        )
        self.assertTrue(
            pump_until(lambda: host.texts("size") != []),
            "the cell was never bound",
        )
        self.assertEqual(host.texts("size"), [""])
        self.assertEqual(host.texts("date_created_str"), [""])

        row.apply_metadata(enriched_metadata(row, size="42 bytes"))

        self.assertTrue(
            pump_until(lambda: host.texts("size") == ["42 bytes"]),
            f"the cell still shows {host.texts('size')} without a scroll",
        )
        self.assertEqual(
            host.texts("date_created_str"),
            ["01/01/2024 00:00"],
            "the date cell did not follow the enriched value",
        )

    def test_the_type_icon_follows_the_enriched_type(self):
        row = File_or_directory_info(
            path="/fake/listing/t19-link", names_only=True
        )
        row.type = "FILE"
        store = Gio.ListStore.new(File_or_directory_info)
        store.append(row)

        _view, _model, host, _columns = self.build_view(store, ["type_str"])
        self.assertTrue(
            pump_until(lambda: host.icon_manager.calls != []),
            "the icon cell was never bound",
        )
        self.assertEqual(
            [kind for kind, _path in host.icon_manager.calls], ["file"]
        )

        # Phase one paints a symlink to a directory as a file; the
        # enrichment is what turns it into a directory.
        row.apply_metadata(
            enriched_metadata(row, type="DIR", is_directory=True)
        )

        self.assertTrue(
            pump_until(
                lambda: host.icon_manager.calls[-1][0] == "folder"
            ),
            f"the icon is still {host.icon_manager.calls[-1]}",
        )

    def test_the_view_shows_the_documented_order_and_keeps_it(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "delta").mkdir()
            (root / "bravo").mkdir()
            for name in ("Alpha.txt", "alpha.txt", "Zulu.txt", "mpicc"):
                (root / name).write_text("x")

            listing = Progressive_listing(root, lambda *args: None)
            store = listing.build()
            documented = [
                store[index].name for index in range(store.get_n_items())
            ]
            self.assertEqual(
                documented,
                [
                    "..",
                    "bravo",
                    "delta",
                    "Alpha.txt",
                    "alpha.txt",
                    "mpicc",
                    "Zulu.txt",
                ],
            )

            view, model, _host, columns = self.build_view(
                store,
                ["type_str", "name", "size", "date_created_str"],
            )
            self.assertEqual(
                self.names(model),
                documented,
                "the view re-sorted the phase-one rows",
            )

            for index in range(1, store.get_n_items()):
                row = store[index]
                row.apply_metadata(read_entry_metadata(row.path_file))
            pump_main_context(150)
            self.assertEqual(self.names(model), documented)

            view.sort_by_column(
                columns["name"], self.Gtk.SortType.ASCENDING
            )
            pump_main_context(150)
            self.assertEqual(
                self.names(model),
                documented,
                "a name sort disagreed with the documented order",
            )

    def test_an_enriched_column_re_sorts_when_it_is_asked_to(self):
        Gtk = self.Gtk
        rows = []
        store = Gio.ListStore.new(File_or_directory_info)
        back = File_or_directory_info(path="..", names_only=True)
        back.type = "BACK"
        store.append(back)
        for name, is_directory in (
            ("adir", True),
            ("afile", False),
            ("zfile", False),
        ):
            row = File_or_directory_info(
                path=f"/fake/listing/{name}", names_only=True
            )
            row.type = "DIR" if is_directory else "FILE"
            row.is_directory = is_directory
            store.append(row)
            rows.append(row)

        view, model, _host, columns = self.build_view(
            store, ["type_str", "name", "size"]
        )
        view.sort_by_column(columns["size"], Gtk.SortType.ASCENDING)
        pump_main_context(150)

        # Both placeholders are equal, so the view keeps the documented order.
        self.assertEqual(
            self.names(model), ["..", "adir", "afile", "zfile"]
        )

        adir, afile, zfile = rows
        adir.apply_metadata(enriched_metadata(adir, size_number=0))
        afile.apply_metadata(enriched_metadata(afile, size_number=99))
        zfile.apply_metadata(enriched_metadata(zfile, size_number=10))
        pump_main_context(100)
        self.assertEqual(
            self.names(model),
            ["..", "adir", "afile", "zfile"],
            "a size sort re-ordered itself without being asked",
        )

        explorer = explorer_module().Explorer

        class View_host:
            resort_after_enrichment = explorer.resort_after_enrichment
            sort_attribute = explorer.sort_attribute

            def __init__(self):
                self.sort_model = model
                self.sort_columns = [
                    (columns["name"], "name"),
                    (columns["size"], "size_number"),
                ]

            def sort_by_column(self, column, order):
                view.sort_by_column(column, order)

        View_host().resort_after_enrichment()
        pump_main_context(300)

        self.assertEqual(
            self.names(model),
            ["..", "adir", "zfile", "afile"],
            "the enriched sizes never reached the sort",
        )


class Mount_table_cache_tests(unittest.TestCase):
    """The icon of a folder no longer re-reads the mount tables per cell."""

    def test_the_mount_tables_are_read_once_per_lookup_batch(self):
        # The icon of a folder walks up its parents, and every visible folder
        # asks for one; each ancestor used to read /proc/mounts and /etc/fstab
        # again (S28: cell setup cost).
        import utilities.file_manager as file_manager

        with (
            mock.patch.dict(file_manager._TABLE_CACHE, {}, clear=True),
            mock.patch.object(
                file_manager, "read_table", wraps=file_manager.read_table
            ) as reads,
        ):
            manager = File_manager()
            for path in (Path("/"), Path("/usr"), Path("/usr/bin")):
                manager.get_type_folder(path)

            mount_reads = [
                call
                for call in reads.call_args_list
                if call.args[0] == "/proc/mounts"
            ]
            self.assertEqual(
                len(mount_reads),
                1,
                "every folder cell read the mount table again",
            )
            self.assertEqual(
                manager.get_type_folder(Path("/")),
                {"status": "mount", "msg": "local"},
            )


if __name__ == "__main__":
    unittest.main()
