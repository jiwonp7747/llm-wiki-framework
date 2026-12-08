"""Standard-library client for hooks that talk to a remote LLM Wiki server.

Configuration: LLM_WIKI_SERVER_URL / LLM_WIKI_SERVER_TOKEN, else $XDG_CONFIG_HOME/llm-wiki/server.json
({"url": "http://host:port", "token": "..."}). Without a URL the hooks keep their local behaviour.
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

MAX_RESPONSE = 1024 * 1024


def server_config() -> dict | None:
    config: dict = {}
    path = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "llm-wiki/server.json"
    try:
        if path.is_file() and path.stat().st_size <= 4096:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config.update(loaded)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    url = os.environ.get("LLM_WIKI_SERVER_URL") or config.get("url")
    token = os.environ.get("LLM_WIKI_SERVER_TOKEN") or config.get("token")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or not isinstance(token, str) or not token:
        return None
    return {"url": url.rstrip("/"), "token": token}


def request(config: dict, method: str, path: str, payload: dict | None, timeout: float) -> dict:
    """Raise on any failure; callers stay silent so a hook never blocks the client."""
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(f"{config['url']}{path}", data=data, method=method, headers={
        "Authorization": f"Bearer {config['token']}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("Response too large")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("Unexpected response")
    return result
