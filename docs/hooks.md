# Hooks

The plugin ships two hook maps over the same Python files. They differ only in the plugin-root environment variable, so a change to one must be mirrored in the other.

| Runtime | File | Variable | Discovery |
|---|---|---|---|
| Codex | `plugins/llm-wiki/hooks/hooks.json` | `${PLUGIN_ROOT}` | default location; commands no-op when `${PLUGIN_ROOT}` is unset |
| Claude Code | `plugins/llm-wiki/hooks/claude-hooks.json` | `${CLAUDE_PLUGIN_ROOT}` | named by the `hooks` field of `.claude-plugin/plugin.json` |

Claude Code loads the manifest `hooks` map in addition to the default `hooks/hooks.json`, not instead of it. The Codex map therefore guards each command and exits 0 when `${PLUGIN_ROOT}` is unset, so under Claude Code only `claude-hooks.json` runs.

## SessionStart

The command receives the hook payload on standard input. It searches the current directory and its parents for `knowledge/SCHEMA.md`. When present, it returns `hookSpecificOutput.additionalContext` with the schema path and the core source immutability rule. It also lists every wiki in the MCP registry (`LLM_WIKI_REGISTRY`, default `~/.config/llm-wiki/wikis.json`) with its name, description, `repository`, and `local_path`, marking unavailable roots (it does not guess a current project), so agents can consult other wikis with `wiki=<name>`. The catalog is injected even outside wiki projects; an unreadable registry is skipped. Both runtimes use the same payload and response shape.

## Stop

The command locates the same wiki and invokes the bundled validator with `--json`. It returns `continue: true` in all cases. Validation problems are surfaced in `systemMessage`, so the hook is advisory and cannot create a continuation loop.

`stop_validate.py` resolves the plugin root from `PLUGIN_ROOT`, then `CLAUDE_PLUGIN_ROOT`, then the script's own location, so it works under either runtime and when run directly.

## UserPromptSubmit

`hooks/recall.py` starts with the system `python3`. With a remote server
configured (`server.json` or `LLM_WIKI_SERVER_URL`/`_TOKEN`) it only posts the
prompt to the server's `/api/recall`; locally it re-runs itself in the plugin's
uv environment because the search needs `sqlite-vec`. Either way it searches every registered wiki with `wiki_find`'s logic (canonical pages, one
query embedding, wikis searched in parallel) and decides whether related pages
exist. Modes come from `LLM_WIKI_RECALL`, else `~/.config/llm-wiki/recall.json`
(`{"mode": "shadow", "threshold": 0.5, "max_items": 4}`):

- `off` (default): exits without reading the prompt.
- `shadow`: records the decision, injects nothing.
- `on`: also adds up to `max_items` page pointers (wiki, path, title,
  description, dates; no page bodies, at most 900 characters) as
  `additionalContext`, framed as routing hints rather than instructions.

Every decision is collected locally in `<XDG_STATE_HOME>/llm-wiki/recall.sqlite3`
(`recall_events`): time, client, chat and turn IDs, cwd, mode, decision
(`inject`, `abstain`, `skip`, `timeout`, `error`) and reason, top score,
threshold, candidates, injected paths, duration, and the prompt text. The data
is used to analyse and improve recall (threshold tuning, misses). Prompts under
12 characters or starting with `/` or `<` are recorded as `skip` without a
search, as are scheduled-run prompts starting with `Automation:` (reason
`automation`) and prompts over 4,000 characters such as generated task
instructions (reason `long`), so they do not skew threshold tuning. Without a semantic score (embedding endpoint down) it abstains. The
search has a 2-second budget; past it the hook records `timeout` and exits.
Any failure exits silently and never blocks the prompt.

## PostToolUse

Each runtime registers exactly one usage handler, matched only to the six Wiki
MCP tools. It links the returned audit event to chat/turn/tool-call identifiers
in the local audit database without counting another MCP call. Purpose remains
declared on each MCP call. The usage handler does not observe turn
completion, subagents, interruptions, session end, or answer citations. It cannot
measure all questions or a total-question usage rate. Existing historical
observations are preserved. See the [usage hook reference](../plugins/llm-wiki/skills/llm-wiki/references/hooks.md).

## Trust

Both runtimes require review when a non-managed hook is installed or changed. Use `/hooks` in a new session to inspect the exact commands. All four commands run local Python files under the plugin root and do not modify the wiki. Only the recall hook makes a network call, to the configured local embedding endpoint.

## Why not auto-ingest

Hook events are too broad for deciding whether a prompt, file, or tool result is durable knowledge. Automatic ingestion would mix low-value chat with evidence and could silently change canonical pages. Ingest remains an explicit skill workflow.
