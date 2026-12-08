#!/usr/bin/env python3
"""Add LLM Wiki operating context and the registered wiki catalog when a session starts."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import remote  # noqa: E402

MAX_REGISTRY_BYTES = 64 * 1024
MAX_CATALOG_ENTRIES = 20
REMOTE_TIMEOUT_S = 3


def find_knowledge(start: Path) -> Path | None:
    current = start.resolve()
    for directory in (current, *current.parents):
        candidate = directory / "knowledge"
        if (candidate / "SCHEMA.md").is_file():
            return candidate
    return None


def one_line(value, limit: int) -> str:
    # Single-line fields keep registry text from reshaping the injected context.
    return " ".join(str(value or "").split())[:limit]


def remote_wikis(config: dict) -> list[dict[str, str]]:
    """Catalog from a remote LLM Wiki server; empty on any failure so the session still starts."""
    try:
        items = remote.request(config, "GET", "/api/catalog", None, REMOTE_TIMEOUT_S).get("wikis")
    except Exception:  # noqa: BLE001 - startup context is best-effort
        return []
    return [{"name": one_line(i.get("name"), 64), "description": one_line(i.get("description"), 300),
             "repository": one_line(i.get("repository"), 200), "local_path": one_line(i.get("local_path"), 300),
             "available": bool(i.get("available"))}
            for i in (items if isinstance(items, list) else []) if isinstance(i, dict) and i.get("name")][:MAX_CATALOG_ENTRIES]


def registered_wikis() -> list[dict[str, str]]:
    """Read names, descriptions and locations from the MCP registry; stdlib only, never fatal."""
    path = Path(os.environ.get("LLM_WIKI_REGISTRY", str(Path.home() / ".config/llm-wiki/wikis.json"))).expanduser()
    try:
        if not path.is_file() or path.stat().st_size > MAX_REGISTRY_BYTES:
            return []
        items = json.loads(path.read_text(encoding="utf-8")).get("wikis")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return []
    entries = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("root"), str):
            continue
        root = Path(item["root"]).expanduser()
        entries.append({"name": one_line(item["name"], 64), "description": one_line(item.get("description"), 300),
                        "repository": one_line(item.get("repository"), 200),
                        "local_path": one_line(item.get("local_path"), 300),
                        "available": (root / "SCHEMA.md").is_file()})
    return entries[:MAX_CATALOG_ENTRIES]


def catalog_context(entries: list[dict[str, str]]) -> str:
    # No "current project" guess: project wikis may live outside the code repository.
    lines = ["Registered LLM Wikis (wiki MCP tools accept wiki=<name>; wiki_find searches all of them unless wikis=[...] names "
             "the ones a question points to). "
             "Consult any wiki whose summary matches the task. repo is the Git remote; local is the working "
             "checkout to edit with the llm-wiki skill:"]
    for entry in entries:
        suffix = "" if entry["available"] else " [unavailable]"
        where = "; ".join(f"{key} {entry[field]}" for key, field in (("repo", "repository"), ("local", "local_path"))
                          if entry.get(field))
        lines.append(f"- {entry['name']}{suffix}: {entry['description']}" + (f" ({where})" if where else ""))
    return "\n".join(lines)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        payload = {}
    cwd = Path(payload.get("cwd") or os.getcwd())
    knowledge = find_knowledge(cwd)
    config = remote.server_config()
    entries = remote_wikis(config) if config else registered_wikis()
    if knowledge is None and not entries:
        print(json.dumps({"continue": True}))
        return 0
    parts = []
    if knowledge is not None:
        parts.append(
            f"This project has an LLM Wiki at {knowledge}. Read {knowledge / 'SCHEMA.md'} "
            "before changing it. Use the llm-wiki skill for ingest, query, index, log, "
            "and lint operations. Preserve sources as immutable evidence."
        )
    parts.append(
        "When available, use the LLM Wiki MCP tools: wiki_find first for a natural-language question "
        "(semantic search across wikis), wiki_search for exact strings, wiki_read to confirm a page, "
        "wiki_sources for evidence; keep a consistent task_id. Declare usage_purpose as knowledge_lookup, maintenance or diagnostic; keep execution_origin and agent_role separate. Undeclared purpose remains unknown. MCP usage excludes shell reads."
    )
    if entries:
        parts.append(catalog_context(entries))
    print(
        json.dumps(
            {
                "continue": True,
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": "\n\n".join(parts),
                },
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
