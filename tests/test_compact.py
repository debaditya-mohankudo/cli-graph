"""The large verbs' compact default, and `--full` (task:eaefe8b3)."""
import argparse
import unittest

from mac.groups._compact import compact_events, compact_freshness

EVENT = {"calendar": "market-watch", "calendarId": "x", "title": "CPI", "start": "2026-12-10T19:00:00",
         "end": "2026-12-10T20:00:00", "location": None, "notes": "long", "isAllDay": False}
ROW = {"graph_file": "ontology/g.json", "node_id": "n", "metric": "m", "as_of": "2026-11-27",
       "source": "s" * 60, "confidence": None, "unit": "pct", "n_rows": 3,
       "expected": "2026-11-27", "stale": False}


class CompactTest(unittest.TestCase):
    def test_events_keep_start_and_title(self):
        self.assertEqual(compact_events([EVENT], argparse.Namespace(calendar="market-watch")),
                         [{"start": EVENT["start"], "title": "CPI"}])

    def test_events_name_the_calendar_when_not_filtered_by_one(self):
        self.assertEqual(list(compact_events([EVENT], argparse.Namespace())[0]),
                         ["calendar", "start", "title"])

    def test_freshness_over_all_graphs_is_one_entry_per_graph(self):
        rows = [ROW, {**ROW, "metric": "o", "as_of": "2026-11-20", "stale": True},
                {**ROW, "graph_file": "ontology/h.json"}]
        report = compact_freshness({"expected": "2026-11-27", "entries": rows}, argparse.Namespace())
        self.assertEqual(report["expected"], "2026-11-27")
        self.assertEqual(report["entries"][0], {"graph_file": "ontology/g.json", "metrics": 2, "stale": 1,
                                                "oldest": "2026-11-20", "newest": "2026-11-27"})
        self.assertEqual(len(report["entries"]), 2)

    def test_freshness_of_one_graph_groups_metrics_by_node_and_date(self):
        rows = [ROW, {**ROW, "source": "second"}, {**ROW, "metric": "o"},
                {**ROW, "metric": "p", "as_of": "2026-11-20"}]
        report = compact_freshness({"entries": rows}, argparse.Namespace(graph_file="ontology/g.json"))
        self.assertEqual(report["entries"], [{"node_id": "n", "as_of": "2026-11-27", "metrics": ["m", "o"]},
                                             {"node_id": "n", "as_of": "2026-11-20", "metrics": ["p"]}])

    def test_freshness_of_a_node_keeps_rows_and_cuts_source(self):
        report = compact_freshness({"entries": [ROW]},
                                   argparse.Namespace(graph_file="ontology/g.json", node="n"))
        self.assertEqual(set(report["entries"][0]),
                         {"node_id", "metric", "as_of", "source", "n_rows", "stale"})
        self.assertEqual(len(report["entries"][0]["source"]), 41)

    def test_freshness_of_a_node_across_graphs_names_the_graph(self):
        report = compact_freshness({"entries": [ROW]}, argparse.Namespace(node="n"))
        self.assertEqual(report["entries"][0]["graph_file"], "ontology/g.json")


if __name__ == "__main__":
    unittest.main()
