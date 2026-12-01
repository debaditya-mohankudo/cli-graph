"""`mac storage`: sizes a scratch folder; never the real disk's contents."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from mac.contract import Failure
from mac.groups import storage


class LargestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "scanned"
        self.root.mkdir()
        self.db = Path(tmp.name) / "cache.sqlite"
        env = mock.patch.dict(os.environ, {"MAC_STORAGE_CACHE_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "big dir").mkdir()
        (self.root / "big dir" / "blob").write_bytes(os.urandom(3 * 1024 * 1024))
        (self.root / ".hidden").write_bytes(os.urandom(1024 * 1024))
        (self.root / "link").symlink_to(self.root / "big dir")

    def test_ranks_hidden_files_and_folders_and_skips_symlinks(self):
        got = storage.largest(str(self.root), 10)
        self.assertEqual([(i["name"], i["dir"]) for i in got["items"]],
                         [("big dir", True), (".hidden", False)])
        self.assertEqual(got["entries"], 2)
        self.assertEqual(got["unreadable"], 0)

    def test_count_cuts_the_list_but_not_the_total(self):
        got = storage.largest(str(self.root), 1)
        self.assertEqual(len(got["items"]), 1)
        self.assertGreater(got["total_gb"], got["items"][0]["gb"])

    def test_a_missing_folder_is_a_usage_error(self):
        with self.assertRaises(Failure) as ctx:
            storage.largest(str(self.root / "nope"), 5)
        self.assertEqual(ctx.exception.code, "usage")

    def test_a_repeat_is_served_from_the_cache_until_refresh(self):
        first = storage.largest(str(self.root), 1)
        (self.root / "new").write_bytes(b"x")
        again = storage.largest(str(self.root), 10)
        self.assertEqual((first["cached"], again["cached"], again["entries"]), (False, True, 2))
        self.assertEqual(len(again["items"]), 2)  # the whole scan is stored, not the first --count
        fresh = storage.largest(str(self.root), 10, refresh=True)
        self.assertEqual((fresh["cached"], fresh["entries"]), (False, 3))

    def test_an_expired_scan_is_redone(self):
        storage.largest(str(self.root), 1)
        with mock.patch.object(storage, "CACHE_TTL", 0):
            self.assertFalse(storage.largest(str(self.root), 1)["cached"])

    def test_a_broken_cache_never_fails_the_scan(self):
        self.db.write_bytes(b"not a database" * 100)
        got = storage.largest(str(self.root), 10)
        self.assertEqual((got["cached"], got["entries"]), (False, 2))

    def test_an_empty_folder(self):
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(storage.largest(str(empty), 5)["items"], [])


if __name__ == "__main__":
    unittest.main()
