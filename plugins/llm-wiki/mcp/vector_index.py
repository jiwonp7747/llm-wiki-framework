#!/usr/bin/env python3
"""Build or refresh the semantic index (vectors.sqlite3) for one or more wikis.

  uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/vector_index.py --root knowledge
  uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/vector_index.py --all-registered

Only pages whose SHA-256 changed are re-embedded; --full rebuilds from scratch.

Before indexing a wiki inside a Git checkout, the remote is fetched. A checkout that is behind
its upstream, or whose remote cannot be checked, is skipped and reported rather than indexed:
working checkouts belong to people and other sessions, so this script never pulls.
--no-remote-check indexes the files as they are.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from semantic import build, embedding_config
from wiki_service import load_registry

FETCH_TIMEOUT_S = 60


def git(root: Path, *args: str, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout)


def remote_state(root: Path) -> dict:
    """Fetch and compare HEAD with its upstream. 'fresh' is True only when not behind."""
    inside = git(root, "rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return {"git": False, "fresh": True}
    head = git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    upstream = git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if upstream.returncode != 0:
        # Detached read checkouts (e.g. the personal MCP worktree) track the remote default branch.
        upstream = git(root, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    if upstream.returncode != 0 or not upstream.stdout.strip():
        return {"git": True, "head": head, "fresh": False, "reason": "no upstream branch to compare"}
    try:
        fetched = git(root, "fetch", "--quiet", timeout=FETCH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        fetched = None
    if fetched is None or fetched.returncode != 0:
        return {"git": True, "head": head, "upstream": upstream.stdout.strip(), "fresh": False,
                "reason": "remote check failed (fetch)"}
    counts = git(root, "rev-list", "--left-right", "--count", f"HEAD...{upstream.stdout.strip()}").stdout.split()
    ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
    state = {"git": True, "head": head, "upstream": upstream.stdout.strip(), "ahead": ahead, "behind": behind,
             "dirty": bool(git(root, "status", "--porcelain", "--", ".").stdout.strip()), "fresh": behind == 0}
    if behind:
        state["reason"] = f"behind {state['upstream']} by {behind} commit(s); not pulled automatically"
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--root", help="Wiki root (the directory containing SCHEMA.md)")
    target.add_argument("--wiki", action="append", help="Registered wiki name (repeatable)")
    target.add_argument("--all-registered", action="store_true")
    parser.add_argument("--full", action="store_true", help="Drop and rebuild the index")
    parser.add_argument("--no-remote-check", action="store_true", help="Index files as they are without git fetch")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    config = embedding_config()
    if config is None:
        print("No embedding endpoint: set ~/.config/llm-wiki/embedding.json {url, model, dim} "
              "or LLM_WIKI_EMBED_URL/MODEL/DIM", file=sys.stderr)
        return 2
    if args.root:
        roots = [("root", Path(args.root))]
    else:
        entries = load_registry()
        names = {e["name"] for e in entries}
        unknown = set(args.wiki or []) - names
        if unknown:
            print(f"Unknown wiki: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        roots = [(e["name"], e["root"]) for e in entries
                 if (args.all_registered or e["name"] in args.wiki) and (e["root"] / "SCHEMA.md").is_file()]
    status = 0
    for name, root in roots:
        remote = None
        if not args.no_remote_check:
            try:
                remote = remote_state(root)
            except (OSError, subprocess.SubprocessError) as error:
                remote = {"fresh": False, "reason": f"remote check failed ({type(error).__name__})"}
            if not remote["fresh"]:
                print(json.dumps({"wiki": name, "skipped": remote.get("reason"), "remote": remote},
                                 ensure_ascii=False))
                status = 1
                continue
        try:
            result = build(root, config, full=args.full, log=None if args.quiet else
                           (lambda message, n=name: print(f"[{n}] {message}", file=sys.stderr)))
        except ValueError as error:
            print(json.dumps({"wiki": name, "error": str(error)}, ensure_ascii=False))
            status = 1
            continue
        print(json.dumps({"wiki": name, **result, **({"remote": remote} if remote else {})}, ensure_ascii=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
