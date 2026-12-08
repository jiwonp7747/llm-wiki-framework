# Remote server mode


Run one LLM Wiki MCP server on a server and let every client machine use it over HTTP, instead of each Claude Code or Codex session starting its own stdio server. Client machines keep only the agent runtimes and, optionally, the embedding model.

## Why

A stdio MCP server is one process per session. With many long-lived sessions, those processes (and the per-prompt recall hook that loads the search stack) dominate client memory, while the wiki data itself is small: a few thousand chunks of 1024-dimension vectors are tens of megabytes on disk. One shared server costs one process.

## Shape

```text
client machine                                    server
  agent sessions ──MCP over streamable HTTP──▶  server.py --transport streamable-http
  recall / session-start / usage hooks ─REST──▶   ├ wiki checkouts (synced from Git)
  embedding endpoint ◀── embeddings ─────────────   ├ audit DBs, vectors.sqlite3, recall.sqlite3
                                                   └ vector_index.py after each sync
```

Wiki edits still happen in working checkouts and reach the server through Git. The server is read-only.

## Server

```bash
LLM_WIKI_HTTP_TOKEN=<at least 16 characters> \
  uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/server.py \
  --transport streamable-http --host 0.0.0.0 --port 8765
```

| Path | Method | Purpose |
|---|---|---|
| `/mcp` | MCP | All wiki tools, stateless JSON responses |
| `/healthz` | GET | Liveness; the only path without a token |
| `/api/catalog` | GET | Registered wikis with description, `repository`, `local_path`, availability |
| `/api/find` | POST | `wiki_find` for hooks and evaluation: `{query, wikis?, limit?, scope?, sections?, excerpt_chars?, usage_purpose?, ...}` |
| `/api/recall` | POST | The recall hook's decision, recorded in the server's `recall.sqlite3`: `{client, payload}` |
| `/api/usage-correlation` | POST | Links an MCP audit event to chat and turn identifiers: `{client, payload}` with one audit wrapper |
| `/api/sync` | POST, GET | POST asks the deployment's sync process to fetch now (202); GET reports the last request and sync time |

- Every path except `/healthz` requires `Authorization: Bearer <token>`. The server refuses to start in HTTP mode without a token. DNS-rebinding host checks are off because the token, not the Host header, guards the server; still expose the port only on a private network.
- Configuration is the same as local mode: the registry (`LLM_WIKI_REGISTRY`), `embedding.json`, and `recall.json` under `XDG_CONFIG_HOME`; state under `XDG_STATE_HOME`. In the registry, `root` is the server's checkout; `repository` and `local_path` are location hints shown to agents.
- Refresh indexes after each sync with `mcp/vector_index.py --all-registered`. When the sync tool already guarantees fresh checkouts, add `--no-remote-check`. Only pages whose content hash changed are re-embedded.

## Sync contract

The server never holds Git credentials. A deployment runs its own sync process and shares two files with the server through the data volume:

| Variable (server) | Written by | Meaning |
|---|---|---|
| `LLM_WIKI_SYNC_TRIGGER` | server on `POST /api/sync` | Timestamp of the latest sync request. The sync process watches it and fetches immediately instead of waiting for its next cycle. Unset: the endpoint returns 501. |
| `LLM_WIKI_SYNC_STATUS` | sync process | Time of the last completed sync, reported by `GET /api/sync`. |

A sync that moves a checkout should signal the indexer (for example by touching a marker file) so changed pages are re-embedded right away; a sync that changes nothing should not re-run the indexer. Call `POST /api/sync` after pushing wiki changes when the next query must see them.
- The image (`plugins/llm-wiki/Dockerfile`) runs as a non-root user with `/data` for state and configuration.

## Clients

1. Point the agents' MCP configuration at `http://<server>:<port>/mcp` with the header `Authorization: Bearer <token>`, and disable the local stdio wiki server.
2. Tell the hooks where the server is, in `$XDG_CONFIG_HOME/llm-wiki/server.json` (mode 0600) or `LLM_WIKI_SERVER_URL` / `LLM_WIKI_SERVER_TOKEN`:

   ```json
   {"url": "http://<server>:<port>", "token": "<token>"}
   ```

   With this file the hooks use only the Python standard library: session start reads `/api/catalog`, recall posts the prompt to `/api/recall`, and usage correlation posts identifiers plus the single MCP audit wrapper (never tool output) to `/api/usage-correlation`. Any failure or timeout is silent; the prompt is never blocked.
3. Start a fresh session and confirm `wiki_info` reports the server's root, a recall record appears on the server, and no local wiki MCP process starts.

To roll back, restore the stdio MCP configuration and remove `server.json`.

## Evaluate

`mcp/eval_find.py` reads a JSON Lines question set kept with the wiki it tests and reports hit@1, hit@5, MRR, and latency. Run it locally and with `--remote` against the server; both should rank the same pages.

```json
{"id": "q01", "question": "...", "answers": [{"wiki": "<name>", "path": "wiki/..."}], "tags": ["ko"]}
```

## Limits

- The server depends on the embedding endpoint for query embeddings; when it is unreachable, `wiki_find` falls back to keyword terms and recall abstains.
- Wiki changes appear after the next sync, so an edit is not searchable immediately.
- `/api/recall` stores prompts on the server, as local recall does on the client.
