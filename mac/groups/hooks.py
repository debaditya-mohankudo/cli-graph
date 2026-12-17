"""`mac hooks` — the hook server's event log, session id and hook logs, wrapping claude-hooks' hooks__* handlers.

`last_response` reads the file claude-hooks' Stop hook overwrites after every
response (~/.claude/last_response.md; CLAUDE_LAST_RESPONSE overrides).
`session_id` calls the hook server's HTTP port (8766) and reports an error when
it is not running.
"""
import argparse
import os
from datetime import datetime
from pathlib import Path

from mac.groups._backend import given
from mac.groups._hooks import call, text_or_file
from mac.contract import Failure

UNSET = argparse.SUPPRESS


def register(registry):
    @registry.verb("hooks", "server_memory", mode="read",
                   desc="recent session activity: the last prompts, tool calls and task activations across sessions",
                   args=lambda p: p.add_argument("--n-events", dest="n_events", type=int, default=UNSET))
    def server_memory(ns):
        return call("hooks", "server_memory", **given(ns, ("n_events",)))

    @registry.verb("hooks", "session_id", mode="read", desc="the current session's id and turn")
    def session_id(ns):
        return call("hooks", "session_id")

    def logs_args(p):
        p.add_argument("--level", default=UNSET, help="INFO, WARNING, ERROR ...")
        p.add_argument("--logger", default=UNSET, help="logger name substring")
        p.add_argument("--search", default=UNSET, help="substring of the message")
        p.add_argument("--format", default=UNSET, choices=("toon", "json"))

    @registry.verb("hooks", "read_logs_sqlite", mode="read",
                   desc="query the hook server's log table by level, logger or message text", args=logs_args)
    def read_logs_sqlite(ns):
        return call("hooks", "read_logs_sqlite", **given(ns, ("level", "logger", "search", "limit", "format")))

    @registry.verb("hooks", "last_response", mode="read",
                   desc="the last assistant reply, saved by the Stop hook and overwritten each turn")
    def last_response(ns):
        path = Path(os.environ.get("CLAUDE_LAST_RESPONSE") or "~/.claude/last_response.md").expanduser()
        try:
            text = path.read_text()
        except OSError:
            raise Failure("not_found", f"no saved response at {path} (the Stop hook writes it)")
        return {"path": str(path), "modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"), "text": text.rstrip("\n")}


    # WebSearch result cache (claude-hooks src/tools/web_search_cache.py, SQLite).
    # The PostToolUse hook stores every WebSearch; the PreToolUse hook serves fresh hits.
    @registry.verb("hooks", "web_search_get", mode="read",
                   desc="a cached WebSearch result for a query (hit or miss, with its age); --allow-stale also returns an expired one",
                   args=lambda p: (p.add_argument("query"),
                                   p.add_argument("--mode", default=UNSET, choices=("standard", "extended")),
                                   p.add_argument("--allow-stale", dest="allow_stale", action="store_true", default=UNSET)))
    def web_search_get(ns):
        return call("web_search_cache", "get", query=ns.query, **given(ns, ("mode", "allow_stale")))

    @registry.verb("hooks", "web_search_find", mode="read",
                   desc="stored WebSearch queries or results containing a text, newest first, fresh or not",
                   args=lambda p: p.add_argument("text"))
    def web_search_find(ns):
        return call("web_search_cache", "find", text=ns.text, **given(ns, ("limit",)))

    @registry.verb("hooks", "web_search_stats", mode="read",
                   desc="WebSearch cache row counts: total, fresh, stale and hits served")
    def web_search_stats(ns):
        return call("web_search_cache", "stats")

    def put_args(p):
        p.add_argument("query")
        p.add_argument("--result", default=None, help="the result text")
        p.add_argument("--result-file", dest="result_file", default=None, help="read the result from PATH (- for stdin)")
        p.add_argument("--mode", default=UNSET, choices=("standard", "extended"))
        p.add_argument("--ttl-s", dest="ttl_s", type=int, default=UNSET, help="override the TTL rule, in seconds")

    @registry.verb("hooks", "web_search_put", mode="write",
                   desc="store a WebSearch result under a query (the hook does this automatically; use for results found another way)",
                   args=put_args)
    def web_search_put(ns):
        text_or_file(ns, "result", "--result", required=True)
        return call("web_search_cache", "put", query=ns.query, result=ns.result, **given(ns, ("mode", "ttl_s")))

    @registry.verb("hooks", "web_search_purge", mode="write",
                   desc="delete cached WebSearch rows older than --days (0 clears the cache)",
                   args=lambda p: p.add_argument("--days", type=float, required=True))
    def web_search_purge(ns):
        return call("web_search_cache", "purge", days=ns.days)

    # Bash command audit (claude-hooks src/tools/bash_audit.py), written by the PreToolUse hook.
    def audit_args(p):
        p.add_argument("--search", default=UNSET, help="substring of the command")
        p.add_argument("--since", default=UNSET, help="local YYYY-MM-DD[ HH:MM[:SS]]")
        p.add_argument("--session", default=UNSET, help="session id or its first characters")
        p.add_argument("--blocked", action="store_true", default=UNSET, help="only commands a hook gate denied")

    @registry.verb("hooks", "bash_audit", mode="read",
                   desc="audit log of every Bash command run in Claude Code sessions: time, session, directory, command, gate denial",
                   args=audit_args)
    def bash_audit(ns):
        return call("bash_audit", "find", **given(ns, ("search", "since", "session", "blocked", "limit")))

    # Every-tool audit (claude-hooks src/tools/tool_audit.py, task:d9935ce0): Read, Edit, Write, MCP and the rest.
    def tool_audit_args(p):
        p.add_argument("--search", default=UNSET, help="substring of the masked tool input")
        p.add_argument("--tool", default=UNSET, help="exact tool name, e.g. Edit or mcp__server__tool")
        p.add_argument("--since", default=UNSET, help="local YYYY-MM-DD[ HH:MM[:SS]]")
        p.add_argument("--session", default=UNSET, help="session id or its first characters")
        p.add_argument("--blocked", action="store_true", default=UNSET, help="only calls a hook gate denied")
        p.add_argument("--unpaired", action="store_true", default=UNSET,
                       help="only calls with no recorded outcome; a failed call has an is_error=1 outcome (PostToolUseFailure) and is not listed, a user-cancelled one is documented to fire neither hook (verified once on 2026-12-17: it leaves no outcome row) and may still be listed")
        p.add_argument("--unreviewed", action="store_true", default=UNSET,
                       help="only calls no hook gate reviewed (decision none) in bypassPermissions/dontAsk/acceptEdits")
        p.add_argument("--mode", default=UNSET, help="comma-separated permission modes for --unreviewed")
        p.add_argument("--watched", action="store_true", default=UNSET,
                       help="only calls flagged as writing a settings or hook file (a heuristic flag, never a decision)")

    @registry.verb("hooks", "tool_audit", mode="read",
                   desc="audit log of every tool call in Claude Code sessions, not only Bash: time, session, tool, masked input, gate denial",
                   args=tool_audit_args)
    def tool_audit(ns):
        return call("tool_audit", "find", **given(ns, ("search", "tool", "since", "session", "blocked", "unpaired", "unreviewed", "mode", "watched", "limit")))

    def file_hash_args(p):
        p.add_argument("--since", default=UNSET, help="local YYYY-MM-DD[ HH:MM[:SS]]")
        p.add_argument("--path", default=UNSET, help="substring of the resolved file path")
        p.add_argument("--kind", default=UNSET, choices=("first", "changed", "missing", "restored"),
                       help="first rows are the baseline, not changes")

    @registry.verb("hooks", "file_hash", mode="read",
                   desc="changes to settings.json, settings.local.json, hook files and *_audit.py seen by SessionStart: path, kind, old and new sha256",
                   args=file_hash_args)
    def file_hash(ns):
        return call("file_hash", "find", **given(ns, ("since", "path", "kind", "limit")))

    def audit_gaps_args(p):
        p.add_argument("--since", default=UNSET, help="local YYYY-MM-DD (default today); bounds the transcript scan")
        p.add_argument("--min-unpaired", dest="min_unpaired", type=int, default=UNSET,
                       help="per-session unpaired count that earns a listing (default 5)")

    @registry.verb("hooks", "audit_gaps", mode="read",
                   desc="where the tool audit is missing data, per day: calls with no outcome, audit write failures, transcript tool calls the audit never saw",
                   args=audit_gaps_args)
    def audit_gaps(ns):
        return call("tool_audit", "gaps", **given(ns, ("since", "min_unpaired")))
