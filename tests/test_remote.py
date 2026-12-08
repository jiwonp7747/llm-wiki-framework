from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_recall as recall_tests  # noqa: E402

AVAILABLE, PLUGIN = recall_tests.AVAILABLE, recall_tests.PLUGIN
TOKEN = "test-token-0123456789abcdef"

if AVAILABLE:
    import httpx
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from starlette.testclient import TestClient

    from server import WikiCatalog, create_server, http_app
    from wiki_service import WikiService, load_registry

    recall = recall_tests.recall
    sys.path.insert(0, str(PLUGIN / "hooks"))
    import remote  # noqa: E402
    import wiki_usage  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(AVAILABLE, "Install dependencies: uv sync --project plugins/llm-wiki")
class RemoteServerTests(recall_tests.RecallHookTests):
    # Inherited recall tests already run in test_recall.
    test_off_is_default_and_records_nothing = None
    test_shadow_records_decision_and_prompt_without_injecting = None
    test_on_injects_pointers_only = None
    test_threshold_abstains_and_short_or_command_prompts_skip = None
    test_automation_and_long_generated_prompts_skip_without_search = None
    test_embedding_outage_abstains_and_bad_input_never_blocks = None
    test_slow_search_records_timeout_without_waiting = None
    test_environment_overrides_mode_and_registry_errors_are_recorded = None

    def setUp(self):
        super().setUp()
        registry = Path(os.environ["LLM_WIKI_REGISTRY"])
        registry.write_text(json.dumps({"wikis": [
            {"name": n, "root": str(r), "description": f"{n} wiki", "repository": f"owner/{n}-wiki",
             "local_path": f"/work/{n}/knowledge"} for n, r in self.roots.items()]}))
        entries = load_registry()
        self.catalog = WikiCatalog(None, entries, lambda root: WikiService(root))
        self.mcp = create_server(self.catalog)
        self.app = http_app(self.mcp, TOKEN)

    def start_http(self) -> str:
        port = free_port()
        server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 10
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(server.started)

        def stop():
            server.should_exit = True
            thread.join(5)
        self.addCleanup(stop)
        return f"http://127.0.0.1:{port}"

    def use_server(self, url: str, token: str = TOKEN):
        patcher = patch.dict(os.environ, {"LLM_WIKI_SERVER_URL": url, "LLM_WIKI_SERVER_TOKEN": token})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_token_is_required_except_health_and_rest_serves_catalog_and_find(self):
        with self.assertRaises(ValueError):
            http_app(self.mcp, "short")
        auth = {"Authorization": f"Bearer {TOKEN}"}
        with TestClient(self.app) as client:
            self.assertEqual(client.get("/healthz").json(), {"ok": True, "wikis": 2})
            self.assertEqual(client.get("/api/catalog").status_code, 401)
            self.assertEqual(client.get("/api/catalog", headers={"Authorization": "Bearer wrong"}).status_code, 401)
            self.assertEqual(client.post("/mcp", json={}).status_code, 401)
            catalog = client.get("/api/catalog", headers=auth).json()
            alpha = next(w for w in catalog["wikis"] if w["name"] == "alpha")
            self.assertEqual((alpha["repository"], alpha["local_path"]), ("owner/alpha-wiki", "/work/alpha/knowledge"))
            found = client.post("/api/find", headers=auth, json={"query": "WireGuard tunnel traffic", "limit": 3,
                                                                  "usage_purpose": "knowledge_lookup"}).json()
            self.assertEqual(found["query_mode"], "hybrid")
            self.assertEqual((found["results"][0]["wiki"], found["results"][0]["path"]),
                             ("alpha", "wiki/components/wireguard.md"))
            self.assertEqual(client.post("/api/find", headers=auth, json={"query": "x", "limit": 99}).status_code, 400)
            self.assertIn("sections", found["results"][0])
            for bad in ({"sections": 9}, {"excerpt_chars": 10}, {"sections": "2"}, {"sections": None}, {"sections": 2.0}):
                self.assertEqual(client.post("/api/find", headers=auth, json={"query": "x", **bad}).status_code, 400)
            two = client.post("/api/find", headers=auth, json={"query": "WireGuard tunnel", "sections": 1,
                                                                "excerpt_chars": 200}).json()
            self.assertTrue(all(len(r["sections"]) <= 1 for r in two["results"]))
            self.assertEqual(client.post("/api/find", headers=auth, content=b"[1]").status_code, 400)
            self.assertEqual(client.post("/api/recall", headers=auth, json={"client": "other"}).status_code, 400)

    def test_sync_endpoint_writes_trigger_and_reports_status(self):
        auth = {"Authorization": f"Bearer {TOKEN}"}
        state = Path(self.temp.name) / "sync"
        with TestClient(self.app) as client:
            self.assertEqual(client.post("/api/sync").status_code, 401)
            with patch.dict(os.environ, {"LLM_WIKI_SYNC_TRIGGER": ""}):
                self.assertEqual(client.post("/api/sync", headers=auth).status_code, 501)
            with patch.dict(os.environ, {"LLM_WIKI_SYNC_TRIGGER": str(state / "trigger"),
                                         "LLM_WIKI_SYNC_STATUS": str(state / "last-sync")}):
                (state).mkdir()
                (state / "last-sync").write_text("2026-11-04T00:00:00Z\n")
                response = client.post("/api/sync", headers=auth)
                self.assertEqual(response.status_code, 202)
                body = response.json()
                self.assertEqual((state / "trigger").read_text().strip(), body["requested_at"])
                self.assertEqual(body["last_sync"], "2026-11-04T00:00:00Z")
                self.assertEqual(client.get("/api/sync", headers=auth).json(),
                                 {"requested_at": body["requested_at"], "last_sync": "2026-11-04T00:00:00Z"})

    def test_mcp_over_streamable_http_lists_and_calls_tools(self):
        url = self.start_http()

        async def exercise():
            http = httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"})
            async with http, streamable_http_client(f"{url}/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    names = {tool.name for tool in (await session.list_tools()).tools}
                    self.assertIn("wiki_find", names)
                    result = await session.call_tool("wiki_find", {"query": "WireGuard tunnel", "limit": 2})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.structuredContent["results"][0]["wiki"], "alpha")
                    listed = await session.call_tool("wiki_list", {"wiki": "beta"})
                    self.assertEqual(listed.structuredContent["items"][0]["path"], "wiki/guides/interview.md")
        asyncio.run(exercise())

    def test_remote_recall_hook_decides_on_server_and_stays_silent_when_down(self):
        url = self.start_http()
        self.use_server(url)
        with patch.dict(sys.modules, {"sqlite_vec": None}):  # the client side never needs sqlite-vec
            output = json.loads(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"))
        self.assertIn("[alpha] wiki/components/wireguard.md", output["hookSpecificOutput"]["additionalContext"])
        [event] = self.events()                                           # recorded by the server's handler
        self.assertEqual((event["decision"], event["chat_id"]), ("inject", "chat-1"))

        self.use_server(f"http://127.0.0.1:{free_port()}")                # nothing listens there
        started = time.time()
        self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        self.assertLess(time.time() - started, recall.BUDGET_S + 1)
        self.use_server(url, token="wrong-token-0123456789")
        self.assertEqual(self.run_hook("How does the WireGuard tunnel carry node traffic?", "on"), "")
        self.assertEqual(len(self.events()), 1)

    def test_remote_session_start_shows_catalog_with_locations(self):
        url = self.start_http()
        env = {**os.environ, "LLM_WIKI_SERVER_URL": url, "LLM_WIKI_SERVER_TOKEN": TOKEN, "LLM_WIKI_REGISTRY": "/missing"}
        started = subprocess.run([sys.executable, str(PLUGIN / "hooks/session_start.py")], input=json.dumps({"cwd": "/"}),
                                 text=True, capture_output=True, check=True, env=env)
        context = json.loads(started.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("- alpha: alpha wiki (repo owner/alpha-wiki; local /work/alpha/knowledge)", context)
        self.assertIn("wiki_find first", context)
        env["LLM_WIKI_SERVER_URL"] = f"http://127.0.0.1:{free_port()}"
        down = subprocess.run([sys.executable, str(PLUGIN / "hooks/session_start.py")], input="{}",
                              text=True, capture_output=True, check=True, env=env)
        self.assertNotIn("Registered LLM Wikis", down.stdout)               # unreachable server: no catalog, no error

    def test_remote_usage_hook_sends_only_the_audit_and_server_links_it(self):
        service = self.catalog.service("alpha")
        read = service.call("wiki_read", {"path": "wiki/components/wireguard.md"})
        payload = {"hook_event_name": "PostToolUse", "session_id": "chat-9", "prompt_id": "turn-9",
                   "tool_name": "mcp__llm-wiki__wiki_read", "tool_use_id": "tool-9",
                   "tool_input": {"path": "wiki/components/wireguard.md", "usage_purpose": "knowledge_lookup"},
                   "tool_response": {"content": [{"type": "text", "text": json.dumps(read)}]}}
        slim = wiki_usage.remote_payload(payload)
        self.assertEqual(slim["tool_response"], {"audit": {k: read["audit"][k] for k in ("event_id", "session_id", "root")}})
        self.assertEqual(slim["tool_input"], {"usage_purpose": "knowledge_lookup", "execution_origin": None,
                                              "agent_role": None})
        self.assertNotIn("WireGuard tunnel carries", json.dumps(slim))   # page text never leaves the client
        self.assertIsNone(wiki_usage.remote_payload({**payload, "hook_event_name": "Stop"}))

        url = self.start_http()
        self.use_server(url)
        out = io.StringIO()
        with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(out):
            wiki_usage.main(["--client", "claude"])
        self.assertEqual(json.loads(out.getvalue()), {"continue": True})
        with sqlite3.connect(service.audit_db) as db:
            linked = db.execute("SELECT link_status, purpose FROM hook_tools WHERE chat_id='chat-9'").fetchall()
            event = db.execute("SELECT chat_id, turn_id FROM events WHERE id=?", (read["audit"]["event_id"],)).fetchone()
        self.assertEqual(linked, [("linked", "knowledge_lookup")])
        self.assertEqual(event, ("chat-9", "turn-9"))

        foreign = {**payload, "tool_response": {"audit": {**slim["tool_response"]["audit"], "root": "/elsewhere"}}}
        with self.assertRaises(remote.urllib.error.HTTPError) as rejected:     # only wikis this server serves
            remote.request(remote.server_config(), "POST", "/api/usage-correlation",
                           {"client": "claude", "payload": foreign}, 5)
        self.assertEqual(rejected.exception.code, 400)

    def test_server_config_requires_url_and_token(self):
        with patch.dict(os.environ, {"LLM_WIKI_SERVER_URL": "http://h:1", "LLM_WIKI_SERVER_TOKEN": ""}):
            self.assertIsNone(remote.server_config())
        with patch.dict(os.environ, {"LLM_WIKI_SERVER_URL": "ftp://h", "LLM_WIKI_SERVER_TOKEN": "t"}):
            self.assertIsNone(remote.server_config())
        config = Path(os.environ["XDG_CONFIG_HOME"]) / "llm-wiki/server.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"url": "http://host:8765/", "token": "abc"}))
        self.assertEqual(remote.server_config(), {"url": "http://host:8765", "token": "abc"})


if __name__ == "__main__":
    unittest.main()
