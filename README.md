# LLM Wiki

An installable plugin for building persistent, source-backed Markdown knowledge bases. It installs into both Codex and Claude Code from the same repository.

LLM Wiki turns source material into a maintained, interlinked wiki instead of rediscovering the same knowledge from raw files for every question. The plugin packages a reusable skill, standard-library Python helpers, safe lifecycle hooks, and a Git-backed marketplace entry. A read-only stdio MCP server adds typed wiki navigation, optional semantic search across registered wikis, and local access accounting.

Both runtimes read `plugins/llm-wiki/` but different manifests, so neither install affects the other:

| | Codex | Claude Code |
|---|---|---|
| marketplace manifest | `.agents/plugins/marketplace.json` | `.claude-plugin/marketplace.json` |
| plugin manifest | `plugins/llm-wiki/.codex-plugin/plugin.json` | `plugins/llm-wiki/.claude-plugin/plugin.json` |
| hook map | `hooks/hooks.json` (`${PLUGIN_ROOT}`) | `hooks/claude-hooks.json` (`${CLAUDE_PLUGIN_ROOT}`) |

The skill, references, scripts, assets, and hook Python are shared verbatim.

[한국어 안내](docs/README.ko.md)

## Try a source-backed answer

From a clone of this repository, with Python 3.10+ and [uv](https://docs.astral.sh/uv/):

```sh
uv run --frozen --project plugins/llm-wiki python examples/trace_answer.py
```

The demo creates a temporary wiki from a synthetic library policy, then uses the
actual local MCP server to find the policy summary and verify the answer against
the original source. No LLM account, API key, embeddings, or existing wiki is
needed. The summary is an explicit example, not model-generated output.

Expected: **14 calendar days**, with the wiki page and source path printed below it.

## Core model

| Layer | Purpose | Owner |
|---|---|---|
| `sources/` | Immutable evidence with provenance and SHA-256 | Intake script and user |
| `wiki/` | Current summaries, concepts, components, decisions, guides, and questions | LLM with user direction |
| `system/` | Manifest events, operation log, and lint reports | Deterministic scripts |
| `llm-wiki` skill | Ingest, query, maintenance, and approval workflow | Plugin |

The plugin is separate from the knowledge it manages. Upgrading the plugin never replaces a project's `knowledge/` directory.

## Included

- `llm-wiki` skill with initialize, ingest, query, lint, and logging workflows.
- Python scripts for initialization, source registration, source lifecycle events, index generation, structural validation, and operation logging.
- A project template with `AGENTS.md`, `SCHEMA.md`, wiki folders, and system metadata.
- `SessionStart` context injection when an initialized wiki is present, plus the registered wiki catalog (names and descriptions) when an MCP registry exists.
- Non-blocking `Stop` validation that reports structural problems without editing files.
- A repo marketplace for installation from GitHub.
- Read-only MCP tools for info, listing, exact search, text reading, source resolution and usage reports. The plugin does not start the MCP server; connect it once as a local stdio server or a shared remote server (see [Connect the MCP server](#connect-the-mcp-server)).
- Optional remote server mode: one MCP server over streamable HTTP with a Bearer token serves every client, and the hooks switch to standard-library HTTP calls ([remote server mode](docs/remote-server.md)).
- Optional semantic search: `wiki_find` ranks pages by meaning across registered wikis from per-wiki sqlite-vec indexes, built and refreshed by `mcp/vector_index.py` against any OpenAI-compatible embedding endpoint.
- Per-call usage purpose, execution origin, and agent role, with a local dashboard for separate usage views.
- One local `PostToolUse` observation hook that correlates Wiki MCP events with chat and tool-call identifiers.
- An opt-in `UserPromptSubmit` recall hook (`off`/`shadow`/`on`) that finds related canonical pages across registered wikis and collects each decision, including the prompt, locally for analysis.
- `sync_wiki.py`, which keeps a wiki checkout level with its remote (fast-forward, rebase, push; never force) and hands overlapping edits to the agent to resolve under the skill's conflict rules.
- Unit tests and GitHub Actions validation.

## Install in Codex

```bash
codex plugin marketplace add jiwonp7747/llm-wiki-framework
codex plugin add llm-wiki@llm-wiki
```

From a local clone:

```bash
git clone https://github.com/jiwonp7747/llm-wiki-framework.git
cd llm-wiki-framework
codex plugin marketplace add "$PWD"
codex plugin add llm-wiki@llm-wiki
```

Start a new Codex task after installation so the bundled skill and hooks are loaded. Open `/hooks` and review the current plugin hook definitions before trusting them. Installing or enabling a plugin does not trust new or changed hooks. See the [official OpenAI Hooks documentation](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks).

## Install in Claude Code

```bash
claude plugin marketplace add jiwonp7747/llm-wiki-framework
claude plugin install llm-wiki@llm-wiki
```

From a local clone, pass an absolute path or one starting with `./`. A bare `.` is rejected.

```bash
git clone https://github.com/jiwonp7747/llm-wiki-framework.git
claude plugin marketplace add "$PWD/llm-wiki-framework"
claude plugin install llm-wiki@llm-wiki
```

`/plugin` does the same thing in an interactive session. Start a new session afterwards, then confirm with:

```bash
claude plugin details llm-wiki@llm-wiki
```

To upgrade an existing installation, update its marketplace source and use the normal plugin commands:

```bash
# Refresh Git-backed Codex marketplaces; local marketplaces read their clone.
codex plugin marketplace upgrade llm-wiki
codex plugin add llm-wiki@llm-wiki
claude plugin update llm-wiki@llm-wiki
```

For a local marketplace, update the original clone while preserving its local changes before running the install/update command. Start a new session afterwards and review changed hooks. Keep global MCP commands on a stable installation path, and let the plugin manager populate its cache. See [MCP startup and verification](plugins/llm-wiki/skills/llm-wiki/references/mcp.md#startup).

Validate the manifests before publishing a change:

```bash
claude plugin validate --strict .
claude plugin validate --strict plugins/llm-wiki
```

## Connect the MCP server

The plugin installs the skill and hooks but does not register an MCP server, so sessions do not each start a copy. Connect one:

```bash
# local stdio
claude mcp add -s user llm-wiki -- uv run --frozen --project /path/to/llm-wiki/plugins/llm-wiki \
  python /path/to/llm-wiki/plugins/llm-wiki/mcp/server.py --root /path/to/knowledge
codex mcp add llm-wiki -- uv run --frozen --project /path/to/llm-wiki/plugins/llm-wiki \
  python /path/to/llm-wiki/plugins/llm-wiki/mcp/server.py --root /path/to/knowledge

# a shared remote server (docs/remote-server.md)
claude mcp add -s user --transport http llm-wiki http://<server>:<port>/mcp --header "Authorization: Bearer <token>"
```

For Codex with a remote server, add `url` and `http_headers = { Authorization = "Bearer <token>" }` under `[mcp_servers.llm-wiki]` in `~/.codex/config.toml`. Upgrading from 0.3.x removes the plugin's bundled server; add one of the connections above.

## Use

Invoke the skill explicitly or describe a matching task. Codex uses `$llm-wiki`; Claude Code uses `/llm-wiki`.

```text
Use $llm-wiki to initialize a knowledge base in this repository.
Use $llm-wiki to ingest architecture.pdf.
Use $llm-wiki to answer how authentication works and cite wiki sources.
Use $llm-wiki to lint the wiki and report contradictions.
```

Initialization creates:

```text
knowledge/
├── AGENTS.md
├── SCHEMA.md
├── sources/
├── wiki/
│   ├── index.md
│   ├── overview.md
│   ├── concepts/
│   ├── components/
│   ├── decisions/
│   ├── guides/
│   ├── questions/
│   └── source-notes/
└── system/
    ├── manifest.jsonl
    ├── log.md
    └── lint-reports/
```

## Record why the wiki was used

Every MCP tool except `wiki_catalog` accepts optional `usage_purpose`, `execution_origin`, and `agent_role` arguments. Declare them on each call, alongside a consistent `task_id`:

```json
{
  "path": "wiki/overview.md",
  "task_id": "answer-authentication-question",
  "usage_purpose": "knowledge_lookup",
  "execution_origin": "interactive",
  "agent_role": "root"
}
```

Use `knowledge_lookup` to answer a question or inform a decision, `maintenance` to maintain the wiki, and `diagnostic` to inspect tool behavior or accounting. Omitted values remain `unknown` unless the server has an explicit default. Purpose is declared per event; a task name does not determine it. A scheduled answer lookup can therefore be `knowledge_lookup` with origin `automation`.

The dashboard opens with the `knowledge_lookup` view and provides purpose, origin, role, and classification-source filters. Existing records migrate to `unknown`; the upgrade does not guess their intent. [Accounting details and filter examples](plugins/llm-wiki/skills/llm-wiki/references/mcp.md#accounting)

To correlate Wiki MCP calls from projects outside the wiki, configure the usage hook with an absolute wiki root in `$XDG_CONFIG_HOME/llm-wiki/usage.json` (default `~/.config/llm-wiki/usage.json`):

```json
{"root":"/absolute/path/to/knowledge"}
```

The hook also accepts `LLM_WIKI_ROOT` or a `--root` argument. The MCP server must point at that same wiki. The bundled map has four handlers: startup context, prompt recall, stop validation, and Wiki-only `PostToolUse` correlation. Usage observations store allowlisted identifiers locally and correlate exact MCP audit IDs instead of counting a second tool call; they do not read transcripts or retain prompts and answers. The recall hook (off by default) keeps its own local `recall.sqlite3`, which does store prompts for recall analysis. Collection starts only when the runtime loads and permits the hooks; confirm a fresh-session event before reporting it as active. [Hook configuration and limits](plugins/llm-wiki/skills/llm-wiki/references/hooks.md)

## Semantic search (optional)

`wiki_find(query, wikis=None, limit=5, scope="canonical", sections=3, excerpt_chars=800)` finds pages by meaning, so a question does not have to repeat the page's wording. It embeds the question once, searches every registered wiki (or the ones named in `wikis`), and returns pages with their best section, line range, excerpt, score, and newest freshness stamp, plus up to `sections` best-matching sections per page with longer excerpts (within a 24,000-character response budget). When the question names or clearly implies particular wikis, pass their `wiki_catalog` names in `wikis`; otherwise omit it, and retry without it if a filtered search returns nothing or nothing about the question. Read the hits with `wiki_read` before relying on them. Exact strings, identifiers, and regular expressions still belong to `wiki_search`.

1. Run an embedding server with an OpenAI-compatible `/embeddings` endpoint (for example LM Studio or Ollama) and describe it in `~/.config/llm-wiki/embedding.json`:

   ```json
   {"url": "http://localhost:1234/v1", "model": "bge-m3-ko", "dim": 1024, "timeout_s": 30}
   ```

   `LLM_WIKI_EMBED_URL`, `LLM_WIKI_EMBED_MODEL`, and `LLM_WIKI_EMBED_DIM` override the file. If the endpoint requires a token (for example LM Studio with authentication enabled), set `LLM_WIKI_EMBED_API_KEY` (or `api_key` in the file); it is sent as `Authorization: Bearer`.

2. Build the indexes, then rerun the same command after wiki changes; only pages whose SHA-256 changed are re-embedded:

   ```bash
   uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/vector_index.py --all-registered   # or --root ./knowledge
   ```

   Each wiki in a Git checkout is fetched first. A checkout behind its remote, or one whose remote cannot be checked, is skipped and reported; the script never pulls. `--full` rebuilds an index, which is needed after changing the model or dimension.

- Indexes (`vectors.sqlite3`) live next to the audit database under `$XDG_STATE_HOME/llm-wiki/<root hash>/`, outside the wiki and Git. Deleting one loses nothing a rebuild cannot recreate.
- Pages are chunked by `##`/`###` section; short sections merge, long blocks split by line and sentence, and chunks in one section overlap only in the embedded text. Scores combine cosine similarity with a small keyword-coverage term; `archived` pages are excluded.
- When the endpoint is down, `wiki_find` falls back to keyword terms and says so. Wiki text is sent only to the embedding endpoint you configure.
- The MCP environment adds `sqlite-vec`; the skill's helper scripts stay dependency-free.

Contract, accounting, and limits: [Semantic search](plugins/llm-wiki/skills/llm-wiki/references/mcp.md#semantic-search-wiki_find).

## Python helpers

The skill normally invokes these scripts. During plugin development they can also be run directly:

```bash
SKILL=plugins/llm-wiki/skills/llm-wiki

python3 "$SKILL/scripts/init_wiki.py" --root ./knowledge
python3 "$SKILL/scripts/intake_source.py" ./document.pdf --root ./knowledge
python3 "$SKILL/scripts/intake_source.py" \
  --text "The user says the internal system uses Oracle 11g." \
  --kind user-note --author user --root ./knowledge
python3 "$SKILL/scripts/record_source_status.py" SOURCE_ID ingested --root ./knowledge
python3 "$SKILL/scripts/build_index.py" --root ./knowledge
python3 "$SKILL/scripts/validate_wiki.py" --root ./knowledge
python3 "$SKILL/scripts/append_log.py" query "Compared persistence designs" --root ./knowledge
```

All helpers use the Python standard library. They do not call a model, access the network, commit changes, or delete wiki content. The semantic index builder (`mcp/vector_index.py`) is separate: it runs in the MCP environment and calls the configured embedding endpoint.

## Trust and safety

- Registered source bytes are checked against their captured SHA-256.
- User notes are recorded as attributed, unverified evidence.
- Questions are not promoted to factual sources.
- Contradiction resolution, deletion, merges, and archival require human review.
- Hooks are advisory, local, and non-blocking.
- No prompt or transcript content is uploaded. With semantic search configured, page text and queries go only to the embedding endpoint you choose.
- Git remains the review and rollback layer.

See [Architecture](docs/architecture.md), [Workflows](docs/workflows.md), [Schema](docs/schema.md), and [Hooks](docs/hooks.md).

## Development

```bash
python3 -m unittest discover -s tests -v
python3 ~/.codex/skills/.system/skill-creator/scripts/quick_validate.py \
  plugins/llm-wiki/skills/llm-wiki
python3 ~/.codex/skills/.system/plugin-creator/scripts/validate_plugin.py \
  plugins/llm-wiki
```

## Status

Wiki storage remains local Markdown and Git. The optional MCP server provides consistent read tools across Codex and Claude Code and records MCP usage separately from wiki content. It requires `uv` and Python 3.10+. See [MCP setup, limits and accounting](plugins/llm-wiki/skills/llm-wiki/references/mcp.md). Shell fallback reads are not counted.

## License

MIT

## MCP development checks

```bash
uv sync --frozen --project plugins/llm-wiki
uv run --frozen --project plugins/llm-wiki python -m unittest discover -s tests -v
```

The test suite includes an actual stdio initialize/list/call exchange. For manual use, [examples/mcp_query.py](examples/mcp_query.py) accepts JSON tool calls on stdin and prints MCP results. Pass `[]` to list tools. The existing standard-library-only tests can still run without the MCP environment; MCP tests are explicitly skipped there, so that run alone is not MCP verification.

## Web dashboard

The plugin also serves a read-only HTTP dashboard built with Blueprint.js. It shows
MCP tool counts, declared purposes, execution origins, agent roles, timing and scan
metrics, a filterable event timeline, the wiki index, and canonical pages with source
previews. Its default purpose is `knowledge_lookup`; select all purposes to include
maintenance, diagnostics, and historical `unknown` records. Web browsing does not
add MCP usage events.

```bash
uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/dashboard.py --root /absolute/path/to/knowledge
```

Open `http://127.0.0.1:8766`. Built assets ship with the plugin; Node.js is only
needed when changing the frontend. See [dashboard operation and API](docs/dashboard.md).
