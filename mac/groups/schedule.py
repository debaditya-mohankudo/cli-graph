"""`mac schedule` — a run schedule for release-driven graph skills (task:96b3458e).

One jobs table in its own SQLite file (MAC_SCHEDULE_DB, default
~/.claude/schedule.sqlite; it holds job rows, so it stays out of this public
repo). A job names a skill, its args, a cadence, the date it is next due and a
gate. Calendar and Reminders stay the alert surface; this only answers "what is
due, and is its input out?".

* A gate is a name from GATES, never a command: a row cannot make `mac schedule`
  run anything. Nothing here starts a skill; `due` only reports.
* A job whose date has arrived is `runnable` when its gate passes, else `waiting`
  with the gate's reason. A `browser` job is flagged attended-only.
* `done` records the result and moves next_due to the cadence's next date. It is
  idempotent per (key, run date), so a re-run the same day does not advance twice.
* Weekends roll forward to Monday; exchange holidays are not modelled, so a date
  is an estimate and `confirm`/the probe, not the date, says the input is out.

Cadences: `monthly:10`, `semimonthly:5,20`, `daily_nse` (next weekday), `once`.
"""
import argparse
import calendar
import contextlib
import os
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from mac.cli import iso_date
from mac.contract import Failure

UNSET = argparse.SUPPRESS
GATES = ("date", "confirm", "amfi_file")

_SCHEMA = """CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY, skill TEXT NOT NULL, args TEXT NOT NULL DEFAULT '',
    cadence TEXT NOT NULL, next_due TEXT NOT NULL, gate TEXT NOT NULL DEFAULT 'date',
    browser INTEGER NOT NULL DEFAULT 0, last_run TEXT, last_result TEXT,
    status TEXT NOT NULL DEFAULT 'active', confirmed_for TEXT)"""

# The first live jobs (task:96b3458e); other skills migrate once the model is proven.
SEED = (
    ("index-inflows-amfi", "index-inflows", "", "monthly:10", "2027-01-11", "amfi_file", 0),
    ("index-inflows-nsdl", "index-inflows", "", "semimonthly:5,20", "2026-12-19", "confirm", 1),
    ("fii-dii-daily", "fii-dii-flow-outlook", "", "daily_nse", "2026-12-16", "date", 0),
)


def _db_path():
    return Path(os.environ.get("MAC_SCHEDULE_DB", Path.home() / ".claude" / "schedule.sqlite"))


@contextlib.contextmanager
def _conn():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute(_SCHEMA)
            yield conn
    finally:
        conn.close()


def _today():
    return date.today()


# ---- cadence ---------------------------------------------------------------

def _parse(cadence):
    """(kind, days) for a valid cadence, else Failure('usage')."""
    kind, _, rest = cadence.partition(":")
    try:
        days = tuple(int(d) for d in rest.split(",")) if rest else ()
    except ValueError:
        days = ()
    ok = ((kind in ("daily_nse", "once") and not rest)
          or (kind == "monthly" and len(days) == 1)
          or (kind == "semimonthly" and len(days) == 2 and days[0] < days[1])) and all(1 <= d <= 31 for d in days)
    if not ok:
        raise Failure("usage", f"bad cadence {cadence!r}: use monthly:D, semimonthly:D1,D2, daily_nse or once", 2)
    return kind, days


def _roll(d):
    """A weekend date rolls forward to Monday."""
    return d + timedelta(days=(7 - d.weekday()) % 7) if d.weekday() >= 5 else d


def _slots(kind, days, center):
    """Every scheduled date (weekend-rolled) in the months around `center`, sorted."""
    out = set()
    for back in range(-2, 4):
        year, month0 = divmod(center.year * 12 + center.month - 1 - 1 + back, 12)
        month = month0 + 1
        for day in days:
            out.add(_roll(date(year, month, min(day, calendar.monthrange(year, month)[1]))))
    return sorted(out)


def next_after(cadence, ref, current=None):
    """The first scheduled date strictly after `ref`, or None for a one-off.

    `current` is the job's own next_due. A run can land a day or two early or
    late (NSDL's ~20th file came out on the 19th), so the slot nearest `current`
    counts as the one just run, and the answer is a later slot than it.
    """
    kind, days = _parse(cadence)
    if kind == "once":
        return None
    if kind == "daily_nse":
        return _roll(ref + timedelta(days=1))
    slots = _slots(kind, days, ref)
    start = 0
    if current is not None:
        start = min(range(len(slots)), key=lambda i: abs((slots[i] - current).days)) + 1
    return next(s for s in slots[start:] if s > ref)


# ---- gates -----------------------------------------------------------------

def _amfi_url(next_due):
    """The month's report is out ~10th of the next month: the file is for the month before next_due."""
    year, month = (next_due.year, next_due.month - 1) if next_due.month > 1 else (next_due.year - 1, 12)
    return f"https://portal.amfiindia.com/spages/am{calendar.month_abbr[month].lower()}{year}repo.xls"


def _probe_amfi(url):
    from mac.groups import curl
    try:
        out = curl._run("GET", url, None, "schedule due")
    except Failure as failure:
        return False, f"AMFI probe failed: {failure.message}"
    if out["status"] == 200 and out["bytes"] and "html" not in (out["content_type"] or "").lower():
        return True, "AMFI file is out"
    return False, f"AMFI file not out yet (HTTP {out['status']}, {out['content_type']})"


def _gate(job, probe):
    """(passes, reason) for a job whose date has been reached."""
    gate, due = job["gate"], date.fromisoformat(job["next_due"])
    if gate == "date":
        return True, "date reached"
    if gate == "confirm":
        if job["confirmed_for"] == job["next_due"]:
            return True, "confirmed out"
        return False, f"date reached; input not confirmed out (`mac schedule confirm {job['key']}` once it is)"
    if gate == "amfi_file":
        if job["confirmed_for"] == job["next_due"]:
            return True, "confirmed out"
        if not probe:
            return False, "AMFI probe skipped (--no-probe)"
        return _probe_amfi(_amfi_url(due))
    raise Failure("tool_error", f"job {job['key']} has unknown gate {gate!r}")


def _view(job):
    row = {k: job[k] for k in ("key", "skill", "args", "cadence", "next_due", "gate", "last_run", "last_result", "status")}
    row["browser"] = bool(job["browser"])
    return row


def _get(conn, key):
    row = conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise Failure("not_found", f"no job {key!r}")
    return row


# ---- verbs -----------------------------------------------------------------

def register(registry):
    def add_args(p):
        p.add_argument("key")
        p.add_argument("skill")
        p.add_argument("--args", default="")
        p.add_argument("--cadence", required=True)
        p.add_argument("--next-due", required=True, type=iso_date)
        p.add_argument("--gate", default="date", choices=GATES)
        p.add_argument("--browser", action="store_true", help="needs Safari: never started unattended")

    @registry.verb("schedule", "add", mode="write", desc="add a scheduled job (skill, cadence, next due date, gate)",
                   args=add_args)
    def add(ns):
        _parse(ns.cadence)
        with _conn() as conn:
            try:
                conn.execute("INSERT INTO jobs (key, skill, args, cadence, next_due, gate, browser) VALUES (?,?,?,?,?,?,?)",
                             (ns.key, ns.skill, ns.args, ns.cadence, ns.next_due, ns.gate, int(ns.browser)))
            except sqlite3.IntegrityError:
                raise Failure("exists", f"job {ns.key!r} already exists")
            return _view(_get(conn, ns.key))

    @registry.verb("schedule", "seed", mode="write",
                   desc="insert the first jobs (index-inflows AMFI and NSDL, fii-dii daily) if absent")
    def seed(ns):
        with _conn() as conn:
            added = []
            for key, skill, args, cadence, due, gate, browser in SEED:
                cur = conn.execute("INSERT OR IGNORE INTO jobs (key, skill, args, cadence, next_due, gate, browser) "
                                   "VALUES (?,?,?,?,?,?,?)", (key, skill, args, cadence, due, gate, browser))
                if cur.rowcount:
                    added.append(key)
            return {"added": added, "total": conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]}

    @registry.verb("schedule", "list", mode="read", desc="every scheduled job with its next due date and last result")
    def list_jobs(ns):
        with _conn() as conn:
            return [_view(r) for r in conn.execute("SELECT * FROM jobs ORDER BY next_due, key")]

    def due_args(p):
        p.add_argument("--as-of", default=UNSET, type=iso_date, help="treat this date as today")
        p.add_argument("--no-probe", action="store_true", help="skip network gate probes")

    @registry.verb("schedule", "due", mode="read",
                   desc="jobs whose date has been reached: runnable (gate passes) or waiting (with the reason); never runs one",
                   args=due_args)
    def due(ns):
        today = date.fromisoformat(getattr(ns, "as_of", None) or _today().isoformat())
        out = []
        with _conn() as conn:
            for job in conn.execute("SELECT * FROM jobs WHERE status = 'active' ORDER BY next_due, key"):
                if date.fromisoformat(job["next_due"]) > today:
                    continue
                passes, reason = _gate(job, not ns.no_probe)
                row = _view(job)
                row.update(state="runnable" if passes else "waiting", reason=reason,
                           note="ask the user before running" + ("; browser job, attended only" if job["browser"] else ""))
                out.append(row)
        return out

    @registry.verb("schedule", "confirm", mode="write",
                   desc="record that a job's input is out for its current due date (passes a confirm gate)",
                   args=lambda p: p.add_argument("key"))
    def confirm(ns):
        with _conn() as conn:
            job = _get(conn, ns.key)
            conn.execute("UPDATE jobs SET confirmed_for = ? WHERE key = ?", (job["next_due"], ns.key))
            return _view(_get(conn, ns.key))

    def done_args(p):
        p.add_argument("key")
        p.add_argument("--result", required=True, help="one line: what the run refreshed or found")
        p.add_argument("--run-date", default=UNSET, type=iso_date, help="default today")

    @registry.verb("schedule", "done", mode="write",
                   desc="record a finished run and move next_due to the cadence's next date; idempotent per run date",
                   args=done_args)
    def done(ns):
        run = getattr(ns, "run_date", None) or _today().isoformat()
        with _conn() as conn:
            job = _get(conn, ns.key)
            if job["last_run"] == run:
                return {**_view(job), "advanced": False}
            due_on = date.fromisoformat(job["next_due"])
            ref = max(date.fromisoformat(run), due_on)
            nxt = next_after(job["cadence"], ref, due_on)
            conn.execute("UPDATE jobs SET last_run = ?, last_result = ?, next_due = ?, status = ?, confirmed_for = NULL "
                         "WHERE key = ?", (run, ns.result, (nxt or ref).isoformat(), "active" if nxt else "done", ns.key))
            return {**_view(_get(conn, ns.key)), "advanced": True}

    def preview_args(p):
        p.add_argument("cadence")
        p.add_argument("--from", dest="start", required=True, type=iso_date, help="first reference date")
        p.add_argument("--until", required=True, type=iso_date)

    @registry.verb("schedule", "preview", mode="read",
                   desc="the dates a cadence produces from --from through --until (to check it against known release dates)",
                   args=preview_args)
    def preview(ns):
        ref, end, dates = date.fromisoformat(ns.start) - timedelta(days=1), date.fromisoformat(ns.until), []
        while True:
            ref = next_after(ns.cadence, ref)
            if ref is None or ref > end:
                return dates
            dates.append(f"{ref.isoformat()} {calendar.day_abbr[ref.weekday()]}")
