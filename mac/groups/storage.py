"""`mac storage` — where the disk space went. Nothing here deletes a user file.

`status` reads the volume that holds user data (on macOS `/` is the sealed system
volume, so its used figure says nothing about the user's files) and the local Time
Machine snapshots. `top` sizes each entry directly under a folder with `du`.

A scan can take a minute, so `top` keeps the latest one per folder in SQLite
(`MAC_STORAGE_CACHE_DB`) and answers from it for CACHE_TTL seconds. A cache that
cannot be read or written only costs a rescan.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from mac.contract import Failure

DATA_VOLUME = "/System/Volumes/Data"
GB = 1024 ** 3
DEFAULT_TOP = 15
CACHE_TTL = 24 * 3600


def _volume():
    return DATA_VOLUME if os.path.isdir(DATA_VOLUME) else "/"


def _snapshots(volume):
    """Local Time Machine snapshot names, or None when tmutil can't say."""
    try:
        out = subprocess.run(["tmutil", "listlocalsnapshots", volume],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return [line.strip() for line in out.stdout.splitlines() if line.startswith("com.apple.")]


def _du_kib(paths):
    """({path: KiB}, error line count). du exits non-zero on any unreadable file
    but still prints the totals it could read, so the exit code is not checked."""
    if not paths:
        return {}, 0
    out = subprocess.run(["du", "-x", "-s", "-k", "--", *paths],
                         capture_output=True, text=True, errors="replace")
    sizes = {}
    for line in out.stdout.splitlines():
        kib, sep, path = line.partition("\t")
        if sep:
            sizes[path] = int(kib)
    return sizes, len(out.stderr.splitlines())


def _cache_db():
    return Path(os.environ.get("MAC_STORAGE_CACHE_DB", Path.home() / ".claude" / "mac_storage_cache.sqlite"))


def _connect():
    db = _cache_db()
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db, timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS scans (path TEXT PRIMARY KEY, scanned_at REAL, result TEXT)")
    return con


def _cached(root):
    """(scanned_at, scan) for a fresh row, else None."""
    try:
        with closing(_connect()) as con:
            row = con.execute("SELECT scanned_at, result FROM scans WHERE path = ?", (root,)).fetchone()
        if row and 0 <= time.time() - row[0] < CACHE_TTL:
            return row[0], json.loads(row[1])
    except (OSError, sqlite3.Error, ValueError):
        pass
    return None


def _store(root, scanned_at, scan):
    try:
        with closing(_connect()) as con, con:
            con.execute("INSERT OR REPLACE INTO scans VALUES (?, ?, ?)", (root, scanned_at, json.dumps(scan)))
    except (OSError, sqlite3.Error):
        pass


def _scan(root):
    """Every entry directly under root, largest first."""
    try:
        # Symlinks are skipped: their target's size belongs where the target lives.
        entries = [e.path for e in os.scandir(root) if not e.is_symlink()]
    except OSError as exc:
        raise Failure("tool_error", f"cannot list {root}: {exc.strerror}")
    sizes, errors = _du_kib(entries)
    ranked = sorted(sizes.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "path": root,
        "total_gb": round(sum(sizes.values()) * 1024 / GB, 3),
        "items": [{"name": os.path.basename(p), "gb": round(kib * 1024 / GB, 3),
                   "dir": os.path.isdir(p)} for p, kib in ranked],
        "entries": len(entries),
        # Unreadable files are left out of the sizes, so the totals are a floor.
        "unreadable": errors,
    }


def largest(path, count, refresh=False):
    root = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(root):
        raise Failure("usage", f"not a folder: {path}", 2)
    hit = None if refresh else _cached(root)
    if hit:
        scanned_at, scan = hit
    else:
        scanned_at, scan = time.time(), _scan(root)
        _store(root, scanned_at, scan)
    return {**scan, "items": scan["items"][:count], "cached": bool(hit),
            "scanned_at": datetime.fromtimestamp(scanned_at).isoformat(timespec="seconds"),
            "age_minutes": int((time.time() - scanned_at) // 60)}


def register(registry):
    @registry.verb("storage", "status", mode="read",
                   desc="check Mac disk storage: total, used and free space on the data volume, percent used, and local Time Machine snapshots")
    def status(ns):
        volume = _volume()
        usage = shutil.disk_usage(volume)
        return {
            "volume": volume,
            "total_gb": round(usage.total / GB, 1),
            "used_gb": round((usage.total - usage.free) / GB, 1),
            "free_gb": round(usage.free / GB, 1),
            "used_percent": round(100 * (usage.total - usage.free) / usage.total, 1),
            "local_snapshots": _snapshots(volume),
        }

    def top_args(p):
        p.add_argument("--path", default="~", help="folder to size (default: home)")
        p.add_argument("--count", type=int, default=DEFAULT_TOP,
                       help=f"entries to return (default {DEFAULT_TOP})")
        p.add_argument("--refresh", action="store_true", help="rescan instead of using a cached scan (kept 24h)")

    @registry.verb("storage", "top", mode="write",
                   desc="largest folders and files directly under a path, to find what is taking up disk space (a whole home folder takes about a minute; a scan is cached for 24h)",
                   args=top_args)
    def top(ns):
        if ns.count < 1:
            raise Failure("usage", "--count must be at least 1", 2)
        return largest(ns.path, ns.count, ns.refresh)
