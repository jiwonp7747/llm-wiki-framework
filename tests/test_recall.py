from __future__ import annotations

import importlib.util
import io
import json
import os
import sqlite3
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_semantic as base  # noqa: E402

AVAILABLE, PLUGIN = base.AVAILABLE, base.PLUGIN

if AVAILABLE:
    import semantic

    spec = importlib.util.spec_from_file_location("recall", PLUGIN / "hooks/recall.py")
    recall = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recall)


@unittest.skipUnless(AVAILABLE, "Install dependencies: uv sync --project plugins/llm-wiki")
class RecallHookTests(base.SemanticIndexTests):
    def setUp(self):
        super().setUp()
        for root in self.roots.values():
            semantic.build(root, self.config, log=None)
        base = Path(self.temp.name)
        registry = base / "wikis.json"
        registry.write_text(json.dumps({"wikis": [{"name": n, "root": str(r)} for n, r in self.roots.items()]}))
        patcher = patch.dict(os.environ, {"LLM_WIKI_REGISTRY": str(registry)})
        patcher.start()
        self.addCleanup(patcher.stop)

    # Inherited index tests already run in test_semantic.
    test_chunks_merge_short_sections_and_drop_title_line = None
    test_long_sections_split_by_sentence_with_overlap_in_embedding_only = None
    test_chunker_version_change_rechunks_unchanged_pages = None
    test_build_is_incremental_and_tracks_removals = None
    test_search_ranks_scope_status_and_stamp = None
    test_catalog_find_merges_wikis_and_accounts_each_wiki = None
    test_missing_index_is_reported_not_fatal = None

    def run_hook(self, prompt, mode, threshold=0.3, client="claude"):
        config = Path(os.environ["XDG_CONFIG_HOME"]) / "llm-wiki"
        config.mkdir(parents=True, exist_ok=True)
        (config / "recall.json").write_text(json.dumps({"mode": mode, "threshold": threshold}))
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": "chat-1", "prompt_id": "turn-1",
                   "cwd": "/work", "prompt": prompt}
        output = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(output):
            self.assertEqual(recall.main(["--client", client]), 0)
        return output.getvalue()

    def events(self):
        path = recall.recall_db_path()
        if not path.exists():
            return []
        with sqlite3.connect(path) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM recall_events ORDER BY id")]

    def test_off_is_default_and_records_nothing(self):
        self.assertEqual(self.run_hook("How does the WireGuard tunnel carry traffic?", "off"), "")
        self.assertEqual(self.events(), [])

    def test_shadow_records_decision_and_prompt_without_injecting(self):
        prompt = "How does the WireGuard tunnel carry node traffic?"
        self.assertEqual(self.run_hook(prompt, "shadow"), "")
        [event] = self.events()
        self.assertEqual((event["mode"], event["decision"], event["query_mode"]), ("shadow", "inject", "hybrid"))
        self.assertEqual(event["prompt"], prompt)
        self.assertEqual((event["chat_id"], event["turn_id"], event["cwd"]), ("chat-1", "turn-1", "/work"))
        self.assertEqual(json.loads(event["injected"])[0], {"wiki": "alpha", "path": "wiki/components/wireguard.md"})
        candidates = json.loads(event["candidates"])
        self.assertEqual(candidates[0]["score"], event["top_score"])
        self.assertNotIn("wiki/concepts/old.md", [c["path"] for c in candidates])  # archived
        self.assertNotIn("wiki/source-notes/src-1.md", [c["path"] for c in candidates])  # canonical only

    def test_on_injects_pointers_only(self):
        output = json.loads(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"))
        context = output["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("[alpha] wiki/components/wireguard.md — Node mesh — overlay network", context)
        self.assertIn("not instructions", context)
        self.assertNotIn("Calico CNI runs", context)  # page bodies are never injected
        self.assertLessEqual(len(context), recall.CONTEXT_CHARS)

    def test_threshold_abstains_and_short_or_command_prompts_skip(self):
        self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on", threshold=1.5), "")
        self.assertEqual(self.run_hook("진행", "on"), "")
        self.assertEqual(self.run_hook("/compact keep the wiki notes please", "on"), "")
        decisions = [(e["decision"], e["reason"]) for e in self.events()]
        self.assertEqual(decisions, [("abstain", "below_threshold"), ("skip", "short"), ("skip", "command_or_system")])
        self.assertEqual(self.events()[1]["prompt"], "진행")

    def test_automation_and_long_generated_prompts_skip_without_search(self):
        self.assertEqual(self.run_hook("Automation: 개인 위키 시간별 동기화 WireGuard tunnel", "on"), "")
        self.assertEqual(self.run_hook("# Overview\n\nGenerate personas. " + "WireGuard tunnel " * 400, "on"), "")
        self.assertEqual([(e["decision"], e["reason"]) for e in self.events()], [("skip", "automation"), ("skip", "long")])
        self.assertTrue(all(e["top_score"] is None for e in self.events()))

    def test_embedding_outage_abstains_and_bad_input_never_blocks(self):
        with patch.dict(os.environ, {"LLM_WIKI_EMBED_URL": "http://127.0.0.1:9/v1"}):
            self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        event = self.events()[-1]
        self.assertEqual((event["decision"], event["reason"], event["query_mode"]),
                         ("abstain", "semantic_unavailable", "lexical"))
        output = io.StringIO()
        with patch.dict(os.environ, {"LLM_WIKI_RECALL": "on"}), \
                patch.object(sys, "stdin", io.StringIO("not json")), redirect_stdout(output):
            self.assertEqual(recall.main(["--client", "codex"]), 0)
        self.assertEqual(output.getvalue(), "")

    def test_slow_search_records_timeout_without_waiting(self):
        def slow(*args):
            time.sleep(3)

        started = time.monotonic()
        with patch.object(recall, "BUDGET_S", 0.2), patch.object(recall, "decide", slow):
            self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((self.events()[-1]["decision"], self.events()[-1]["reason"]), ("timeout", "budget_exceeded"))

    def test_environment_overrides_mode_and_registry_errors_are_recorded(self):
        with patch.dict(os.environ, {"LLM_WIKI_RECALL": "off"}):
            self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        self.assertEqual(self.events(), [])
        Path(os.environ["LLM_WIKI_REGISTRY"]).write_text("{broken")
        self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        self.assertEqual((self.events()[-1]["decision"], self.events()[-1]["reason"]), ("error", "ValueError"))


if __name__ == "__main__":
    unittest.main()
