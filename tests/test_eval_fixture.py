"""The find_cli fixtures stay valid; scoring them is opt-in (task:597ac09d).

Scoring the live sets takes about half the suite's time, so by default only
verbs that are new against HEAD's graph are scored. FIND_CLI_EVAL=1 runs the
full gates; tests/eval_find_cli.py is the report.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import eval_find_cli as ev
import find_cli
from graph.validate_edges import command_ids

full_eval = unittest.skipUnless(os.environ.get("FIND_CLI_EVAL"),
                                "full find_cli eval: set FIND_CLI_EVAL=1")


class NewVerbTest(unittest.TestCase):
    """Verbs added since HEAD are found by the fixture phrases that expect them."""

    def test_new_verbs_are_found(self):
        repo = Path(__file__).resolve().parent.parent
        head = subprocess.run(["git", "show", "HEAD:graph/cli_graph.json"], cwd=repo,
                              capture_output=True, text=True, check=True).stdout
        graph, edges = find_cli.load()
        new = set(command_ids(graph)) - set(command_ids(json.loads(head)))
        if not new:
            self.skipTest("no new verbs")
        phrases = [p for p in ev.load_fixture() if new & set(p["expect"])]
        uncovered = new - {c for p in phrases for c in p["expect"]}
        self.assertEqual(sorted(uncovered), [], "add a phrase to tests/eval_phrases.json")
        self.assertEqual([r["phrase"] for r in ev.score(phrases, graph, edges) if not r["hit"]], [])


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.graph, self.edges = find_cli.load()
        self.phrases = ev.load_fixture()

    def test_about_twenty_phrases_each_with_an_expectation(self):
        self.assertGreaterEqual(len(self.phrases), 20)
        for p in self.phrases:
            self.assertTrue(p["phrase"].strip())
            self.assertIn(p["source"], ("transcript", "paraphrase", "synonym", "negative"))
            # only a negative may expect nothing, and a negative must (task:d08ebd55)
            self.assertEqual(not p["expect"], p["source"] == "negative", p["phrase"])

    def test_every_expected_id_is_a_command_in_the_committed_graph(self):
        self.assertEqual(ev.unknown_ids(self.phrases, self.graph), [])

    def test_unknown_id_is_reported(self):
        bad = [{"phrase": "x", "expect": ["mac nope verb"], "source": "paraphrase"}]
        self.assertEqual(ev.unknown_ids(bad, self.graph), [("x", "mac nope verb")])

    @full_eval
    def test_subgraph_hit_rate_meets_the_gate(self):
        rows = ev.score(self.phrases, self.graph, self.edges)
        rate = sum(r["hit"] for r in rows) / len(rows)
        misses = [r["phrase"] for r in rows if not r["hit"]]
        self.assertGreaterEqual(rate, ev.THRESHOLD, misses)

    @full_eval
    def test_seed_hit_rate_meets_its_gate(self):
        # task:9d42faae: the subgraph rate alone passes while seeds slip.
        s = ev.rates(ev.score(self.phrases, self.graph, self.edges))
        self.assertGreaterEqual(s["seed_rate"], ev.SEED_THRESHOLD, s)


class HeldoutTest(unittest.TestCase):
    """eval_heldout.json: logged real queries, scored apart and never tuned on (task:9d42faae)."""

    def setUp(self):
        self.graph, self.edges = find_cli.load()
        self.heldout = ev.load_fixture(ev.HELDOUT)

    def test_every_phrase_is_logged_and_may_expect_nothing(self):
        self.assertTrue(self.heldout)
        for p in self.heldout:
            self.assertTrue(p["phrase"].strip())
            self.assertIsInstance(p["expect"], list, p["phrase"])
            self.assertEqual(p["source"], "logged", p["phrase"])

    def test_every_expected_id_is_a_command_in_the_committed_graph(self):
        self.assertEqual(ev.unknown_ids(self.heldout, self.graph), [])

    def test_no_held_out_phrase_is_in_the_tuning_set(self):
        tuning = {p["phrase"].strip().lower() for p in ev.load_fixture()}
        self.assertEqual([p["phrase"] for p in self.heldout
                          if p["phrase"].strip().lower() in tuning], [])


class AbstainTest(unittest.TestCase):
    def setUp(self):
        self.graph, self.edges = find_cli.load()

    def test_empty_expect_is_scored_as_abstention_and_left_out_of_hit_rates(self):
        phrases = [{"phrase": "book a flight to delhi", "expect": []},
                   {"phrase": "list reminder lists", "expect": ["mac reminders lists"]}]
        rows = ev.score(phrases, self.graph, self.edges)
        self.assertTrue(rows[0]["abstained"])
        s = ev.rates(rows)
        self.assertEqual((s["n"], s["hits"], s["negatives"], s["abstained"]), (1, 1, 1, 1))

    def test_returning_seeds_for_an_empty_expect_is_not_an_abstention(self):
        rows = ev.score([{"phrase": "list reminder lists", "expect": []}], self.graph, self.edges)
        self.assertFalse(rows[0]["abstained"])
        self.assertEqual(ev.rates(rows)["abstained"], 0)


def _row(phrase, expect, rank, seeds, low=False):
    return {"phrase": phrase, "expect": expect, "hit": bool(rank), "seed_hit": bool(rank),
            "rank": rank, "abstained": not seeds, "low": low,
            "result": {"seeds": [{"id": i, "score": 5.0} for i in seeds], "neighbours": []}}


class ConfidentWrongTest(unittest.TestCase):
    """task:e720fe9a: hand-built rows, so the count never depends on the live graph's scores."""

    def setUp(self):
        self.rows = [
            _row("right", ["a"], 1, ["a", "b"]),
            _row("rank two", ["a"], 2, ["b", "a"]),            # expected command is in the seeds
            _row("wrong", ["a"], None, ["b", "c"]),            # counted
            _row("wrong but low", ["a"], None, ["b"], low=True),
            _row("negative, seeds", [], None, ["b"]),          # counted
            _row("negative, low", [], None, ["b"], low=True),
            _row("negative, none", [], None, []),
        ]

    def test_counts_only_high_confidence_rows_without_an_expected_seed(self):
        self.assertEqual([r["phrase"] for r in ev.confident_wrong(self.rows)],
                         ["wrong", "negative, seeds"])
        self.assertEqual(ev.rates(self.rows)["confident_wrong"], 2)

    def test_report_names_the_wrong_top_command_and_marks_confidence(self):
        import io
        buf = io.StringIO()
        ev.report(self.rows, out=buf)
        out = buf.getvalue()
        self.assertIn("confident wrong    2", out)
        self.assertIn("'wrong' -> b  5.0", out)
        self.assertRegex(out, r"seed#1\s+high right")
        self.assertRegex(out, r"MISS\s+low  wrong but low")

    def test_ceiling_gates_the_tuning_set_only(self):
        import io
        import contextlib
        from unittest import mock
        rows = self.rows
        with mock.patch.object(ev, "score", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()):
            # the mock also feeds the held-out set, so its seed gate is switched off here
            self.assertEqual(ev.main(["--threshold", "0", "--seed-threshold", "0",
                                      "--heldout-seed-threshold", "0",
                                      "--confident-wrong-ceiling", "2"]), 0)
            self.assertEqual(ev.main(["--threshold", "0", "--seed-threshold", "0",
                                      "--heldout-seed-threshold", "0",
                                      "--confident-wrong-ceiling", "1"]), 1)

    @full_eval
    def test_committed_ceiling_holds_on_the_live_tuning_set(self):
        graph, edges = find_cli.load()
        s = ev.rates(ev.score(ev.load_fixture(), graph, edges))
        self.assertLessEqual(s["confident_wrong"], ev.CONFIDENT_WRONG_CEILING)


@full_eval
class MainTest(unittest.TestCase):
    def test_exit_code_follows_the_threshold(self):
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--threshold", "0"]), 0)
            self.assertEqual(ev.main(["--threshold", "1.01"]), 1)

    def test_seed_threshold_alone_fails_the_gate(self):
        import io
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ev.main(["--threshold", "0", "--seed-threshold", "1.01"]), 1)

    def test_held_out_seed_rate_gates_the_exit_code(self):
        import io
        import contextlib
        import json
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "heldout.json"
            path.write_text(json.dumps({"phrases": [
                {"phrase": "list reminder lists", "expect": ["mac git push"], "source": "logged"},
                {"phrase": "list reminder lists", "expect": [], "source": "logged"}]}))
            buf = io.StringIO()
            with mock.patch.object(ev, "HELDOUT", path), contextlib.redirect_stdout(buf):
                self.assertEqual(ev.main([]), 1)
                self.assertEqual(ev.main(["--heldout-seed-threshold", "0"]), 0)
        held = buf.getvalue().split("== held-out")[1]
        self.assertIn("subgraph hit rate  0/1", held)
        self.assertIn("abstention         0/1", held)

    def test_committed_held_out_threshold_holds_on_the_live_set(self):
        graph, edges = find_cli.load()
        s = ev.rates(ev.score(ev.load_fixture(ev.HELDOUT), graph, edges))
        self.assertGreaterEqual(s["seed_rate"], ev.HELDOUT_SEED_THRESHOLD)


if __name__ == "__main__":
    unittest.main()
