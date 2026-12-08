from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins/llm-wiki"
SCRIPTS = PLUGIN / "skills/llm-wiki/scripts"
sys.path.insert(0, str(PLUGIN / "mcp"))
AVAILABLE = all(importlib.util.find_spec(name) for name in ("mcp", "regex", "sqlite_vec"))
if AVAILABLE:
    import semantic
    from server import WikiCatalog
    from wiki_service import WikiService

DIM = 16


def fake_vector(text: str) -> list[float]:
    """Deterministic bag-of-bigrams embedding so related text lands close together."""
    vector = [0.0] * DIM
    compact = "".join(text.lower().split())
    for i in range(len(compact) - 1):
        vector[int(hashlib.md5(compact[i:i + 2].encode()).hexdigest(), 16) % DIM] += 1.0
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


class FakeEmbeddings(BaseHTTPRequestHandler):
    calls = 0
    authorization = None

    def do_POST(self):
        FakeEmbeddings.authorization = self.headers.get("Authorization")
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeEmbeddings.calls += 1
        body = json.dumps({"data": [{"index": i, "embedding": fake_vector(t)}
                                    for i, t in enumerate(payload["input"])]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def page(kind: str, status: str, title: str, body: str, description: str = "") -> str:
    return (f"---\nid: {title.lower().replace(' ', '-')}\ntype: {kind}\nstatus: {status}\nsources: []\n"
            f"updated: 2026-11-01\ndescription: {description}\n---\n# {title}\n\n{body}\n")


@unittest.skipUnless(AVAILABLE, "Install dependencies: uv sync --project plugins/llm-wiki")
class SemanticIndexTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeEmbeddings)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        env = {"XDG_STATE_HOME": str(base / "state"), "XDG_CONFIG_HOME": str(base / "config"),
               "LLM_WIKI_EMBED_URL": f"http://127.0.0.1:{self.server.server_port}/v1",
               "LLM_WIKI_EMBED_MODEL": "fake", "LLM_WIKI_EMBED_DIM": str(DIM)}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config = semantic.embedding_config()
        self.roots = {}
        for name in ("alpha", "beta"):
            root = base / name / "knowledge"
            subprocess.run([sys.executable, str(SCRIPTS / "init_wiki.py"), "--root", str(root)],
                           check=True, capture_output=True)
            self.roots[name] = root
        alpha = self.roots["alpha"] / "wiki"
        (alpha / "components/wireguard.md").write_text(page(
            "component", "canonical", "Node mesh",
            "## WireGuard\n\nWireGuard tunnel carries node to node traffic (기준 2026-08-01).\n\n"
            "## Calico\n\nCalico CNI runs on top of the overlay.", "overlay network"), encoding="utf-8")
        (alpha / "concepts/old.md").write_text(page("concept", "archived", "Old mesh",
                                                    "WireGuard tunnel carries node traffic."), encoding="utf-8")
        (alpha / "source-notes/src-1.md").write_text(page("source-note", "canonical", "Source one",
                                                          "WireGuard tunnel notes from a log."), encoding="utf-8")
        (self.roots["beta"] / "wiki/guides/interview.md").write_text(page(
            "guide", "canonical", "Interview prep", "Explain the platform operations experience."), encoding="utf-8")

    def test_api_key_is_sent_as_bearer_only_when_configured(self):
        semantic.embed(["x"], self.config)
        self.assertIsNone(FakeEmbeddings.authorization)
        with patch.dict(os.environ, {"LLM_WIKI_EMBED_API_KEY": "lm-token"}):
            semantic.embed(["x"], semantic.embedding_config())
        self.assertEqual(FakeEmbeddings.authorization, "Bearer lm-token")

    def test_chunks_merge_short_sections_and_drop_title_line(self):
        meta, chunks = semantic.chunk_page((self.roots["alpha"] / "wiki/components/wireguard.md").read_text(), "x")
        self.assertEqual(meta["title"], "Node mesh")
        self.assertEqual(chunks[0]["text"], "Node mesh\noverlay network")
        # Both sections are shorter than MIN_SECTION_CHARS, so they merge; the H1 line is not a chunk.
        self.assertEqual([c["heading"] for c in chunks], ["", "WireGuard | Calico"])
        self.assertTrue(chunks[1]["text"].startswith("Node mesh > WireGuard | Calico\n"))
        self.assertNotIn("# Node mesh", chunks[1]["text"])

    def test_long_sections_split_by_sentence_with_overlap_in_embedding_only(self):
        sentence = "가나다라마바사아자차카타파하 문장이 계속된다. "
        long_paragraph = sentence * 120                              # ~3,000 chars, one paragraph
        text = page("guide", "canonical", "Long", f"## Part\n\n{long_paragraph}\n\n## Tail\n\n" + "끝 문단. " * 60)
        _, chunks = semantic.chunk_page(text, "x")
        parts = [c for c in chunks if c["heading"] == "Part"]
        self.assertGreaterEqual(len(parts), 3)
        self.assertTrue(all(len(c["text"]) <= semantic.MAX_CHUNK_CHARS + 50 for c in parts))
        joined = "".join(c["text"].split("\n", 1)[1].replace(" ", "") for c in parts)
        self.assertEqual(joined, long_paragraph.replace(" ", ""))    # nothing truncated or duplicated in storage
        self.assertNotIn("embed_text", parts[0])
        for previous, current in zip(parts, parts[1:]):
            tail = previous["text"].split("\n", 1)[1][-semantic.OVERLAP_CHARS:]
            self.assertIn(tail, current["embed_text"])                  # overlap only in the embedded text
            self.assertFalse(current["text"].split("\n", 1)[1].startswith(tail))
        table = "\n".join(f"| 항목 {i} | 값 {i} 설명이 이어진다 |" for i in range(120))   # one block, no blank lines
        _, rows = semantic.chunk_page(page("guide", "canonical", "Table", f"## Grid\n\n{table}"), "x")
        grid = [c for c in rows if c["heading"] == "Grid"]
        self.assertGreaterEqual(len(grid), 3)
        for c in grid:                                                   # cut at line ends, ranges follow lines
            self.assertTrue(c["text"].rstrip().endswith("|"))
            self.assertLess(c["start_line"], c["end_line"])
        self.assertEqual([c["start_line"] for c in grid[1:]], [c["end_line"] + 1 for c in grid[:-1]])
        tail = next(c for c in chunks if c["heading"] == "Tail")
        self.assertNotIn("embed_text", tail)                          # no overlap across sections
        self.assertNotIn("embed_text", chunks[0])

    def test_chunker_version_change_rechunks_unchanged_pages(self):
        root = self.roots["alpha"]
        semantic.build(root, self.config, log=None)
        with patch.object(semantic, "CHUNKER_VERSION", "test-next"):
            again = semantic.build(root, self.config, log=None)
        self.assertTrue(again["rechunked"])
        self.assertEqual(again["changed_pages"], again["pages"])

    def test_build_is_incremental_and_tracks_removals(self):
        root = self.roots["alpha"]
        first = semantic.build(root, self.config, log=None)
        self.assertEqual(first["changed_pages"], first["pages"])
        self.assertGreater(first["chunks"], 0)
        again = semantic.build(root, self.config, log=None)
        self.assertEqual((again["changed_pages"], again["embedded_chunks"]), (0, 0))
        (root / "wiki/concepts/old.md").unlink()
        target = root / "wiki/components/wireguard.md"
        target.write_text(target.read_text() + "\nMore text.\n", encoding="utf-8")
        third = semantic.build(root, self.config, log=None)
        self.assertEqual((third["changed_pages"], third["removed_pages"]), (1, 1))
        self.assertFalse(Path(third["index"]).is_relative_to(root))
        other = {**self.config, "model": "other"}
        with self.assertRaises(ValueError):
            semantic.build(root, other, log=None)

    def test_search_ranks_scope_status_and_stamp(self):
        root = self.roots["alpha"]
        semantic.build(root, self.config, log=None)
        vector = semantic.embed(["WireGuard tunnel node traffic"], self.config)[0]
        found = semantic.search(root, vector, "WireGuard tunnel", self.config, 5, "canonical")
        paths = [r["path"] for r in found["results"]]
        self.assertEqual(paths[0], "wiki/components/wireguard.md")
        self.assertNotIn("wiki/concepts/old.md", paths)            # archived
        self.assertNotIn("wiki/source-notes/src-1.md", paths)      # scope=canonical
        top = found["results"][0]
        self.assertEqual(top["section"], "WireGuard | Calico")
        self.assertEqual(top["stamp"]["date"], "2026-08-01")
        everything = semantic.search(root, vector, "WireGuard", self.config, 5, "all")
        self.assertIn("wiki/source-notes/src-1.md", [r["path"] for r in everything["results"]])
        lexical_only = semantic.search(root, None, "Calico", None, 5, "canonical")
        self.assertEqual(lexical_only["results"][0]["match"], "lexical")
        mismatch = semantic.search(root, vector, "x", {**self.config, "model": "other"}, 5, "canonical")
        self.assertIn("differs", mismatch["skipped"])

    def test_search_returns_ranked_sections_per_page(self):
        root = self.roots["alpha"]
        body = "\n\n".join(f"## {name}\n\n" + f"{name} WireGuard tunnel detail sentence number. " * 12
                           for name in ("Setup", "Keys", "Routing", "Monitoring"))
        (root / "wiki/guides/runbook.md").write_text(page("guide", "canonical", "Runbook", body), encoding="utf-8")
        semantic.build(root, self.config, log=None)
        vector = semantic.embed(["WireGuard tunnel routing"], self.config)[0]
        found = semantic.search(root, vector, "WireGuard tunnel", self.config, 5, "canonical",
                                sections=2, excerpt_chars=300)
        runbook = next(r for r in found["results"] if r["path"] == "wiki/guides/runbook.md")
        self.assertEqual(len(runbook["sections"]), 2)
        first, second = runbook["sections"]
        self.assertEqual(runbook["score"], first["score"])           # page ranks by its best chunk
        self.assertGreaterEqual(first["score"], second["score"])
        self.assertEqual((runbook["section"], runbook["start_line"]), (first["section"], first["start_line"]))
        self.assertNotEqual(first["section"], second["section"])
        self.assertTrue(all(len(s["excerpt"]) <= 300 for s in runbook["sections"]))
        self.assertLessEqual(len(runbook["excerpt"]), 400)             # legacy field unchanged
        default = semantic.search(root, vector, "WireGuard tunnel", self.config, 5, "canonical")
        self.assertEqual([r["path"] for r in default["results"]], [r["path"] for r in found["results"]])
        self.assertEqual(len(next(r for r in default["results"] if r["path"] == runbook["path"])["sections"]),
                         semantic.SECTIONS)
        for bad in ({"sections": 0}, {"sections": 6}, {"sections": True}, {"excerpt_chars": 100},
                    {"excerpt_chars": semantic.MAX_CHUNK_CHARS + 1}, {"excerpt_chars": "800"}):
            with self.assertRaises(ValueError):
                semantic.search(root, vector, "x", self.config, 5, "canonical", **bad)
        with patch.object(semantic, "SECTION_BUDGET_CHARS", 500):
            capped = semantic.find_many([("alpha", root)], "WireGuard tunnel", 5, "canonical",
                                        sections=3, excerpt_chars=300)
        self.assertLessEqual(sum(len(s["excerpt"]) for r in capped["results"] for s in r["sections"]), 500)
        counts = [len(r["sections"]) for r in capped["results"]]
        self.assertEqual(counts, sorted(counts, reverse=True))          # budget is spent in rank order
        self.assertEqual(counts[-1], 0)
        self.assertTrue(any("trimmed" in note for note in capped["notes"]))

    def test_catalog_find_merges_wikis_and_accounts_each_wiki(self):
        for root in self.roots.values():
            semantic.build(root, self.config, log=None)
        entries = [{"name": n, "root": r.resolve(), "description": ""} for n, r in self.roots.items()]
        services = {}

        def make(root):
            services[str(root)] = WikiService(root)
            return services[str(root)]

        catalog = WikiCatalog(None, entries, make)
        context = {"task_id": "t1", "usage_purpose": "knowledge_lookup", "execution_origin": "interactive",
                   "agent_role": "root"}
        result = catalog.find("WireGuard tunnel traffic", None, 3, "canonical", dict(context))
        self.assertEqual(result["query_mode"], "hybrid")
        self.assertEqual(result["results"][0]["wiki"], "alpha")
        self.assertEqual({w["wiki"] for w in result["wikis"]}, {"alpha", "beta"})
        for summary in result["wikis"]:
            self.assertEqual(summary["audit"]["purpose"], "knowledge_lookup")  # every wiki keeps the context
            with sqlite3.connect(services[summary["audit"]["root"]].audit_db) as db:
                kinds = db.execute("SELECT d.kind, count(*) FROM documents d JOIN events e ON e.id=d.event_id "
                                   "WHERE e.tool='wiki_find' GROUP BY d.kind").fetchall()
            self.assertEqual(dict(kinds).get("find_hit", 0), summary["delivered"])
        only_beta = catalog.find("platform operations", ["beta"], 2, "canonical", dict(context))
        self.assertEqual({r["wiki"] for r in only_beta["results"]}, {"beta"})
        with self.assertRaises(ValueError):
            catalog.find("x", ["missing"], 2, "canonical", dict(context))

        with patch.dict(os.environ, {"LLM_WIKI_EMBED_URL": "http://127.0.0.1:9/v1"}):
            down = catalog.find("Calico", None, 3, "canonical", dict(context))
        self.assertEqual(down["query_mode"], "lexical")
        self.assertTrue(down["notes"])
        self.assertEqual(down["results"][0]["path"], "wiki/components/wireguard.md")

    def test_missing_index_is_reported_not_fatal(self):
        found = semantic.search(self.roots["beta"], None, "anything", None, 3, "canonical")
        self.assertIn("no index", found["skipped"])


@unittest.skipUnless(AVAILABLE, "Install dependencies: uv sync --project plugins/llm-wiki")
class RemoteFreshnessTests(unittest.TestCase):
    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)

    def test_remote_state_skips_behind_and_unverifiable_checkouts(self):
        import vector_index
        base = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(base)]))
        self.assertEqual(vector_index.remote_state(base), {"git": False, "fresh": True})
        self.git(base, "init", "--bare", "-q", "-b", "main", str(base / "remote.git"))
        for name in ("work", "other"):
            subprocess.run(["git", "clone", "-q", str(base / "remote.git"), str(base / name)], check=True,
                           capture_output=True)
            self.git(base / name, "config", "user.email", "t@example.com")
            self.git(base / name, "config", "user.name", "t")
        (base / "work/a.md").write_text("a\n")
        self.git(base / "work", "add", "a.md")
        self.git(base / "work", "commit", "-q", "-m", "a")
        self.git(base / "work", "push", "-q", "origin", "HEAD:main")
        self.git(base / "other", "pull", "-q", "origin", "main")
        self.git(base / "other", "branch", "-q", "--set-upstream-to=origin/main")
        fresh = vector_index.remote_state(base / "other")
        self.assertTrue(fresh["fresh"])
        self.assertEqual((fresh["ahead"], fresh["behind"]), (0, 0))

        (base / "work/b.md").write_text("b\n")
        self.git(base / "work", "add", "b.md")
        self.git(base / "work", "commit", "-q", "-m", "b")
        self.git(base / "work", "push", "-q", "origin", "HEAD:main")
        behind = vector_index.remote_state(base / "other")
        self.assertFalse(behind["fresh"])
        self.assertEqual(behind["behind"], 1)
        self.assertIn("behind", behind["reason"])
        self.assertFalse((base / "other/b.md").exists())                 # never pulled

        self.git(base / "other", "remote", "set-url", "origin", str(base / "missing.git"))
        unreachable = vector_index.remote_state(base / "other")
        self.assertFalse(unreachable["fresh"])
        self.assertIn("remote check failed", unreachable["reason"])
        self.git(base / "other", "remote", "set-url", "origin", str(base / "remote.git"))
        self.git(base / "other", "fetch", "-q", "origin")
        self.git(base / "other", "remote", "set-head", "origin", "main")
        self.git(base / "other", "checkout", "-q", "--detach", "origin/main")   # detached read checkout
        detached = vector_index.remote_state(base / "other")
        self.assertTrue(detached["fresh"])
        self.assertEqual(detached["upstream"], "origin/main")
        self.git(base / "other", "remote", "set-head", "origin", "--delete")
        self.assertEqual(vector_index.remote_state(base / "other")["reason"], "no upstream branch to compare")


if __name__ == "__main__":
    unittest.main()
