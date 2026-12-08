#!/usr/bin/env python3
"""Evaluate wiki_find retrieval against a question set (hit@1, hit@5, MRR, latency).

Questions are JSON Lines kept with the wiki they test, not in this repository:

  {"id": "q01", "question": "...", "answers": [{"wiki": "personal", "path": "wiki/..."}], "tags": ["ko"]}

  # local indexes and registry
  uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/eval_find.py --questions q.jsonl
  # a remote server (URL and token from --server/--token or hooks' server.json / LLM_WIKI_SERVER_*)
  uv run --frozen --project plugins/llm-wiki python plugins/llm-wiki/mcp/eval_find.py --questions q.jsonl --remote

--out writes the summary, settings, and per-question ranks as JSON so runs can be compared over time.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import semantic
from wiki_service import load_registry

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
import remote  # noqa: E402

TOP_K = 5


def load_questions(path: Path) -> list[dict]:
    questions = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        answers = item.get("answers")
        if not isinstance(item.get("question"), str) or not isinstance(answers, list) or not answers:
            raise ValueError(f"{path}:{number}: needs 'question' and a non-empty 'answers' list")
        item["answers"] = [(a["wiki"], a["path"]) for a in answers]
        item.setdefault("id", f"q{number:03d}")
        questions.append(item)
    return questions


def rank(results: list[dict], answers: list[tuple[str, str]]) -> int | None:
    return next((i for i, r in enumerate(results, 1) if (r.get("wiki"), r.get("path")) in answers), None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--questions", required=True, type=Path)
    parser.add_argument("--remote", action="store_true", help="Query /api/find on a remote LLM Wiki server")
    parser.add_argument("--server", help="Server URL (overrides server.json)")
    parser.add_argument("--token", help="Server token (overrides server.json)")
    parser.add_argument("--scope", choices=("canonical", "all"), default="canonical")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    questions = load_questions(args.questions)
    if args.remote:
        config = remote.server_config() or {}
        config = {"url": (args.server or config.get("url") or "").rstrip("/"), "token": args.token or config.get("token")}
        if not config["url"] or not config["token"]:
            parser.error("--remote needs a server URL and token (flags, server.json, or LLM_WIKI_SERVER_*)")

        def find(query: str) -> dict:
            return remote.request(config, "POST", "/api/find", {"query": query, "limit": TOP_K, "scope": args.scope,
                                                                 "usage_purpose": "diagnostic"}, 30)
        target = config["url"]
    else:
        targets = [(e["name"], e["root"]) for e in load_registry() if (e["root"] / "SCHEMA.md").is_file()]

        def find(query: str) -> dict:
            return semantic.find_many(targets, query, TOP_K, args.scope)
        target = "local registry"

    rows, latencies = [], []
    for item in questions:
        started = time.perf_counter()
        found = find(item["question"])
        latencies.append(time.perf_counter() - started)
        results = found.get("results", [])
        rows.append({"id": item["id"], "question": item["question"], "rank": rank(results, item["answers"]),
                     "top": f"{results[0]['wiki']}:{results[0]['path']}" if results else None,
                     "top_score": results[0].get("score") if results else None,
                     "semantic": found.get("semantic", found.get("query_mode") == "hybrid"),
                     "tags": item.get("tags", [])})
    ranks = [row["rank"] for row in rows]
    latencies.sort()
    config = semantic.embedding_config() or {}
    summary = {"questions": len(rows), "hit@1": sum(r == 1 for r in ranks), f"hit@{TOP_K}": sum(r is not None for r in ranks),
               "mrr": round(sum(1 / r for r in ranks if r) / max(len(ranks), 1), 3),
               "latency_s": {"p50": round(latencies[len(latencies) // 2], 3), "max": round(latencies[-1], 3)}
               if latencies else {}, "all_semantic": all(row["semantic"] for row in rows)}
    report = {"run_at": datetime.now(timezone.utc).isoformat(), "target": target, "scope": args.scope,
              "model": None if args.remote else config.get("model"),
              "chunker": None if args.remote else semantic.CHUNKER_VERSION,
              "questions_file": args.questions.name, "summary": summary, "rows": rows}
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    for row in rows:
        if row["rank"] != 1:
            print(f"  {row['id']} rank={row['rank']} top={row['top']} | {row['question'][:60]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
