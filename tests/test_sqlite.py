"""`mac sqlite` reads plain and encrypted files and refuses everything else (task:8f5a28cf)."""
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from mac import cli, encdb
from mac.contract import Failure
from mac.groups import sqlite as mod

KEY = "ab" * 32


def _make(path: Path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, body TEXT, data BLOB)")
    con.execute("INSERT INTO t (body, data) VALUES (?, ?)", ("x" * 600, b"abc"))
    con.execute("INSERT INTO t (body) VALUES ('hello')")
    con.execute("CREATE VIRTUAL TABLE f USING fts5(body)")
    con.execute("INSERT INTO f VALUES ('hello world')")
    con.commit()
    con.close()


class SqliteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.db = self.dir / "plain.db"
        _make(self.db)

    def digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def refused(self, sql, code):
        before = self.digest()
        with self.assertRaises(Failure) as ctx:
            mod.query(self.db, sql, 10)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)
        self.assertEqual(self.digest(), before)

    def test_query_returns_rows_and_cuts_long_cells_and_blobs(self):
        out = mod.query(self.db, "SELECT body, data FROM t ORDER BY id", 10)
        self.assertEqual(out["columns"], ["body", "data"])
        self.assertTrue(out["rows"][0][0].endswith("[600 chars]"))
        self.assertEqual(out["rows"][0][1], "<blob 3 bytes>")
        self.assertFalse(out["truncated"])
        self.assertEqual(len(mod.query(self.db, "SELECT body FROM t ORDER BY id", 10, full=True)["rows"][0][0]), 600)

    def test_limit_marks_truncation(self):
        out = mod.query(self.db, "SELECT id FROM t ORDER BY id", 1)
        self.assertEqual((out["rows"], out["truncated"]), ([[1]], True))

    def test_fts5_cte_and_functions_work(self):
        self.assertEqual(mod.query(self.db, "SELECT body FROM f WHERE f MATCH 'world'", 10)["rows"], [["hello world"]])
        sql = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<3) SELECT sum(i) FROM n"
        self.assertEqual(mod.query(self.db, sql, 10)["rows"], [[6]])

    def test_writes_attach_and_pragma_are_refused(self):
        other = self.dir / "other.db"
        for sql in ("DELETE FROM t", "UPDATE t SET body='y'", "INSERT INTO t (body) VALUES ('y')",
                    "DROP TABLE t", "CREATE TABLE u (a)", "CREATE TEMP TABLE u (a)",
                    f"ATTACH DATABASE '{other}' AS o", f"VACUUM INTO '{other}'",
                    "PRAGMA journal_mode=WAL", "PRAGMA data_version=1", "BEGIN"):
            with self.subTest(sql=sql):
                self.refused(sql, "blocked")
        self.assertFalse(other.exists())
        # SQLite reports a denied function as an SQL error, not an authorization error.
        self.refused("SELECT load_extension('x')", "tool_error")
        self.refused("SELECT sqlite3mc_config('cipher')", "tool_error")

    def test_a_second_statement_is_refused(self):
        self.refused("SELECT 1; SELECT 2", "usage")

    def test_a_runaway_query_is_stopped(self):
        with mock.patch.object(mod, "TIMEOUT_SECONDS", 0):
            self.refused("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT count(*) FROM n",
                         "tool_error")

    def test_schema(self):
        tables = {t["name"]: t for t in mod.schema(self.db)["tables"]}
        self.assertEqual(tables["t"]["rows"], 2)
        self.assertEqual(tables["t"]["columns"], ["id INTEGER", "body TEXT", "data BLOB"])
        self.assertIn("CREATE TABLE t", mod.schema(self.db, "t")["tables"][0]["sql"])
        with self.assertRaises(Failure):
            mod.schema(self.db, "nope")

    def test_encrypted_file_is_read_with_the_key_and_stays_read_only(self):
        apsw = encdb._binding()
        enc = self.dir / "secret.sqlite"
        src = apsw.Connection(str(self.db), flags=apsw.SQLITE_OPEN_READWRITE | apsw.SQLITE_OPEN_URI)
        src.execute("VACUUM INTO ?", (f"{enc.as_uri()}?cipher=sqlcipher&hexkey={KEY}",))
        src.close()
        keyfile = self.dir / "k"
        keyfile.write_text(KEY)
        with mock.patch.object(encdb, "KEY_FILE", keyfile), \
                mock.patch.object(encdb, "DERIVED_CACHE_DIR", self.dir / "cache"):
            self.assertFalse(encdb.is_plain(enc))
            self.assertEqual(mod.query(enc, "SELECT count(*) FROM t", 10)["rows"], [[2]])
            with self.assertRaises(Failure) as ctx:
                mod.query(enc, "DELETE FROM t", 10)
            self.assertEqual(ctx.exception.code, "blocked")

    def test_a_file_that_is_not_a_database_fails_cleanly(self):
        junk = self.dir / "junk.db"
        junk.write_bytes(os.urandom(4096))
        with self.assertRaises(Failure):
            mod.query(junk, "SELECT 1", 10)

    def test_names_resolve_in_the_roots_and_collisions_are_refused(self):
        a, b = self.dir / "a", self.dir / "b"
        for d in (a, b):
            d.mkdir()
            _make(d / "twice.db")
        _make(a / "MEMORY.sqlite")
        with mock.patch.object(mod, "ROOTS", (a, b)):
            self.assertEqual(mod._resolve("memory"), a / "MEMORY.sqlite")
            with self.assertRaises(Failure) as ctx:
                mod._resolve("twice")
            self.assertEqual(ctx.exception.code, "usage")
            with self.assertRaises(Failure):
                mod._resolve("absent")
            self.assertEqual({r["name"] for r in mod.listing()}, {"memory", "twice"})

    def test_through_the_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"MAC_NO_CALL_LOG": "1"}):
            status = cli.main(["sqlite", "query", str(self.db), "SELECT id FROM t ORDER BY id", "--limit", "1"],
                              out=out, err=err)
        self.assertEqual(status, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())["rows"], [[1]])


if __name__ == "__main__":
    unittest.main()
