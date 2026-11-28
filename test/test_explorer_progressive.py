# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Checks for the progressive listing of the explorer (S24-S26).

Entering a directory with thousands of entries must paint its rows from a
names-only pass that never stats an entry, and the metadata must arrive in
bounded batches published from a worker thread. Nothing here needs a display:
the listing is plain filesystem and GObject code, and the tests hand the
worker a recorder instead of the GTK dispatcher.
"""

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

from gi.repository import Gio  # noqa: E402

from entity.file_or_directory_info import File_or_directory_info  # noqa: E402
from utilities.file_manager import File_manager, Progressive_listing  # noqa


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


if __name__ == "__main__":
    unittest.main()
