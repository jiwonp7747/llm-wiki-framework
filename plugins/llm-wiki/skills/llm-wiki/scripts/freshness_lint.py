#!/usr/bin/env python3
"""Report wiki sentences that claim a current state without a dated stamp.

Every stored fact should be timeless, a dated snapshot `(기준 YYYY-MM-DD)` /
`(as of YYYY-MM-DD)`, or a pointer `(확인 YYYY-MM-DD)` next to a link to where
the truth lives. Heuristics favor precision: a line that already carries any
date, describes the past (`당시`), or sits under a dated heading is skipped.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import date
from pathlib import Path

from wiki_common import parse_frontmatter

DEFAULT_WINDOW_DAYS = 90
SCOPES = ("wiki/components/", "wiki/concepts/", "wiki/decisions/", "wiki/guides/", "wiki/moc/")
SCOPE_FILES = ("wiki/overview.md",)

# Korean "현재 X" is mostly an attributive ("현재 revision", "현재 세션의"). Flag only the
# forms that assert a present state: "현재 X는/이/:", "지금은", "아직 …", "진행 중이다/인".
PRESENT = re.compile(
    r"(?:^|[\s(])현재(?:\s+\S+?)?(?:은|는|이|가)\s|(?:^|[\s(])현재\s+[^\s:]+\s*:"
    r"|지금은|(?:^|\s)아직\s|진행\s*중(?:이다|이며|인|이고)"
    r"|\bcurrently\b|\bas of now\b|\bright now\b",
    re.IGNORECASE,
)
PAST = re.compile(r"당시")
# "현재 상태(desired vs current)", "현재 시각" name a concept, not a claim about now.
CONCEPT = re.compile(r"현재\s*(?:상태|시각|시간|값)")
# Scope disclaimers ("현재 운영 상태를 확인한 것은 아니다") deny a claim rather than make one.
# "아직" claims are negative by nature, so they are exempt from this filter.
NEGATION = re.compile(r"아니다|아님|아니며|아니라|않는다|않았다|않음|미검증|확인되지\s*않")
YET = re.compile(r"(?:^|\s)아직\s")
QUOTED = re.compile(r"“[^”]*”|\"[^\"]*\"|‘[^’]*’|'[^']*'")
ANY_DATE = re.compile(r"\b20\d{2}[-.](?:0?[1-9]|1[0-2])\b")
STAMP = re.compile(r"\((?:기준|as of|확인)\s+(20\d{2})-(\d{2})(?:-(\d{2}))?[^)]*\)", re.IGNORECASE)
POINTER_STAMP = re.compile(r"\(확인\s+20\d{2}-\d{2}", re.IGNORECASE)
LINK = re.compile(r"\[\[[^\]]+\]\]|\]\([^)]+\)|https?://\S+")
WIKILINK = re.compile(r"\[\[[^\]]*\]\]")
CODE_SPAN = re.compile(r"`[^`]*`")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
EXAMPLE = re.compile(r"<!--\s*freshness:\s*example\s*-->", re.IGNORECASE)
WINDOW = re.compile(r"^(\d+)d$")


def in_scope(relative: str) -> bool:
    return relative.startswith(SCOPES) or relative in SCOPE_FILES


def window_days(metadata: dict) -> int:
    match = WINDOW.fullmatch(str(metadata.get("freshness_window", "")).strip())
    return int(match.group(1)) if match else DEFAULT_WINDOW_DAYS


def stamp_date(match: re.Match) -> date | None:
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3) or 1))
    except ValueError:
        return None


def lint_text(relative: str, text: str, today: date) -> list[dict]:
    metadata, _ = parse_frontmatter(text)
    window = window_days(metadata)
    lines = text.splitlines()
    start = 0
    if lines and lines[0].strip() == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)

    findings: list[dict] = []
    dated_level: int | None = None
    in_fence = False
    for index in range(start, len(lines)):
        raw = lines[index]
        if raw.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = HEADING.match(raw)
        if heading:
            level = len(heading.group(1))
            if dated_level is not None and level <= dated_level:
                dated_level = None
            if dated_level is None and ANY_DATE.search(heading.group(2)):
                dated_level = level
            continue
        if raw.lstrip().startswith(">"):
            continue

        line_no = index + 1
        example = bool(EXAMPLE.search(raw))
        visible = CODE_SPAN.sub("", EXAMPLE.sub("", raw))

        for match in STAMP.finditer(visible):
            observed = stamp_date(match)
            if observed and (today - observed).days > window:
                findings.append({"rule": "FRESH-2", "level": "warning", "path": relative, "line": line_no,
                                 "message": f"stamp older than {window} days ({observed.isoformat()})",
                                 "text": raw.strip()[:200]})
        if POINTER_STAMP.search(visible) and not LINK.search(visible):
            findings.append({"rule": "FRESH-3", "level": "error", "path": relative, "line": line_no,
                             "message": "pointer stamp without a link to where the truth lives",
                             "text": raw.strip()[:200]})

        prose = CONCEPT.sub("", QUOTED.sub("", WIKILINK.sub("", visible)))
        claim = (dated_level is None and PRESENT.search(prose) and not ANY_DATE.search(visible)
                 and not PAST.search(visible) and (YET.search(prose) or not NEGATION.search(prose)))
        if claim and not example:
            findings.append({"rule": "FRESH-1", "level": "warning", "path": relative, "line": line_no,
                             "message": "present-state claim without a date stamp",
                             "text": raw.strip()[:200]})
        if example and not claim:
            findings.append({"rule": "FRESH-5", "level": "warning", "path": relative, "line": line_no,
                             "message": "freshness example directive suppresses nothing",
                             "text": raw.strip()[:200]})
    return findings


def changed_paths(root: Path, ref: str) -> set[str]:
    top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, check=True).stdout.strip()
    names = subprocess.run(["git", "-C", top, "diff", "--name-only", ref, "--", str(root)],
                           capture_output=True, text=True, check=True).stdout.split()
    base = root.resolve().relative_to(Path(top).resolve())
    return {Path(name).relative_to(base).as_posix() for name in names
            if Path(name).is_relative_to(base)}


def lint(root: Path, today: date, only: set[str] | None = None) -> dict:
    findings: list[dict] = []
    checked = 0
    for path in sorted((root / "wiki").rglob("*.md")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink() or not in_scope(relative) or (only is not None and relative not in only):
            continue
        checked += 1
        findings.extend(lint_text(relative, path.read_text(encoding="utf-8"), today))
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding["rule"]] = counts.get(finding["rule"], 0) + 1
    return {"checked_pages": checked, "counts": counts,
            "errors": sum(f["level"] == "error" for f in findings), "findings": findings}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="knowledge")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--today", help="YYYY-MM-DD; defaults to the local date")
    parser.add_argument("--changed-since", help="Only lint pages changed since this git ref")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    today = date.fromisoformat(args.today) if args.today else date.today()
    only = changed_paths(root, args.changed_since) if args.changed_since else None
    result = lint(root, today, only)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for f in result["findings"]:
            print(f"{f['path']}:{f['line']}: {f['rule']} {f['level']}: {f['message']}\n    {f['text']}")
        print(f"checked {result['checked_pages']} pages; "
              + (", ".join(f"{k}={v}" for k, v in sorted(result["counts"].items())) or "no findings"))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
