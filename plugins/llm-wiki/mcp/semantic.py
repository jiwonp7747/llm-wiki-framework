"""Rebuildable semantic index for wiki pages (sqlite-vec) and an OpenAI-compatible embedding client.

The index lives next to the audit database, outside the wiki root. Markdown stays the source of
truth: deleting vectors.sqlite3 loses nothing that `build` cannot recreate.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import sqlite_vec
from usage_audit import audit_db_path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/llm-wiki/scripts"))
from wiki_common import page_title, parse_frontmatter, sha256_bytes  # noqa: E402

CANONICAL = ("wiki/components/", "wiki/concepts/", "wiki/decisions/", "wiki/guides/",
             "wiki/questions/", "wiki/moc/")
CANONICAL_FILES = ("wiki/overview.md",)
SOURCE_NOTES = "wiki/source-notes/"
CHUNKER_VERSION = "2"
MAX_CHUNK_CHARS = 1200
MIN_SECTION_CHARS = 200
OVERLAP_CHARS = 200
BATCH = 32
HEADING = re.compile(r"^(#{2,3})\s+(.*)$")
TITLE = re.compile(r"^#\s+\S")
SENTENCE_END = re.compile(r"(?<=[.!?。])\s+")
STAMP = re.compile(r"\((?:기준|as of|확인)\s+(20\d{2})-(\d{2})(?:-(\d{2}))?[^)]*\)", re.IGNORECASE)
TERM = re.compile(r"[0-9A-Za-z가-힣_.+#-]{2,}")
LEXICAL_WEIGHT = 0.1
STATUS_PENALTY = {"stale": 0.05, "draft": 0.05}
SECTIONS = 3              # matching sections returned per page
SECTIONS_MAX = 5
EXCERPT_CHARS = 800       # characters per section excerpt
EXCERPT_CHARS_RANGE = (200, MAX_CHUNK_CHARS)  # a stored chunk is at most this long
SECTION_BUDGET_CHARS = 24000  # all section excerpts in one merged response


def check_section_options(sections: int, excerpt_chars: int) -> None:
    if isinstance(sections, bool) or not isinstance(sections, int) or not 1 <= sections <= SECTIONS_MAX:
        raise ValueError(f"sections must be an integer 1..{SECTIONS_MAX}")
    low, high = EXCERPT_CHARS_RANGE
    if isinstance(excerpt_chars, bool) or not isinstance(excerpt_chars, int) or not low <= excerpt_chars <= high:
        raise ValueError(f"excerpt_chars must be an integer {low}..{high}")


def vector_db_path(root: Path) -> Path:
    return audit_db_path(root).with_name("vectors.sqlite3")


def embedding_config() -> dict[str, Any] | None:
    """Endpoint settings: environment first, then ~/.config/llm-wiki/embedding.json."""
    config: dict[str, Any] = {}
    path = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "llm-wiki/embedding.json"
    if path.is_file() and path.stat().st_size <= 4096:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            config.update(loaded)
    for key, env in (("url", "LLM_WIKI_EMBED_URL"), ("model", "LLM_WIKI_EMBED_MODEL"),
                     ("dim", "LLM_WIKI_EMBED_DIM"), ("timeout_s", "LLM_WIKI_EMBED_TIMEOUT"),
                     ("api_key", "LLM_WIKI_EMBED_API_KEY")):
        if os.environ.get(env):
            config[key] = os.environ[env]
    if not config.get("url") or not config.get("model") or not config.get("dim"):
        return None
    return {"url": str(config["url"]).rstrip("/"), "model": str(config["model"]),
            "dim": int(config["dim"]), "timeout_s": float(config.get("timeout_s", 10)),
            "api_key": str(config["api_key"]) if config.get("api_key") else None}


def embed(texts: list[str], config: dict[str, Any], timeout_s: float | None = None) -> list[list[float]]:
    headers = {"Content-Type": "application/json"}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"
    request = urllib.request.Request(
        f"{config['url']}/embeddings", headers=headers,
        data=json.dumps({"model": config["model"], "input": texts}).encode())
    try:
        with urllib.request.urlopen(request, timeout=timeout_s or config["timeout_s"]) as response:
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Embedding endpoint unavailable: {type(exc).__name__}") from exc
    rows = sorted(payload.get("data", []), key=lambda row: row.get("index", 0))
    vectors = [row.get("embedding") for row in rows]
    if len(vectors) != len(texts) or any(not isinstance(v, list) or len(v) != config["dim"] for v in vectors):
        raise ValueError(f"Embedding endpoint returned unexpected shape (expected {config['dim']} dimensions)")
    return [normalize(v) for v in vectors]


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]


def page_scope(relative: str) -> str | None:
    if relative.startswith(CANONICAL) or relative in CANONICAL_FILES:
        return "canonical"
    if relative.startswith(SOURCE_NOTES):
        return "source-note"
    return None


def chunk_page(text: str, fallback_title: str) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Chunk a page for embedding.

    1. ##/### headings delimit sections (heading path "A > B"); the H1 title line is dropped
       because every chunk is already prefixed with "title > heading path".
    2. Sections shorter than MIN_SECTION_CHARS merge into the following section.
    3. Paragraphs pack up to MAX_CHUNK_CHARS; a longer paragraph splits at sentence ends.
    4. Consecutive chunks of one section overlap by up to OVERLAP_CHARS of the previous piece,
       in the embedded text only; stored text and line ranges never overlap.
    """
    metadata, _ = parse_frontmatter(text)
    lines = text.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    body = "\n".join(lines[start:])
    title = page_title(body, fallback_title)[:160]
    page = {"title": title, "type": str(metadata.get("type", ""))[:40],
            "status": str(metadata.get("status", ""))[:40], "updated": str(metadata.get("updated", ""))[:20],
            "description": str(metadata.get("description", ""))[:300]}

    chunks: list[dict[str, Any]] = []
    if page["description"]:
        chunks.append({"heading": "", "start_line": 1, "end_line": start or 1,
                       "text": f"{title}\n{page['description']}"})

    sections: list[tuple[list[str], list[tuple[int, str]]]] = []
    path: list[str] = []
    current: list[tuple[int, str]] = []
    in_fence = False
    for index in range(start, len(lines)):
        line = lines[index]
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence and TITLE.match(line):
            continue
        heading = None if in_fence else HEADING.match(line)
        if heading:
            sections.append((list(path), current))
            level = len(heading.group(1))
            path = path[: level - 2] + [heading.group(2).strip()]
            current = []
            continue
        current.append((index + 1, line))
    sections.append((list(path), current))

    # Pieces: (start_line, end_line, text) per paragraph, long paragraphs split by sentence.
    merged: list[tuple[list[str], list[tuple[int, int, str]]]] = []
    for heading_path, section in sections:
        pieces = [piece for paragraph in paragraphs(section) for piece in split_long(paragraph)]
        if not pieces:
            continue
        if merged and sum(len(p[2]) for p in merged[-1][1]) < MIN_SECTION_CHARS:
            previous_path, previous = merged[-1]
            label = [" | ".join(x for x in (" > ".join(previous_path), " > ".join(heading_path)) if x)]
            merged[-1] = (label if label != [""] else [], previous + pieces)
        else:
            merged.append((heading_path, pieces))
    if len(merged) > 1 and sum(len(p[2]) for p in merged[-1][1]) < MIN_SECTION_CHARS:
        (previous_path, previous), (last_path, last) = merged[-2], merged[-1]
        label = " | ".join(x for x in (" > ".join(previous_path), " > ".join(last_path)) if x)
        merged[-2:] = [([label] if label else [], previous + last)]

    for heading_path, pieces in merged:
        buffer: list[tuple[int, int, str]] = []
        overlap = ""
        for piece in pieces:
            size = sum(len(p[2]) + 1 for p in buffer)
            if buffer and size + len(piece[2]) + 1 > MAX_CHUNK_CHARS:
                chunks.append(make_chunk(title, heading_path, buffer, overlap))
                overlap = buffer[-1][2][-OVERLAP_CHARS:]
                buffer = []
            buffer.append(piece)
        if buffer:
            chunks.append(make_chunk(title, heading_path, buffer, overlap))
    return page, chunks


def paragraphs(section: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    found: list[list[tuple[int, str]]] = [[]]
    for numbered in section:
        if numbered[1].strip():
            found[-1].append(numbered)
        elif found[-1]:
            found.append([])
    return [p for p in found if p]


def split_long(paragraph: list[tuple[int, str]]) -> list[tuple[int, int, str]]:
    """Keep a paragraph whole when it fits; else split by lines (lists, tables), then by sentence."""
    text = "\n".join(line for _, line in paragraph)
    if len(text) <= MAX_CHUNK_CHARS:
        return [(paragraph[0][0], paragraph[-1][0], text)]
    units: list[tuple[int, str]] = []
    for number, line in paragraph:
        if len(line) <= MAX_CHUNK_CHARS:
            units.append((number, line))
            continue
        buffer = ""
        for sentence in SENTENCE_END.split(line):
            while len(sentence) > MAX_CHUNK_CHARS:  # no sentence boundary: cut hard
                if buffer:
                    units.append((number, buffer))
                    buffer = ""
                units.append((number, sentence[:MAX_CHUNK_CHARS]))
                sentence = sentence[MAX_CHUNK_CHARS:]
            if buffer and len(buffer) + len(sentence) + 1 > MAX_CHUNK_CHARS:
                units.append((number, buffer))
                buffer = sentence
            else:
                buffer = f"{buffer} {sentence}" if buffer else sentence
        if buffer:
            units.append((number, buffer))
    pieces, group = [], []
    for unit in units:
        if group and sum(len(u[1]) + 1 for u in group) + len(unit[1]) > MAX_CHUNK_CHARS:
            pieces.append((group[0][0], group[-1][0], "\n".join(u[1] for u in group)))
            group = []
        group.append(unit)
    if group:
        pieces.append((group[0][0], group[-1][0], "\n".join(u[1] for u in group)))
    return pieces


def make_chunk(title: str, heading_path: list[str], pieces: list[tuple[int, int, str]],
               overlap: str = "") -> dict[str, Any]:
    heading = " > ".join(heading_path)
    prefix = f"{title} > {heading}" if heading else title
    own = "\n".join(p[2] for p in pieces)
    chunk = {"heading": heading[:300], "start_line": pieces[0][0], "end_line": pieces[-1][1],
             "text": f"{prefix}\n{own}"}
    if overlap:
        chunk["embed_text"] = f"{prefix}\n{overlap}\n{own}"
    return chunk


def connect(path: Path, dim: int | None = None) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=10)
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.enable_load_extension(False)
    db.row_factory = sqlite3.Row
    if dim is not None:
        db.executescript(f"""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS pages(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, scope TEXT NOT NULL,
                title TEXT, type TEXT, status TEXT, updated TEXT, description TEXT);
            CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, path TEXT NOT NULL REFERENCES pages(path),
                heading TEXT, start_line INTEGER, end_line INTEGER, text TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
            CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(embedding float[{int(dim)}] distance_metric=cosine);
        """)
    return db


def build(root: Path, config: dict[str, Any], db_path: Path | None = None, full: bool = False,
          log=print) -> dict[str, Any]:
    root = root.expanduser().resolve(strict=True)
    db_path = db_path or vector_db_path(root)
    if db_path.resolve().is_relative_to(root):
        raise ValueError("Vector index must be outside the wiki root")
    db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if full and db_path.exists():
        db_path.unlink()
    started = time.perf_counter()
    with closing(connect(db_path, config["dim"])) as db:
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        identity = {"root": str(root), "model": config["model"], "dim": str(config["dim"])}
        if meta and any(meta.get(key) != value for key, value in identity.items()):
            raise ValueError("Index was built for another root/model/dim; rebuild with --full")
        indexed = dict(db.execute("SELECT path, sha256 FROM pages").fetchall())
        rechunk = bool(meta) and meta.get("chunker") != CHUNKER_VERSION
        current: dict[str, tuple[Path, str]] = {}
        for path in sorted((root / "wiki").rglob("*.md")):
            relative = path.relative_to(root).as_posix()
            scope = page_scope(relative)
            if scope and not path.is_symlink() and path.is_file():
                current[relative] = (path, scope)

        removed = [p for p in indexed if p not in current]
        changed: list[tuple[str, str, str, str]] = []
        for relative, (path, scope) in current.items():
            data = path.read_bytes()
            digest = sha256_bytes(data)
            if rechunk or indexed.get(relative) != digest:
                changed.append((relative, scope, digest, data.decode("utf-8", errors="replace")))

        for relative in removed + [c[0] for c in changed]:
            ids = [row[0] for row in db.execute("SELECT id FROM chunks WHERE path=?", (relative,))]
            db.executemany("DELETE FROM vec_chunks WHERE rowid=?", [(i,) for i in ids])
            db.execute("DELETE FROM chunks WHERE path=?", (relative,))
            db.execute("DELETE FROM pages WHERE path=?", (relative,))
        db.commit()

        pending: list[tuple[str, dict[str, Any]]] = []
        for relative, scope, digest, text in changed:
            page, chunks = chunk_page(text, Path(relative).stem)
            db.execute("INSERT INTO pages VALUES(?,?,?,?,?,?,?,?)", (relative, digest, scope, page["title"],
                       page["type"], page["status"], page["updated"], page["description"]))
            pending.extend((relative, chunk) for chunk in chunks)
        for offset in range(0, len(pending), BATCH):
            batch = pending[offset:offset + BATCH]
            vectors = embed([chunk.get("embed_text", chunk["text"]) for _, chunk in batch], config)
            for (relative, chunk), vector in zip(batch, vectors):
                cursor = db.execute("INSERT INTO chunks(path,heading,start_line,end_line,text) VALUES(?,?,?,?,?)",
                                    (relative, chunk["heading"], chunk["start_line"], chunk["end_line"], chunk["text"]))
                db.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES(?,?)",
                           (cursor.lastrowid, sqlite_vec.serialize_float32(vector)))
            db.commit()
            if log:
                log(f"embedded {min(offset + BATCH, len(pending))}/{len(pending)} chunks")
        built_at = datetime.now(timezone.utc).isoformat()
        for key, value in {**identity, "chunker": CHUNKER_VERSION, "endpoint": config["url"],
                           "built_at": built_at}.items():
            db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        db.commit()
        totals = db.execute("SELECT (SELECT count(*) FROM pages), (SELECT count(*) FROM chunks)").fetchone()
    db_path.chmod(0o600)
    return {"index": str(db_path), "pages": totals[0], "chunks": totals[1], "changed_pages": len(changed),
            "rechunked": rechunk,
            "removed_pages": len(removed), "embedded_chunks": len(pending),
            "seconds": round(time.perf_counter() - started, 2)}


def terms(query: str) -> list[str]:
    return list(dict.fromkeys(t.lower() for t in TERM.findall(query)))[:20]


def latest_stamp(text: str, today: date) -> dict[str, Any] | None:
    stamps = []
    for match in STAMP.finditer(text):
        try:
            stamps.append(date(int(match.group(1)), int(match.group(2)), int(match.group(3) or 1)))
        except ValueError:
            continue
    if not stamps:
        return None
    newest = max(stamps)
    return {"date": newest.isoformat(), "age_days": (today - newest).days}


def search(root: Path, query_vector: list[float] | None, query: str, config: dict[str, Any] | None,
           limit: int, scope: str, db_path: Path | None = None, count_stale: bool = True,
           sections: int = SECTIONS, excerpt_chars: int = EXCERPT_CHARS) -> dict[str, Any]:
    """Page-level candidates from one wiki: cosine similarity plus a small lexical term boost.

    A page scores as its best chunk; `sections` lists its best-scoring candidate chunks.
    """
    check_section_options(sections, excerpt_chars)
    root = root.expanduser().resolve(strict=True)
    db_path = db_path or vector_db_path(root)
    if not db_path.is_file():
        return {"results": [], "skipped": "no index; run vector_index.py build"}
    scopes = ("canonical",) if scope == "canonical" else ("canonical", "source-note")
    with closing(connect(db_path)) as db:
        meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        if config and (meta.get("model") != config["model"] or meta.get("dim") != str(config["dim"])):
            return {"results": [], "skipped": f"index model {meta.get('model')} differs from configured {config['model']}"}
        built = datetime.fromisoformat(meta["built_at"]).timestamp() if meta.get("built_at") else 0
        # One stat per indexed page: skipped where latency matters more than the staleness hint.
        stale_pages = sum(1 for (p,) in db.execute("SELECT path FROM pages")
                          if (root / p).exists() and (root / p).stat().st_mtime > built) if count_stale else None
        candidates: dict[int, float] = {}
        if query_vector is not None:
            k = min(max(limit * 10, 50), 4096)
            for row in db.execute("SELECT rowid, distance FROM vec_chunks WHERE embedding MATCH ? AND k = ?",
                                  (sqlite_vec.serialize_float32(query_vector), k)):
                candidates[row["rowid"]] = 1.0 - row["distance"]
        words = terms(query)
        lexical: dict[int, float] = {}
        if words:
            # One table scan for document frequency and matches (a scan per term was the slow path).
            present: dict[int, list[str]] = {}
            total = 0
            for chunk_id, text in db.execute("SELECT id, lower(text) FROM chunks"):
                total += 1
                found = [word for word in words if word in text]
                if found:
                    present[chunk_id] = found
            df = {word: sum(word in found for found in present.values()) for word in words}
            weights = {word: math.log(1 + max(total, 1) / (1 + df[word])) if df[word] else 0.0 for word in words}
            norm = sum(weights.values()) or 1.0
            lexical = {chunk_id: sum(weights[word] for word in found) / norm for chunk_id, found in present.items()}
        ids = set(candidates) | {i for i, s in sorted(lexical.items(), key=lambda x: -x[1])[: limit * 10]}
        if not ids:
            return {"results": [], "stale_pages": stale_pages, "built_at": meta.get("built_at")}
        rows = db.execute(
            f"SELECT c.id, c.path, c.heading, c.start_line, c.end_line, c.text, p.scope, p.title, p.type, p.status,"
            f" p.updated, p.description FROM chunks c JOIN pages p ON p.path = c.path"
            f" WHERE c.id IN ({','.join('?' * len(ids))})", list(ids)).fetchall()
    today = date.today()
    scored: dict[str, list[tuple[float, Any, str]]] = {}
    for row in rows:
        if row["scope"] not in scopes or row["status"] == "archived":
            continue
        semantic = candidates.get(row["id"])
        lex = lexical.get(row["id"], 0.0)
        score = (semantic or 0.0) + LEXICAL_WEIGHT * lex - STATUS_PENALTY.get(row["status"], 0.0)
        match = "both" if semantic is not None and lex > 0 else "semantic" if semantic is not None else "lexical"
        scored.setdefault(row["path"], []).append((score, row, match))
    pages = []
    for chunks in scored.values():
        chunks.sort(key=lambda item: (-item[0], item[1]["start_line"]))
        score, row, match = chunks[0]
        body = " ".join(row["text"].split("\n", 1)[-1].split())
        pages.append({
            "path": row["path"], "title": row["title"], "description": row["description"],
            "type": row["type"], "status": row["status"], "updated": row["updated"],
            "section": row["heading"], "start_line": row["start_line"], "end_line": row["end_line"],
            "excerpt": body[:400], "score": round(score, 4), "match": match,
            "stamp": latest_stamp(row["text"], today),
            "sections": [{"section": r["heading"], "start_line": r["start_line"], "end_line": r["end_line"],
                          "score": round(s, 4), "match": m,
                          "excerpt": " ".join(r["text"].split("\n", 1)[-1].split())[:excerpt_chars]}
                         for s, r, m in chunks[:sections]]})
    results = sorted(pages, key=lambda r: -r["score"])[:limit]
    return {"results": results, "stale_pages": stale_pages, "built_at": meta.get("built_at")}


def find_many(targets: list[tuple[str, Path]], query: str, limit: int, scope: str,
              embed_timeout_s: float = 5, count_stale: bool = True, sections: int = SECTIONS,
              excerpt_chars: int = EXCERPT_CHARS) -> dict[str, Any]:
    """Search several wikis with one query embedding and merge by score (all share one model)."""
    check_section_options(sections, excerpt_chars)
    notes, query_vector, config = [], None, embedding_config()
    started = time.perf_counter()
    if config is None:
        notes.append("semantic search off: no embedding endpoint configured; lexical terms only")
    else:
        try:
            query_vector = embed([query], config, timeout_s=min(config["timeout_s"], embed_timeout_s))[0]
        except ValueError as error:
            notes.append(f"semantic search off: {error}; lexical terms only")
    embed_ms = (time.perf_counter() - started) * 1000

    def one(target: tuple[str, Path]) -> dict[str, Any]:
        label, root = target
        began = time.perf_counter()
        try:
            found = search(root, query_vector, query, config, limit, scope, count_stale=count_stale,
                           sections=sections, excerpt_chars=excerpt_chars)
        except (ValueError, OSError, sqlite3.Error) as error:
            found = {"results": [], "skipped": f"index unavailable: {str(error)[:200]}"}
        return {"wiki": label, "found": found, "ms": (time.perf_counter() - began) * 1000}

    # Separate index files and connections; sqlite releases the GIL while it reads.
    with ThreadPoolExecutor(max_workers=max(1, min(len(targets), 8))) as pool:
        per_wiki = list(pool.map(one, targets))
    merged = [{"wiki": item["wiki"], **result} for item in per_wiki for result in item["found"]["results"]]
    merged.sort(key=lambda r: -r["score"])
    merged = merged[:limit]
    budget, trimmed = SECTION_BUDGET_CHARS, False
    for result in merged:
        kept = []
        for section in result["sections"]:
            if trimmed or len(section["excerpt"]) > budget:
                trimmed = True  # once exhausted, lower-ranked pages get no sections either
                break
            budget -= len(section["excerpt"])
            kept.append(section)
        result["sections"] = kept
    if trimmed:
        notes.append(f"sections trimmed to a {SECTION_BUDGET_CHARS}-character excerpt budget; "
                     "lower limit, sections or excerpt_chars, or wiki_read the page")
    return {"results": merged, "per_wiki": per_wiki, "notes": notes,
            "semantic": query_vector is not None, "embed_ms": embed_ms}
