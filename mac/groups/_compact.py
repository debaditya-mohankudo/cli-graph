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
    """graph_metrics freshness: `expected` is already at the top, `graph_file` is the filter."""
    drop = {"expected", "unit"} | ({"graph_file"} if hasattr(ns, "graph_file") else set())
    entries = []
    for row in report.get("entries", []):
        row = {k: v for k, v in row.items() if k not in drop and v is not None}
        source = row.get("source", "")
        if len(source) > SOURCE_CHARS:
            row["source"] = source[:SOURCE_CHARS].rstrip() + "…"
        entries.append(row)
    return {**report, "entries": entries}
