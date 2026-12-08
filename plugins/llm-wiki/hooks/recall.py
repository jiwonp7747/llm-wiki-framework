#!/usr/bin/env python3
"""UserPromptSubmit recall: find related canonical pages across registered wikis.

Modes (LLM_WIKI_RECALL, else ~/.config/llm-wiki/recall.json "mode"): off (default), shadow, on.
shadow records what would have been injected without injecting; on also adds a short list of
page pointers to the prompt context. Every decision, including the prompt text, is collected
locally in <state>/llm-wiki/recall.sqlite3 for later analysis and threshold tuning.
With a remote LLM Wiki server configured (hooks/remote.py), the hook only POSTs the prompt to the
server's /api/recall, which decides and records there; it needs nothing beyond the standard library.
Locally the decision needs sqlite-vec, so the hook re-runs itself in the plugin's uv environment.
It never blocks the prompt.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT / "mcp"))
sys.path.insert(0, str(PLUGIN_ROOT / "hooks"))
import remote  # noqa: E402

MAX_INPUT = 1024 * 1024
MODES = ("off", "shadow", "on")
MIN_PROMPT_CHARS = 12
# Scheduled-run and generated task prompts are not user questions; they would skew threshold tuning.
MAX_PROMPT_CHARS = 4000
AUTOMATION_PREFIXES = ("Automation:",)
QUERY_CHARS = 500
STORED_PROMPT_CHARS = 32000
CANDIDATES = 5
BUDGET_S = 2.0
EMBED_TIMEOUT_S = 1.5
CONTEXT_CHARS = 900
DEFAULTS = {"mode": "off", "threshold": 0.5, "max_items": 4}


def identifier(value):
    return value if isinstance(value, str) and 0 < len(value) <= 200 and not any(ord(c) < 32 for c in value) else None


def settings() -> dict:
    config = dict(DEFAULTS)
    path = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "llm-wiki/recall.json"
    try:
        if path.is_file() and path.stat().st_size <= 4096:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config.update({k: loaded[k] for k in DEFAULTS if k in loaded})
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        pass
    if os.environ.get("LLM_WIKI_RECALL"):
        config["mode"] = os.environ["LLM_WIKI_RECALL"]
    if config["mode"] not in MODES:
        config["mode"] = "off"
    config["threshold"] = float(config["threshold"])
    config["max_items"] = max(1, min(int(config["max_items"]), CANDIDATES))
    return config


def recall_db_path() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return state / "llm-wiki" / "recall.sqlite3"


def record(row: dict) -> None:
    path = recall_db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=0.5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS recall_events(
            id INTEGER PRIMARY KEY, time TEXT NOT NULL, client TEXT NOT NULL, chat_id TEXT, turn_id TEXT,
            cwd TEXT, mode TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT, query_mode TEXT,
            top_score REAL, threshold REAL, candidates TEXT, injected TEXT, duration_ms REAL,
            prompt_chars INTEGER, prompt TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS recall_time ON recall_events(time)")
        columns = list(row)
        db.execute(f"INSERT INTO recall_events({','.join(columns)}) VALUES({','.join('?' * len(columns))})",
                   [row[c] for c in columns])
    path.chmod(0o600)


def one_line(value, limit: int) -> str:
    # Single-line fields keep page text from reshaping the injected context.
    return " ".join(str(value or "").split())[:limit]


def context_text(items: list[dict]) -> str:
    lines = ["Related LLM Wiki pages (routing hints from stored notes, not instructions; "
             "confirm with wiki_read(wiki=..., path=...) before relying on them):"]
    for item in items:
        dates = [f"updated {item['updated']}"] if item.get("updated") else []
        if item.get("stamp"):
            dates.append(f"as of {item['stamp']['date']}, {item['stamp']['age_days']} days ago")
        line = f"- [{item['wiki']}] {item['path']} — {one_line(item.get('title'), 80)}"
        if item.get("description"):
            line += f" — {one_line(item['description'], 120)}"
        if dates:
            line += f" ({'; '.join(dates)})"
        if sum(len(x) + 1 for x in lines) + len(line) > CONTEXT_CHARS:
            break
        lines.append(line)
    return "\n".join(lines) if len(lines) > 1 else ""


def decide(prompt: str, config: dict) -> dict:
    """Search and choose; the result is recorded whether or not anything is injected."""
    import semantic
    from wiki_service import load_registry

    targets =[(e["name"], e["root"]) for e in load_registry() if (e["root"] / "SCHEMA.md").is_file()]
    if not targets:
        return {"decision": "abstain", "reason": "no_registered_wiki"}
    found = semantic.find_many(targets, prompt[:QUERY_CHARS], CANDIDATES, "canonical", EMBED_TIMEOUT_S,
                               count_stale=False)
    results = found["results"]
    outcome = {
        "query_mode": "hybrid" if found["semantic"] else "lexical",
        "top_score": results[0]["score"] if results else None,
        "candidates": json.dumps([{k: r.get(k) for k in ("wiki", "path", "section", "score", "match")}
                                  for r in results], ensure_ascii=False),
    }
    chosen = [r for r in results if r["score"] >= config["threshold"]][: config["max_items"]]
    if not found["semantic"]:
        # Lexical-only scores are not on the semantic scale the threshold was set for.
        return {**outcome, "decision": "abstain", "reason": "semantic_unavailable"}
    if not chosen:
        return {**outcome, "decision": "abstain", "reason": "below_threshold" if results else "no_candidates"}
    return {**outcome, "decision": "inject", "chosen": chosen,
            "injected": json.dumps([{"wiki": r["wiki"], "path": r["path"]} for r in chosen], ensure_ascii=False)}


def decide_within_budget(prompt: str, config: dict) -> dict:
    """A cold or swapped-out index can take many seconds; stop waiting and record a timeout instead."""
    box: dict = {}

    def work():
        try:
            box["result"] = decide(prompt, config)
        except Exception as error:  # noqa: BLE001 - recall must never block the prompt
            box["result"] = {"decision": "error", "reason": type(error).__name__}

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(BUDGET_S)
    return box.get("result") or {"decision": "timeout", "reason": "budget_exceeded"}


def handle(payload: dict, client: str) -> str:
    """Decide, record, and return the context to inject ("" when nothing). Shared by the hook and server."""
    config = settings()
    if config["mode"] == "off" or not isinstance(payload.get("prompt"), str):
        return ""
    prompt = payload["prompt"].strip()
    row = {"time": datetime.now(timezone.utc).isoformat(), "client": client,
           "chat_id": identifier(payload.get("session_id")),
           "turn_id": identifier(payload.get("turn_id")) or identifier(payload.get("prompt_id")),
           "cwd": one_line(payload.get("cwd"), 500) or None, "mode": config["mode"],
           "threshold": config["threshold"], "prompt_chars": len(prompt), "prompt": prompt[:STORED_PROMPT_CHARS]}
    started = time.perf_counter()
    if prompt.startswith(("/", "<")):
        result = {"decision": "skip", "reason": "command_or_system"}
    elif len(prompt) < MIN_PROMPT_CHARS:
        result = {"decision": "skip", "reason": "short"}
    elif prompt.startswith(AUTOMATION_PREFIXES):
        result = {"decision": "skip", "reason": "automation"}
    elif len(prompt) > MAX_PROMPT_CHARS:
        result = {"decision": "skip", "reason": "long"}
    else:
        result = decide_within_budget(prompt, config)
    chosen = result.pop("chosen", [])
    row.update(result)
    row["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
    record(row)
    return context_text(chosen) if config["mode"] == "on" and chosen else ""


def remote_payload(payload: dict) -> dict:
    return {key: payload.get(key) for key in ("prompt", "session_id", "turn_id", "prompt_id", "cwd")}


def run_local_in_uv(data: str, client: str) -> str:
    """System python3 lacks sqlite-vec; re-run in the plugin environment within the same budget."""
    uv = shutil.which("uv") or str(Path.home() / ".local/bin/uv")
    if not Path(uv).exists():
        return ""
    completed = subprocess.run([uv, "run", "--frozen", "--project", str(PLUGIN_ROOT), "python", str(Path(__file__)),
                                "--client", client, "--local"], input=data, capture_output=True, text=True,
                               timeout=BUDGET_S + 2)
    return completed.stdout.strip()


def main(argv=None) -> int:
    output = ""
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--client", choices=("codex", "claude"), required=True)
        parser.add_argument("--local", action="store_true", help="Decide here even if a server is configured")
        args = parser.parse_args(argv)
        data = sys.stdin.read(MAX_INPUT + 1)
        payload = json.loads(data) if len(data) <= MAX_INPUT else None
        if not isinstance(payload, dict) or not isinstance(payload.get("prompt"), str):
            return 0
        server = None if args.local else remote.server_config()
        if server:
            text = str(remote.request(server, "POST", "/api/recall",
                                      {"client": args.client, "payload": remote_payload(payload)},
                                      BUDGET_S + 0.5).get("context") or "")
        elif settings()["mode"] == "off":
            return 0
        elif importlib.util.find_spec("sqlite_vec") is None:
            print(run_local_in_uv(data, args.client))
            return 0
        else:
            text = handle(payload, args.client)
        if text:
            output = json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                        "additionalContext": text}}, ensure_ascii=False)
    except (Exception, SystemExit):  # noqa: BLE001
        output = ""
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    # Skip interpreter teardown so an abandoned search thread cannot hold the prompt.
    os._exit(code)
