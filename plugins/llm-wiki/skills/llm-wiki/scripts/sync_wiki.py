#!/usr/bin/env python3
"""Bring a wiki checkout level with its remote without discarding remote changes.

Report only by default. With --apply: fast-forward when behind, push when ahead, and rebase
local commits onto the remote when diverged. Never force-pushes, resets, or commits
uncommitted work. A rebase conflict is aborted and reported (exit 3) unless --keep-conflicts
leaves it in progress for the agent to resolve semantically (see SKILL.md).

Exit codes: 0 level with the remote or nothing to sync, 2 remote/git failure, 3 needs resolution.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

FETCH_TIMEOUT_S = 60


def git(repo: Path, *args: str, timeout: float = FETCH_TIMEOUT_S) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], text=True, capture_output=True, timeout=timeout)


def out(repo: Path, *args: str) -> str:
    result = git(repo, *args)
    return result.stdout.strip() if result.returncode == 0 else ""


def conflicted(repo: Path) -> list[str]:
    return [line for line in out(repo, "diff", "--name-only", "--diff-filter=U").splitlines() if line]


def in_progress(repo: Path) -> str | None:
    git_dir = Path(out(repo, "rev-parse", "--absolute-git-dir"))
    for marker, name in (("rebase-merge", "rebase"), ("rebase-apply", "rebase"), ("MERGE_HEAD", "merge"),
                         ("CHERRY_PICK_HEAD", "cherry-pick")):
        if (git_dir / marker).exists():
            return name
    return None


def counts(repo: Path, upstream: str) -> tuple[int, int]:
    values = out(repo, "rev-list", "--left-right", "--count", f"HEAD...{upstream}").split()
    return (int(values[0]), int(values[1])) if len(values) == 2 else (0, 0)


def sync(root: Path, apply: bool, keep_conflicts: bool) -> tuple[int, dict]:
    repo_text = out(root, "rev-parse", "--show-toplevel")
    if not repo_text:
        return 0, {"state": "no_git", "root": str(root)}
    repo = Path(repo_text)
    report: dict = {"root": str(root), "repo": str(repo)}
    operation = in_progress(repo)
    if operation:
        return 3, {**report, "state": "in_progress", "operation": operation, "conflicts": conflicted(repo)}
    if not out(repo, "symbolic-ref", "-q", "--short", "HEAD"):
        # A detached read checkout is advanced by its own refresh tool, never pushed from.
        return 0, {**report, "state": "detached", "head": out(repo, "rev-parse", "HEAD")}
    upstream = out(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if not upstream:
        return 2, {**report, "state": "no_upstream"}
    try:
        fetched = git(repo, "fetch", "--quiet")
    except subprocess.TimeoutExpired:
        fetched = None
    if fetched is None or fetched.returncode != 0:
        return 2, {**report, "state": "fetch_failed", "upstream": upstream}
    ahead, behind = counts(repo, upstream)
    dirty = [line[3:] for line in out(repo, "status", "--porcelain").splitlines() if line]
    report.update({"upstream": upstream, "ahead": ahead, "behind": behind, "dirty": dirty,
                   "head": out(repo, "rev-parse", "HEAD")})
    state = "up_to_date" if not ahead and not behind else "behind" if not ahead else \
        "ahead" if not behind else "diverged"
    report["state"] = state
    if not apply or state == "up_to_date":
        return 0, report

    actions = []
    if behind:
        if not ahead:
            result = git(repo, "merge", "--ff-only", upstream)
            actions.append("fast-forward")
            if result.returncode != 0:
                # Uncommitted local edits overlap incoming remote changes; nothing was changed.
                return 3, {**report, "actions": actions, "state": "blocked_by_local_changes",
                           "detail": (result.stderr or result.stdout).strip()[-800:]}
        else:
            result = git(repo, "rebase", "--autostash", upstream)
            actions.append("rebase")
            if result.returncode != 0:
                files = conflicted(repo)
                if not keep_conflicts and in_progress(repo):
                    git(repo, "rebase", "--abort")
                return 3, {**report, "actions": actions, "state": "conflict", "conflicts": files,
                           "left_in_progress": bool(keep_conflicts and in_progress(repo)),
                           "detail": (result.stderr or result.stdout).strip()[-800:]}
            if "safe in the stash" in result.stdout + result.stderr:
                # Commits were rebased, but uncommitted edits could not be re-applied; git kept them.
                report["stash_kept"] = True
    ahead, behind = counts(repo, upstream)
    if ahead and not behind:
        result = git(repo, "push", "--quiet")
        actions.append("push")
        if result.returncode != 0:
            return 2, {**report, "actions": actions, "state": "push_failed",
                       "detail": (result.stderr or result.stdout).strip()[-800:]}
        git(repo, "fetch", "--quiet")
        ahead, behind = counts(repo, upstream)
    report.update({"actions": actions, "ahead": ahead, "behind": behind, "head": out(repo, "rev-parse", "HEAD"),
                   "state": "up_to_date" if not ahead and not behind else "diverged"})
    return (0 if report["state"] == "up_to_date" and not report.get("stash_kept") else 3), report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default="knowledge")
    parser.add_argument("--apply", action="store_true", help="fast-forward, rebase and push as needed")
    parser.add_argument("--keep-conflicts", action="store_true",
                        help="leave a conflicted rebase in progress for resolution instead of aborting")
    args = parser.parse_args()
    root = Path(args.root).expanduser().resolve()
    code, report = sync(root, args.apply, args.keep_conflicts)
    print(json.dumps(report, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
