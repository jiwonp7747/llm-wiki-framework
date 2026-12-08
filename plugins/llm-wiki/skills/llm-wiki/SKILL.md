---
name: llm-wiki
description: Initialize and maintain a persistent, source-backed Markdown wiki using immutable sources, LLM-authored knowledge pages, and append-only operational metadata. Use when the user needs to create an LLM wiki, ingest a document or user note, update linked concepts and components, answer from the wiki, rebuild its index, record an operation, or lint the knowledge base for schema, link, provenance, contradiction, staleness, and orphan issues.
---

# LLM Wiki

## Overview

Maintain a project-local `knowledge/` directory as a compounding knowledge base. Keep raw evidence immutable, let the LLM own synthesized wiki pages, and use deterministic scripts for bookkeeping and structural checks.

## Locate the wiki

Use `<git-root>/knowledge` when a Git root exists; otherwise use `<cwd>/knowledge`. When the directory exists, read `knowledge/SCHEMA.md` before editing it.

## Select the workflow

- **Initialize**: Run `scripts/init_wiki.py`, inspect the generated schema, then validate.
- **Ingest**: Run `scripts/intake_source.py` first. Read the new source and existing `wiki/index.md`; update the source note and all affected canonical pages; rebuild the index; record the source as ingested; validate.
- **Query**: Prefer the read-only `wiki_catalog`, `wiki_info`, `wiki_list`, `wiki_search`, `wiki_read`, and `wiki_sources` MCP tools when available. Read `references/mcp.md` for paging, source access, and usage accounting. Keep a consistent `task_id` and declare `usage_purpose` on every call: `knowledge_lookup` for answering or decision support, `maintenance` for wiki upkeep, or `diagnostic` for tool checks. Declare `execution_origin` (`interactive`, `automation`, or `background`) and `agent_role` (`root` or `subagent`) independently when known. Use `unknown` when the context is unclear; never infer purpose from a task name. Pass `wiki=<name>` from `wiki_catalog` to query a wiki other than the working-directory one. For a natural-language question, start with `wiki_find` (semantic search across all registered wikis; pass `wikis` when the question names or clearly implies specific wikis, and retry without it if that returns nothing or nothing about the question), then `wiki_read` the hits; use `wiki_search` for exact strings and identifiers. Route through `wiki/overview.md` and the relevant MOC rather than the full `wiki/index.md`, verify claims against source notes or immutable originals, answer with page/source references, and save durable synthesis only when requested or clearly useful. Shell fallback reads are not MCP usage.
- **Lint**: Run `scripts/validate_wiki.py` and `scripts/build_index.py --check` first, then inspect semantic contradictions, stale claims, duplicate concepts, missing cross-links, and coverage gaps. Validation also checks optional `tags` against `tags.json` when the wiki defines one. Run `scripts/freshness_lint.py` to report present-state claims without a `(기준 YYYY-MM-DD)` stamp and aged stamps.
- **Log**: Use `scripts/append_log.py` for query, lint, and maintenance events. Intake and source-status scripts log automatically.

Read [references/workflows.md](references/workflows.md) before ingesting or linting. Read [references/schema.md](references/schema.md) when creating or changing page metadata. Read [references/architecture.md](references/architecture.md) when initializing or adapting the directory model. Read [references/hooks.md](references/hooks.md) when changing plugin hooks.

Use the purpose of each individual call when a task combines answering, maintenance, and diagnostics. `wiki_usage` takes `filter_purpose`, `filter_execution_origin`, and `filter_agent_role` to select stored events; its own `usage_purpose`, `execution_origin`, and `agent_role` label the report call. Hooks can add runtime correlation after trust and fresh-session verification, but do not prove understanding or answer usefulness.

## Preserve trust boundaries

- Never modify files under `knowledge/sources/` after registration. Register a replacement as a new source.
- Treat user notes as attributed, unverified evidence unless another source verifies them.
- Do not treat a question as a factual source; store open questions under `wiki/questions/`.
- Never silently resolve contradictions, delete pages, or archive canonical knowledge. Explain the evidence and request approval.
- Prefer updating one canonical page over copying the same claim into multiple pages.
- Cite source IDs in frontmatter and keep claim-level provenance in page bodies when practical.
- Keep `system/manifest.jsonl` and `system/log.md` append-only.

## Use deterministic helpers

Run scripts with the current Python 3 interpreter; they use only the standard library.

```bash
python3 scripts/init_wiki.py --root knowledge
python3 scripts/intake_source.py path/to/document.pdf --root knowledge
python3 scripts/intake_source.py --text "User-provided note" --kind user-note --root knowledge
python3 scripts/record_source_status.py SRC_ID ingested --root knowledge
python3 scripts/build_index.py --root knowledge
python3 scripts/validate_wiki.py --root knowledge
python3 scripts/freshness_lint.py --root knowledge
python3 scripts/append_log.py query "Compared two designs" --root knowledge
python3 scripts/sync_wiki.py --apply --root knowledge
```

Resolve script paths relative to this `SKILL.md`, not the user's working directory. Do not reimplement their deterministic behavior in ad hoc shell commands.

## Synchronize with the remote

The remote is the shared copy; keep the local checkout level with it so conflicts stay small.

- Before mutating a wiki in a Git checkout, run `scripts/sync_wiki.py --apply`. It fast-forwards when behind, rebases local commits onto the remote when diverged, and pushes when ahead. It never force-pushes, resets, or commits uncommitted work.
- After each validated mutation, commit only the wiki files you changed and run it again so the change reaches the remote immediately. Do not batch unpushed wiki commits.
- A detached checkout (`state: detached`) is a read copy advanced by its own refresh tool; never commit or push from it.
- Exit 3 means the remote and local edits overlap. Because this is an LLM wiki, resolve it rather than skipping it:
  1. Re-run with `--apply --keep-conflicts` to leave the rebase in progress, then read both sides of each conflicted file.
  2. Treat the remote side as the baseline and re-apply the local intent on top. Never drop a remote claim, source ID, or link.
  3. For `system/log.md` and `system/manifest.jsonl`, keep every line from both sides in time order; they stay append-only.
  4. For `wiki/index.md`, take either side and regenerate it with `scripts/build_index.py`.
  5. When both sides state different facts, keep both with their sources and dates and record the contradiction in `wiki/questions/`; do not pick a winner silently.
  6. Never edit `knowledge/sources/` content; a conflict there means the same source ID was registered twice, so stop and report it.
  7. Validate, `git add` the resolved files, `git rebase --continue`, then run `sync_wiki.py --apply` again to push.
  8. If you cannot resolve with confidence, run `git rebase --abort`; the remote stays untouched. Report the files and both sides.
- `state: blocked_by_local_changes` means uncommitted edits overlap incoming changes. If they are wiki edits you own, finish, validate, and commit them, then sync; otherwise report them and leave them alone.

## Finish each mutation

After any wiki mutation:

1. Rebuild `wiki/index.md`.
2. Update the relevant source status when an ingest completed.
3. Append an operation log entry.
4. Run structural validation.
5. In a Git checkout, commit the changed wiki files and push with `scripts/sync_wiki.py --apply`, resolving conflicts as above.
6. When an embedding endpoint is configured, refresh the semantic index from the plugin root (two directories above this file): `uv run --frozen --project <plugin-root> python <plugin-root>/mcp/vector_index.py --root knowledge`. Run it after the push so its remote check passes. If the endpoint is down or the wiki is reported behind, note it in the summary instead of failing the mutation.
7. Summarize changed pages, sources, unresolved contradictions, validation results, the pushed commit, and the index refresh result.
