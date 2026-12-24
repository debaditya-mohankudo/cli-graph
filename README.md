# cli-graph

A `mac` command-line tool and a single `find_cli` MCP tool. Together they
replace the ~300 per-tool MCP schemas that local-mac, astrology-mcp,
stock-tracker-mcp and sysml-mcp used to load into every Claude session.

Today the agent calls a single tool, `find_cli("what I want to do")`. It
returns the few `mac` commands that fit, each with its usage line. The agent
then runs the chosen command through Bash:

```bash
mac reminders list --list market-watch-reminders --json
mac safari read text --expect-host nseindia.com
mac calendar add_event --calendar market-watch --notes "..." "RBI policy" 2026-12-05T10:00:00
```

The handlers are not rewritten: `mac` calls the existing MCP implementations,
so a CLI call and an MCP call share one code path.

## Layout

| Path | What it is |
|---|---|
| `bin/mac` | Launcher. Runs `python -m mac` under this repo's uv `.venv` (`~/bin/mac` is a symlink to it). |
| `mac/` | The dispatcher: argument parsing, help, the output/error contract (`contract.py`), and one module per area under `mac/groups/`. |
| `mac/groups/_backend.py` | Runs local-mac's handlers in-process through its own `dispatcher.resolve` / `invoke`, so the same logging and safety gates apply. |
| `mac/groups/_hooks.py` | Runs claude-hooks' `src/tools` handlers (`memory`, `vault_map`, `hooks`, `web_search_cache`) in a subprocess of claude-hooks' own interpreter, via `_hooks_runner.py`. No MCP server and no Ollama start-up; about 0.3s a call. |
| `mac/groups/_mcp_proxy.py` | Runs a separate MCP server's tool for each call (`astrology`, `wyckoff` (its verbs are `mac stock`), `sysml` over stdio). The servers have their own venvs or are Node bundles. |
| `graph/cli_graph.json` | Command graph **generated** from `mac --help --json`: a `groups` and a `domains` overview first, then one node per command. Never hand-edited. |
| `graph/edges.json` | Hand-written edges between commands: `alias_of`, `requires`, `feeds`, `prefer_over`. |
| `graph/groups.json` | Hand-written groups of areas (communication, productivity, ...). `graph/generate.py` adds them to the graph's `groups` and `domains` sections. |
| `graph/tags.json` | Hand-written search words per command, added to its BM25 document; checked by `graph/tags.py` (confidence ignores them). |
| `graph/domains.json` | Plain words per group for `find_cli`'s optional domain layer, checked by `graph/domains.py` (off in the server; see `docs/how-it-works.md`). |
| `find_cli/` | The MCP server (`server.py`): BM25 ranking (`rank.py`), edge and sibling expansion (`expand.py`), usage counts (`usage.py`). |
| `tools/` | Generators: `gen_groups.py` (local-mac group modules), `gen_mcp_groups.py` (proxy group modules), `gen_permissions.py` (Claude Code permission rules). `cutover.py` turns the migrated MCP servers off or back on (one backup per cutover; pass `299daf58` for the claude-hooks one). |
| `tests/` | Unit, drift and hook-parity tests, the `find_cli` hit-rate eval (`eval_find_cli.py`) and the caller-picks experiment (`pick_from_index.py`). |
| `docs/how-it-works.md` | Walkthrough of how `find_cli` ranks and expands. |
| `concept_store/concepts.json` | Architectural notes and invariants for the repo. |

## The `mac` CLI

```
mac <area> <verb> [options]
mac --help                 # areas and verb counts
mac <area> --help          # verbs, read/write mode, usage lines
mac --help --json          # every command as JSON rows (feeds graph/generate.py)
```

There are 277 verbs across 36 areas: `astrology`, `browser`, `calendar`, `claude`, `cli`, `cli_log`, `connector`, `contacts`, `curl`,
`encdb`, `git`, `graph_metrics`, `hooks`, `imessage`, `kitty`, `kospi`, `mail`, `market`, `memory`, `music`, `notes`, 
`podcasts`, `reminders`, `schedule`, `sound`, `sqlite`, `sysml`, `system`, `time`, `vault`, `vault_log`, `vault_map`, `vault_rag`,
`stock`, `storage`, `vpn`. `storage` never deletes a file: `status` (data-volume space and local Time Machine snapshots) and `top` (largest entries directly under a folder, sized with `du`; each scan is cached for 24h in `~/.claude/mac_storage_cache.sqlite`, `--refresh` rescans, `MAC_STORAGE_CACHE_DB` overrides the path). `stock` runs stock-tracker-mcp code in its environment (NSE option chains, US-listed quotes) and also carries the 13 tracker verbs of stock-tracker-mcp's MCP server (Wyckoff analysis, `update_run`, `db_init_state`, `next_step`, ...; generated into `mac/groups/stock_mcp.py`, formerly the `wyckoff` area); `MAC_STOCK_TRACKER_DIR` overrides the repo path. `graph_metrics` does the same for stock-tracker-mcp's graph metric store: each verb runs `python -m stock_tracker.utils.graph_metrics --json <subcommand>` (loaders, `series`, `latest`, `freshness`, hand-entered `record`s) and returns its JSON, passing only the options the caller set. `kospi` wraps stock-tracker-mcp's `krx` and `nifty_kospi_pair` modules the same way: KOSPI closes, KRX foreign/institution/retail flows, SK hynix and Samsung foreign holding (Naver, cached in fii_dii.db) and the Nifty vs KOSPI pair checklist. `vault_log` reads and appends to an insert-only SQLite log of vault file creates, edits and reads, by running `mac/vault_file_log.py` (moved here from stock-tracker-mcp 2026-11-25; `MAC_VAULT_LOG_SCRIPT` overrides its path), and `scan` then re-parses the changed notes in claude-hooks' vault index; `cli find` is the `find_cli` lookup as a command and `cli skills` lists the installed Claude skills (global and `~/workspace/*/.claude/skills`; read-only). `encdb` reports which personal SQLite DBs are encrypted at rest (`status`, with a migrate-or-leave decision per DB) and encrypts one in place (`migrate`: backup first, row counts and `integrity_check` verified before the swap; asks every call). The key is `secrets/memory.key` (git-crypt), read by `mac/encdb.py`, the one opener for these files (apsw-sqlite3mc, `cipher=sqlcipher`). `schedule` is a run schedule for release-driven graph skills: a jobs table in `~/.claude/schedule.sqlite` (`MAC_SCHEDULE_DB` overrides it) with a cadence, a next due date and a gate from a fixed set (`date`, `confirm`, `amfi_file`; never a shell string). `due` lists jobs whose date has arrived as runnable or waiting with the reason and never runs one; `done` records a result and moves the date; `seed`, `add`, `list`, `confirm` and `preview` round it out. `curl` is the audited HTTP client: `get` fetches an allowlisted https URL (hosts in `mac/groups/curl.py`, now including `amfiindia.com` for the schedule's AMFI probe, redirects re-checked hop by hop, body capped with the full copy saved to a file), `post` is its write-mode twin that prompts every call, and `log` reads the per-request audit table (`~/.claude/mac_curl_audit.sqlite`: time, session, method, host, path, status, bytes, sha256; never bodies or headers). `sqlite` looks inside any SQLite file, encrypted or not, and cannot change it: `list` (every `.sqlite`/`.db` in `~/.claude`, `~/.taskfw`, iCloud Databases and `~/project-companion/data`), `schema` and `query`. A database is a path or a file name without its suffix (`memory`, `tasks`, `watch_next`); a name matching two files is refused. The file opens read-only and an authorizer refuses writes, `ATTACH`, `PRAGMA` and a second statement; encrypted files open through `mac/encdb.py`. Query rows are not written to the call log. `export_parquet` writes a plain database's tables to `<name>.<table>.parquet` beside it (owner-only, replaced on each run, encrypted files refused); it never changes the database. `memory`, `vault_map` and `hooks` wrap claude-hooks; `memory add` takes
`--links` as a JSON list and `--body-file -` for long text. `scratch` and `think`
were not ported (task:5ab623ca). `git` runs `git` directly: `add` takes explicit paths only,
`commit` takes the staged files (or only the paths listed) and refuses a message without a
`task:<id>`, and `commit` and `push` ask before running (task:fcc92c98). `kitty` drives other kitty tabs by tab id
(never title) through `kitten @`, refuses a tab running `claude`, and types `run` commands visibly at the
prompt; `run`, `interrupt` and `close` ask before running (task:f4bc132e). `notify` is the one verb that targets
a claude tab (and refuses any other): it types a single line tagged `[AUTOMATED from <sender>, not the user]` into
the prompt and submits it, reports `busy` without sending if the prompt holds unsent text (`--force` overrides), and
fails unless the prompt box emptied (one enter retry). It is how a shell side tab, which has no `SendMessage`, hands a
result to its parent session: the india-open `auction_read.sh` ends with its raw `kitten @ send-text` / `send-key enter`
lines, which become `mac kitty notify --to <claude tab id> --from "<tab name>" --body "<message>"` (task:74d04f51).

**Contract.** Results go to stdout as JSON. Failures go to stderr as
`{"error": {"code": ..., "message": ...}}`, with exit code 1, or 2 for usage
errors. List results are capped at 100 items unless `--limit` is given; a
truncated result says how many were shown out of the total. Error codes
include `usage`, `unknown_verb`, `tool_error`, `blocked` (a safety gate
refused the call) and `backend_missing`.

**Gates carry over.** `imessage send` needs a recent `contacts search` and
`mail delete` needs a recent `mail read`, exactly as with the MCP tools.
Both gates read local-mac's persisted call log, so they hold even though
each `mac` call is a separate process. `safari` verbs that act on the front
tab need `--expect-host`, so a command can't act on a tab you didn't open.

**Dates.** Date arguments take `YYYY-MM-DD`. Date-time arguments take ISO-8601
with a `T` separator (`2026-10-27T15:00:00`); a space-separated value is
rejected.

## `find_cli`

```python
find_cli(task: str = "", limit: int = 5, hops: int = 2, area: str = "") -> dict
```

The tool description is an index: the groups, each with a one-line purpose
and its areas, and no verbs. There are two ways in. A caller who knows the
area passes only `area` (empty `task`) and gets that area's commands from the
graph: id, `desc`, `usage`, `mode`, its hand-written edges (`links`) and
alias words. A group name gives the group's areas with their verb names;
browse one of them next. A caller who doesn't know the area describes the
task and gets the ranked search below. `mac cli find --area <area>` does the
same browse.

It returns `seeds`, the best BM25 matches for the task, and `neighbours`.
Each entry has the command id, `desc`, `usage` line, `mode` (read/write) and
a usage record: run count and `last_used`. The usage records come read-only
from claude-hooks' `~/.claude/tool_hints.sqlite`; set `FIND_CLI_USAGE_DB` to
override the path.

Two top-level fields say how far to trust the result. `no_match` is true
when no command scored at all, so nothing covers the task. `confidence` is
`{level, coverage, gap}` for the top seed: `coverage` is the share of the
query's informative words that seed contains, and `gap` is its lead over the
runner-up. `level` is `low` when both are small, meaning only an incidental
word matched, so check the command's `desc` before running it. Confidence is
advice and never removes a seed.

- **hops 0**: seeds only.

- **hops 1**: adds commands linked to a seed by a `feeds`, `requires` or
  `prefer_over` edge.

- **hops 2**: follows those edges once more, then adds up to 3 other commands
  from each seed's area, then up to 2 matching commands from the other areas
  in the seed's group.

**Groups.** `graph/groups.json` gathers related areas into groups:

| Group | Areas |
|---|---|
| astrology | astrology |
| communication | contacts, imessage, mail |
| development | git, kitty |
| productivity | calendar, notes, reminders, time |
| knowledge | memory, sysml, vault, vault_log, vault_map, vault_rag |
| media | music, podcasts, sound |
| markets | graph_metrics, kospi, market, stock |
| system | cli, cli_log, encdb, hooks, sqlite, storage, system, vpn |
| web | connector, curl, safari |

Every area has to be listed once, either in
a group or under `ungrouped`, so a new area can't be left out by accident. A
query word that names a group ("communication") ranks that group's matching
commands higher. Neither the boost nor the group neighbours can add a
command the rest of the query didn't match. The same boost applies to an
area the query names ("vault", "notes"), and to the optional `area` argument,
which takes an area or group name. The hint reorders seeds but never hides the
best seed without it; an unknown hint changes nothing and comes back as
`hint: {known: false, valid: [...]}`. The eval prints seed and top-1 with and
without an oracle hint.

The result is capped at 25 commands and only names commands that exist in
the graph. The `alias_of` edges add their alias words to the target's search
terms: for example, "text" helps find `imessage send`. The ranking is
deterministic, and no LLM runs inside it.

Run the server:

```bash
~/workspace/cli-graph/bin/find_cli
```

`bin/find_cli` runs the server under the repo's `.venv` with no `uv sync`
step (like `bin/mac`), so a lock or network failure cannot leave a session
without the tool. Set the MCP config's `command` to that path with no args;
run `uv sync` once after a checkout. The server re-reads the graph and edges
when their files change and keeps the last good ones if a file is half
written. A failure comes back as `{"error": {code, message}}`. With the
server down, `mac cli find "<task>"` gives the same result.

## Setup and tests

The repo needs Python 3.12 and [uv](https://docs.astral.sh/uv/). local-mac is
a path dependency (`../claude_for_mac_local`), so check it out next to this
repo.

```bash
uv sync
uv run python -m unittest discover -s tests   # whole suite
FIND_CLI_EVAL=1 uv run python -m unittest tests.test_eval_fixture  # eval gates; off by default, new verbs are always scored
uv run python tests/eval_find_cli.py          # find_cli hit-rate eval (90% subgraph + 90% seed + confident-wrong ceiling)
uv run python -m graph.generate --check       # graph drift check
```

The eval gates the tuning set, `tests/eval_phrases.json`, on its subgraph
and seed hit rates. It then prints `tests/eval_heldout.json` on its own:
real queries from the claude-hooks `find_cli_queries` log, checked by hand
for personal data before they're copied in. That set is never used for
tuning, and its seed hit rate is gated by `HELDOUT_SEED_THRESHOLD` (0.8,
set before any tuning; it only goes up). A phrase with `expect: []` means no
command fits, and it counts as correct only when `find_cli` returns no seeds.
The eval also reports how often `low` confidence falls on top-1 hits, top-1
misses and negatives, so the level is measured rather than assumed. It
names each confident wrong answer: a phrase answered at `high` confidence
with no expected command among the seeds (for a negative, any seed). The
tuning set fails the eval when their count passes
`CONFIDENT_WRONG_CEILING` (3 today); the ceiling only goes down. The
held-out set lists them but only its seed rate is gated.

`tests/pick_from_index.py` is a separate experiment, not a gate: it puts the
whole command index (or area-then-command) in front of a model and scores the
model's picks against the ranker on the same phrases. On the tuning and held-out phrases together (77) the
caller picked the right top-1 for 66/77 (full index) and 67/77 (areas first),
against 48/77 for the ranker. Picks are stored in `tests/picks_full.json` and
`tests/picks_areas.json` for replay with `--score`.

Growing the held-out set from real use is a loop, run from claude-hooks:

1. **Export.** `uv run python -m src.tools.find_cli_log --export --exclude
   <cli-graph>/tests/eval_phrases.json --exclude
   <cli-graph>/tests/eval_heldout.json` prints, as JSON on stdout, logged
   queries in neither fixture (text, draft `expect`, outcome, chosen
   command). It writes nothing into this repo. It is empty until a new query
   is logged.
2. **Review.** By hand: scrub personal data from the text (this repo is
   public), fix `expect` (a `miss` or `unused` row is only a guess; `[]`
   means no command fits), and drop the `id`, `outcome` and `chosen` keys.
3. **Add.** Append the rows to `tests/eval_heldout.json` and run the eval.
   Never change the ranker, aliases or keywords to make a held-out phrase
   pass; if one fails, that is the signal. Raise `HELDOUT_SEED_THRESHOLD`
   only when the set has grown enough to support it.

Run everything through `uv run`. Plain `python3` lacks pydantic, so the
test modules fail to import. Only `tests/test_parity_hooks.py` has a live
MCP counterpart (claude-hooks). The local-mac, astrology, wyckoff and sysml
servers are CLI-only, so their tests stub the backend and start no server.

Environment overrides:

| Variable | Effect |
|---|---|
| `MAC_PYTHON` | Interpreter `bin/mac` uses instead of `.venv/bin/python`. |
| `MAC_MCP_SRC` | local-mac source tree (default `~/workspace/claude_for_mac_local/src`). |
| `FIND_CLI_USAGE_DB` | Usage-count database `find_cli` reads. |

## Keeping things in sync

Most of the repo is generated. When something changes, rerun its generator.
Each has a test that fails while its output is out of date.

| When this changes | Run | Guarded by |
|---|---|---|
| A local-mac handler signature | `~/workspace/claude_for_mac_local/.venv/bin/python tools/gen_groups.py` | `tests/test_simple_groups.py`, `tests/test_mail_imessage.py` |
| A proxied server's tools (`astrology`, `wyckoff` (verbs under `mac stock`), `sysml`) | `uv run python tools/gen_mcp_groups.py` | `tests/test_mcp_proxy.py` (translation only; no live tool-list check) |
| Any verb added or removed | `uv run python -m graph.generate` | `tests/test_drift.py` |
| Any verb added or removed | `uv run python tools/gen_permissions.py` | `tests/test_permissions.py` |
| Hand-written edges | edit `graph/edges.json` | `graph/validate_edges.py`, `tests/test_edges.py` |
| A wording gap (a phrase the desc lacks) | add words to `graph/tags.json`, then `uv run python tests/eval_find_cli.py` against `--no-tags` | `uv run python -m graph.tags`, `tests/test_tags.py` |
| An area added, or its group changed | edit `graph/groups.json`, then `uv run python -m graph.generate` | `tests/test_groups.py`, `tests/test_drift.py` |
| A group added or renamed | add its words to `graph/domains.json` | `uv run python -m graph.domains`, `tests/test_domains.py` |

`gen_permissions.py` writes one `Bash(mac <area> <verb> *)` rule per command
into `~/.claude/settings.json`. Outbound or destructive verbs listed in its
hand-reviewed `ASK` table get an `ask` rule; every other verb gets `allow`.

## Cutover and rollback

Two cutovers have turned MCP servers off, each with its own backup file:

| Cutover | Servers turned off | Date | Backup |
|---|---|---|---|
| `9839b040` (default) | local-mac, astrology, wyckoff-analyzer, sysml-mcp | 2026-10-27 | `~/.claude/cutover-9839b040-backup.json` (4 servers, 99 allow rules) |
| `299daf58` | claude-hooks | 2026-10-31 | `~/.claude/cutover-299daf58-backup.json` (1 server, 16 allow rules) |

A fresh session now loads only taskfw and `find_cli`: 38 tools instead of 245
(stdio servers only; hosted connectors and claude-in-chrome are unchanged).
claude-hooks' capabilities are reached as `mac memory`, `mac vault_map`
and `mac hooks`. local-mac is still loaded
inside `claude_for_mac_local`, through that repo's `.mcp.json`.

```bash
uv run python tools/cutover.py status [299daf58]    # exit 0 when cut over
uv run python tools/cutover.py rollback [299daf58]  # turn the old servers back on
uv run python tools/cutover.py apply [299daf58]     # turn them off again
uv run python tools/cutover.py count                # tools each configured server lists
```

Omit the name to act on the first cutover; pass `299daf58` for claude-hooks.
`apply` saves the cutover's server definitions and their `mcp__<server>__*`
allow rules to its backup file, then removes them with
`claude mcp remove -s user` and from `~/.claude/settings.json`. `rollback`
restores both from that file, and only that cutover's servers. The `mac`
permission rules are not touched. Start a new session after either step, so
the tool list reloads.

## Status

This work is tracked under taskfw epic `9839b040`.
[`epic-9839b040-status.md`](epic-9839b040-status.md) is a snapshot from
2026-10-27; for the live state, run `tasks__list(parent="9839b040")`. The
migrated MCP servers are off (task:8cd14cfe, task:299daf58); only taskfw and
`find_cli` stay as MCP servers.
