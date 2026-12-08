#!/usr/bin/env python3
"""Trace an answer from a toy wiki back to its original note over stdio MCP."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / "plugins/llm-wiki/skills/llm-wiki/scripts"
NOTE = "The fictional North Library lends standard books for 14 calendar days."


def script(name: str, root: Path, *args: str) -> None:
    subprocess.run([sys.executable, str(SCRIPTS / name), "--root", str(root), *args],
                   check=True, capture_output=True, text=True, timeout=30)


def query(root: Path, tool: str, **arguments):
    result = subprocess.run(
        [sys.executable, str(HERE / "mcp_query.py"), "--root", str(root),
         "--audit-db", str(root.parent / "audit.sqlite3")],
        input=json.dumps({"name": tool, "arguments": arguments}),
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"{tool} failed: {result.stdout or result.stderr}")
    return json.loads(result.stdout)["result"]


def main() -> None:
    with TemporaryDirectory(prefix="llm-wiki-demo-") as directory:
        root = Path(directory) / "knowledge"
        script("init_wiki.py", root)
        script("intake_source.py", root, "--text", NOTE, "--kind", "user-note",
               "--title", "North Library lending policy", "--author", "demo")
        events = (root / "system/manifest.jsonl").read_text(encoding="utf-8").splitlines()
        records = (json.loads(line) for line in events if line.strip())
        source_id = next(record["source_id"] for record in records if "source_id" in record)
        page = root / "wiki/concepts/lending.md"
        page.write_text(
            "---\nid: lending\ntype: concept\nstatus: canonical\n"
            f"sources: [{json.dumps(source_id)}]\ntags: []\n---\n"
            "# Lending\nStandard books have a loan period of 14 calendar days.\n",
            encoding="utf-8",
        )
        hits = query(root, "wiki_search", query="loan period")["matches"]
        path = hits[0]["path"]
        summary = query(root, "wiki_read", path=path)["text"]
        source = query(root, "wiki_sources", path=path)["sources"][0]
        original = query(root, "wiki_read", path=source["stored_path"])["text"]
        if source["source_id"] != source_id or "14 calendar days" not in summary or NOTE not in original:
            raise RuntimeError("The wiki answer did not match the registered source.")
        print("Question: How long may I keep a standard book?")
        print("Answer: 14 calendar days.")
        print(f"Wiki: {path}:{hits[0]['line']}")
        print(f"Source: {source['stored_path']} ({source_id})")
        print(f"Evidence: {NOTE}")


if __name__ == "__main__":
    main()
