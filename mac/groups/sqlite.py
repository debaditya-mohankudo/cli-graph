"""`mac sqlite` — read-only look inside any SQLite file, encrypted or not (task:8f5a28cf).

A database is named by a path, or by its file name without the suffix (`memory`,
`watch_next`) searched in ROOTS. A name that matches two files is refused: neither
copy is picked silently.

Read-only is enforced by the engine, not by reading the SQL text: the file is opened
with the read-only flag, and an authorizer allows only reads, so ATTACH, PRAGMA and
every write are refused before they run. One statement per call. Rows are printed,
never written to the call log (only the arguments are).
"""
import argparse
import time
from datetime import datetime
from pathlib import Path

from mac import encdb
from mac.contract import DEFAULT_LIMIT, Failure

HOME = Path.home()
ROOTS = (
    HOME / ".claude",
    HOME / ".taskfw",
    HOME / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "Databases",
    HOME / "project-companion" / "data",
)
SUFFIXES = (".sqlite", ".db")
CELL_CHARS = 500
TIMEOUT_SECONDS = 30
BUSY_TIMEOUT_MS = 5000


def _discover() -> list[Path]:
    return [p for root in ROOTS if root.is_dir()
            for p in sorted(root.iterdir()) if p.suffix in SUFFIXES and p.is_file()]


def _resolve(target: str) -> Path:
    path = Path(target).expanduser()
    if path.is_file():
        return path.resolve()
    if "/" not in target:
        wanted = target.lower()
        found = [p for p in _discover() if wanted in (p.stem.lower(), p.name.lower())]
        if len(found) == 1:
            return found[0]
        if found:
            raise Failure("usage", f"{target!r} matches several files; pass a path: "
                                   + ", ".join(str(p) for p in found))
    raise Failure("not_found", f"no database {target!r}; run `mac sqlite list`")


def _connect(path: Path):
    """An apsw connection on a read-only open, for plain and encrypted files alike."""
    try:
        apsw = encdb._binding()
        if encdb.is_plain(path):
            con = apsw.Connection(str(path), flags=apsw.SQLITE_OPEN_READONLY)
        else:
            # apsw itself, not encdb's sqlite3-shaped adapter: authorizer and tracer live here.
            con = encdb.open_db(path, readonly=True)._raw
        con.set_busy_timeout(BUSY_TIMEOUT_MS)
        con.execute("SELECT count(*) FROM sqlite_master").fetchall()
    except encdb.EncDBError as e:
        raise Failure("tool_error", str(e)) from e
    except Exception as e:
        raise Failure("tool_error", f"{path.name}: {e}") from e
    return con


def _authorizer(apsw):
    reads = {apsw.SQLITE_SELECT, apsw.SQLITE_READ, apsw.SQLITE_RECURSIVE}

    def allow(action, arg1, arg2, dbname, trigger):
        if action in reads:
            return apsw.SQLITE_OK
        if action == apsw.SQLITE_FUNCTION and not str(arg2).lower().startswith(("sqlite3mc", "load_extension")):
            return apsw.SQLITE_OK
        # FTS5 runs this itself while answering a MATCH query; with no value it only reads.
        if action == apsw.SQLITE_PRAGMA and arg1 == "data_version" and arg2 is None:
            return apsw.SQLITE_OK
        return apsw.SQLITE_DENY

    return allow


def _cell(value, full: bool):
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes>"
    if not full and isinstance(value, str) and len(value) > CELL_CHARS:
        return f"{value[:CELL_CHARS]}... [{len(value)} chars]"
    return value


def query(path: Path, sql: str, limit: int, full: bool = False) -> dict:
    apsw = encdb._binding()
    con = _connect(path)
    statements = []

    def one_statement(cursor, statement, bindings):
        statements.append(statement)
        return len(statements) == 1

    deadline = time.monotonic() + TIMEOUT_SECONDS
    try:
        con.authorizer = _authorizer(apsw)
        con.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
        cursor = con.cursor()
        cursor.exec_trace = one_statement
        cursor.execute(sql)
        rows, columns, truncated = [], [], False
        for row in cursor:
            if not columns:
                columns = [d[0] for d in cursor.get_description()]
            if len(rows) == limit:
                truncated = True
                break
            rows.append([_cell(v, full) for v in row])
    except apsw.ExecTraceAbort as e:
        raise Failure("usage", "one statement per call") from e
    except apsw.AuthError as e:
        raise Failure("blocked", f"read-only: only SELECT is allowed ({e})") from e
    except apsw.InterruptError as e:
        raise Failure("tool_error", f"query ran longer than {TIMEOUT_SECONDS}s") from e
    except apsw.Error as e:
        raise Failure("tool_error", str(e)) from e
    finally:
        con.close(True)
    return {"db": str(path), "columns": columns, "rows": rows, "truncated": truncated}


def schema(path: Path, table: str | None = None) -> dict:
    con = _connect(path)
    try:
        found = con.execute(
            "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        if table is not None:
            found = [f for f in found if f[0] == table]
            if not found:
                raise Failure("not_found", f"no table {table!r} in {path.name}")
        out = []
        for name, kind, sql in found:
            quoted = '"' + name.replace('"', '""') + '"'
            entry = {"name": name, "type": kind}
            try:
                entry["columns"] = [f"{c[1]} {c[2]}".strip() for c in
                                    con.execute(f"PRAGMA table_info({quoted})").fetchall()]
                if kind == "table":
                    entry["rows"] = con.execute(f"SELECT count(*) FROM {quoted}").fetchall()[0][0]
            except Exception as e:  # a virtual table whose module is not loaded
                entry["error"] = str(e)
            if table is not None:
                entry["sql"] = sql
            out.append(entry)
    finally:
        con.close(True)
    return {"db": str(path), "tables": out}


def listing() -> list[dict]:
    out = []
    for p in _discover():
        stat = p.stat()
        state = "empty" if not stat.st_size else "plain" if encdb.is_plain(p) else "encrypted"
        out.append({"name": p.stem.lower(), "path": str(p), "bytes": stat.st_size,
                    "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                    "state": state})
    return out


def register(registry):
    @registry.verb("sqlite", "list", mode="read",
                   desc="every SQLite database in the known folders, with size, last write and encrypted or plain")
    def list_verb(ns):
        return listing()

    def db_arg(p):
        p.add_argument("db", help="a name from `mac sqlite list`, or a file path")

    def schema_args(p):
        db_arg(p)
        p.add_argument("table", nargs="?", help="only this table, with its CREATE statement")

    @registry.verb("sqlite", "schema", mode="read",
                   desc="tables, columns and row counts of a SQLite database, encrypted or plain",
                   args=schema_args)
    def schema_verb(ns):
        return schema(_resolve(ns.db), ns.table)

    def query_args(p):
        db_arg(p)
        p.add_argument("sql", help="one SELECT statement")
        p.add_argument("--full", action="store_true", default=argparse.SUPPRESS,
                       help=f"do not cut text values at {CELL_CHARS} characters")

    @registry.verb("sqlite", "query", mode="read",
                   desc="run one read-only SELECT on a SQLite database, encrypted or plain, and return the rows",
                   args=query_args)
    def query_verb(ns):
        return query(_resolve(ns.db), ns.sql, ns.limit or DEFAULT_LIMIT, getattr(ns, "full", False))
