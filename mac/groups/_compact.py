"""Output shaping for the verbs whose results are large (task:eaefe8b3).

Each function takes a verb's full result and returns the compact default;
`--full` skips it. The list and object shapes stay the same, so a caller
reading a kept key works either way.
"""

SOURCE_CHARS = 40


def compact_events(events, ns):
    """calendar list_events: title and start only; notes and the rest need --full."""
    if not isinstance(events, list):
        return events
    keys = ("start", "title") if hasattr(ns, "calendar") else ("calendar", "start", "title")
    return [{k: event[k] for k in keys if k in event} for event in events]


def compact_freshness(report, ns):
    """graph_metrics freshness, shaped by how narrow the question is (task:595fe3c2):
    every graph -> one entry per graph; --graph-file -> metric names grouped by
    node and newest date; --node -> one row per metric with its source."""
    rows = report.get("entries", [])
    if hasattr(ns, "node"):
        entries = _freshness_rows(rows, ns)
    elif hasattr(ns, "graph_file"):
        entries = _freshness_by_node(rows)
    else:
        entries = _freshness_by_graph(rows)
    return {**report, "entries": entries}


def _freshness_by_graph(rows):
    graphs = {}
    for row in rows:
        graphs.setdefault(row["graph_file"], []).append(row)
    return [{"graph_file": graph, "metrics": len(group), "stale": sum(r["stale"] for r in group),
             "oldest": min(r["as_of"] for r in group), "newest": max(r["as_of"] for r in group)}
            for graph, group in graphs.items()]


def _freshness_by_node(rows):
    """Staleness needs no flag here: an `as_of` before the report's `expected` is stale."""
    groups = {}
    for row in rows:
        # a dict as an ordered set: two sources on one date list the metric once
        groups.setdefault((row["node_id"], row["as_of"]), {})[row["metric"]] = None
    return [{"node_id": node, "as_of": as_of, "metrics": list(metrics)}
            for (node, as_of), metrics in groups.items()]


def _freshness_rows(rows, ns):
    """`expected` is already at the top, `graph_file` is the filter when one was given."""
    drop = {"expected", "unit"} | ({"graph_file"} if hasattr(ns, "graph_file") else set())
    entries = []
    for row in rows:
        row = {k: v for k, v in row.items() if k not in drop and v is not None}
        source = row.get("source", "")
        if len(source) > SOURCE_CHARS:
            row["source"] = source[:SOURCE_CHARS].rstrip() + "…"
        entries.append(row)
    return entries
