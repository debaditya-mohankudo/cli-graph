"""mac schedule: cadence dates, gates, done idempotence, store isolation (task:96b3458e). No network, no real store."""
import os
import tempfile
import unittest
from datetime import date
from unittest import mock

from mac.contract import Failure
from mac.groups import curl, schedule
from mac.registry import Registry, load_groups


def run(verb, **kw):
    """Call a registered verb handler with a namespace."""
    import argparse
    reg = Registry()
    schedule.register(reg)
    ns = argparse.Namespace(**{"no_probe": False, **kw})
    return reg.get("schedule", verb).handler(ns)


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "schedule.sqlite")
        p = mock.patch.dict(os.environ, {"MAC_SCHEDULE_DB": self.db})
        p.start()
        self.addCleanup(p.stop)

    def test_store_is_the_env_path_and_never_the_real_file(self):
        run("seed")
        self.assertTrue(os.path.exists(self.db))
        self.assertEqual(str(schedule._db_path()), self.db)

    def test_cadence_dates_dec_2026_to_mar_2027(self):
        pv = lambda c: run("preview", cadence=c, start="2026-12-01", until="2027-03-31")
        self.assertEqual(pv("monthly:10"), ["2026-12-10 Thu", "2027-01-11 Mon", "2027-02-10 Wed", "2027-03-10 Wed"])
        # 2027-01-10 is a Sunday: rolls to Monday the 11th.
        self.assertEqual(pv("semimonthly:5,20"),
                         ["2026-12-07 Mon", "2026-12-21 Mon", "2027-01-05 Tue", "2027-01-20 Wed",
                          "2027-02-05 Fri", "2027-02-22 Mon", "2027-03-05 Fri", "2027-03-22 Mon"])
        self.assertEqual(pv("monthly:31"), ["2026-12-31 Thu", "2027-02-01 Mon", "2027-03-01 Mon", "2027-03-31 Wed"])

    def test_month_end_rolls_into_next_month_without_skipping(self):
        # Feb 28 2027 is a Sunday -> Mar 1; a run on Mar 1 must move to the next month's date, not repeat.
        # Jan 31 and Feb 28 2027 are Sundays: they roll to Feb 1 and Mar 1.
        self.assertEqual(schedule.next_after("monthly:31", date(2027, 1, 31)), date(2027, 2, 1))
        self.assertEqual(schedule.next_after("monthly:31", date(2027, 2, 1), date(2027, 2, 1)), date(2027, 3, 1))
        self.assertEqual(schedule.next_after("monthly:31", date(2027, 3, 1), date(2027, 3, 1)), date(2027, 3, 31))

    def test_bad_cadence_is_refused(self):
        for bad in ("weekly", "monthly", "monthly:40", "semimonthly:20,5", "once:3", "monthly:a"):
            with self.assertRaises(Failure, msg=bad):
                schedule._parse(bad)

    def test_unknown_gate_cannot_be_added_as_a_shell_string(self):
        reg = Registry()
        schedule.register(reg)
        import argparse
        p = argparse.ArgumentParser()
        reg.get("schedule", "add").configure(p)
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr"):
                p.parse_args(["k", "s", "--cadence", "once", "--next-due", "2026-12-19", "--gate", "rm -rf /"])

    def test_date_not_reached_is_not_listed_as_due(self):
        run("seed")
        keys = [r["key"] for r in run("due", as_of="2026-12-16")]
        self.assertEqual(keys, ["fii-dii-daily"])

    def test_confirm_gate_waits_then_runs_after_confirm(self):
        run("seed")
        (nsdl,) = [r for r in run("due", as_of="2026-12-19") if r["key"] == "index-inflows-nsdl"]
        self.assertEqual(nsdl["state"], "waiting")
        self.assertIn("not confirmed", nsdl["reason"])
        run("confirm", key="index-inflows-nsdl")
        (nsdl,) = [r for r in run("due", as_of="2026-12-19") if r["key"] == "index-inflows-nsdl"]
        self.assertEqual(nsdl["state"], "runnable")
        self.assertIn("attended only", nsdl["note"])
        self.assertIn("ask the user", nsdl["note"])

    def test_amfi_gate_uses_the_probe(self):
        run("seed")
        with mock.patch.object(schedule, "_probe_amfi", return_value=(False, "AMFI file not out yet")) as probe:
            (amfi,) = [r for r in run("due", as_of="2027-01-11") if r["key"] == "index-inflows-amfi"]
        self.assertEqual((amfi["state"], amfi["reason"]), ("waiting", "AMFI file not out yet"))
        self.assertEqual(probe.call_args[0][0], "https://portal.amfiindia.com/spages/amdec2026repo.xls")
        with mock.patch.object(schedule, "_probe_amfi", return_value=(True, "AMFI file is out")):
            (amfi,) = [r for r in run("due", as_of="2027-01-11") if r["key"] == "index-inflows-amfi"]
        self.assertEqual(amfi["state"], "runnable")

    def test_no_probe_skips_the_network(self):
        run("seed")
        with mock.patch.object(schedule, "_probe_amfi") as probe:
            rows = run("due", as_of="2027-01-11", no_probe=True)
        probe.assert_not_called()
        self.assertEqual([r["state"] for r in rows if r["key"] == "index-inflows-amfi"], ["waiting"])

    def test_probe_treats_html_and_failure_as_not_out(self):
        html = {"status": 200, "bytes": 10, "content_type": "text/html"}
        xls = {"status": 200, "bytes": 10, "content_type": "application/vnd.ms-excel"}
        with mock.patch.object(curl, "_run", return_value=html):
            self.assertFalse(schedule._probe_amfi("u")[0])
        with mock.patch.object(curl, "_run", return_value=xls):
            self.assertTrue(schedule._probe_amfi("u")[0])
        with mock.patch.object(curl, "_run", side_effect=Failure("tool_error", "boom")):
            self.assertFalse(schedule._probe_amfi("u")[0])

    def test_done_advances_records_result_and_is_idempotent(self):
        run("seed")
        out = run("done", key="index-inflows-nsdl", result="Dec 1-15 loaded", run_date="2026-12-19")
        self.assertEqual((out["next_due"], out["last_run"], out["last_result"], out["advanced"]),
                         ("2027-01-05", "2026-12-19", "Dec 1-15 loaded", True))
        again = run("done", key="index-inflows-nsdl", result="re-run", run_date="2026-12-19")
        self.assertEqual((again["next_due"], again["advanced"], again["last_result"]), ("2027-01-05", False, "Dec 1-15 loaded"))

    def test_late_run_moves_past_the_run_date_and_clears_confirm(self):
        run("seed")
        run("confirm", key="index-inflows-nsdl")
        out = run("done", key="index-inflows-nsdl", result="late", run_date="2027-01-06")
        self.assertEqual(out["next_due"], "2027-01-20")
        with schedule._conn() as conn:
            self.assertIsNone(conn.execute("SELECT confirmed_for FROM jobs WHERE key='index-inflows-nsdl'").fetchone()[0])

    def test_once_job_finishes(self):
        run("add", key="x", skill="s", args="", cadence="once", next_due="2026-12-20", gate="date", browser=False)
        self.assertEqual(run("done", key="x", result="ok", run_date="2026-12-20")["status"], "done")
        self.assertEqual(run("due", as_of="2027-01-01"), [])

    def test_unknown_job_and_duplicate_add_fail(self):
        with self.assertRaises(Failure):
            run("confirm", key="nope")
        run("seed")
        with self.assertRaises(Failure):
            run("add", key="fii-dii-daily", skill="s", args="", cadence="once", next_due="2026-12-20", gate="date", browser=False)

    def test_seed_is_idempotent(self):
        self.assertEqual(len(run("seed")["added"]), 3)
        self.assertEqual(run("seed")["added"], [])


class AmfiAllowlistTest(unittest.TestCase):
    def test_amfi_is_allowed_and_an_unlisted_host_is_still_refused(self):
        self.assertEqual(curl._check("https://portal.amfiindia.com/spages/amdec2026repo.xls")[0], "portal.amfiindia.com")
        with self.assertRaises(Failure):
            curl._check("https://evil-amfiindia.com/x")
        with self.assertRaises(Failure):
            curl._check("http://portal.amfiindia.com/x")
        with self.assertRaises(Failure):
            curl._check("https://example.com/x")


if __name__ == "__main__":
    unittest.main()
