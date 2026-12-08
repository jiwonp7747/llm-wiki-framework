from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "plugins/llm-wiki/skills/llm-wiki/scripts/sync_wiki.py"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, text=True, capture_output=True).stdout.strip()


class SyncWikiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.remote = base / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.local, self.other = base / "local", base / "other"
        for clone in (self.local, self.other):
            subprocess.run(["git", "clone", "-q", str(self.remote), str(clone)], check=True, capture_output=True)
            git(clone, "config", "user.email", "t@example.com")
            git(clone, "config", "user.name", "t")
            git(clone, "config", "pull.rebase", "false")
        self.write(self.local, "page.md", "line one\nline two\n")
        self.commit(self.local, "init")
        git(self.local, "push", "-q", "-u", "origin", "main")
        git(self.other, "pull", "-q", "origin", "main")
        git(self.other, "branch", "-q", "--set-upstream-to=origin/main", "main")

    def write(self, clone: Path, name: str, text: str):
        (clone / "knowledge").mkdir(exist_ok=True)
        (clone / "knowledge" / name).write_text(text, encoding="utf-8")

    def commit(self, clone: Path, message: str):
        git(clone, "add", "-A")
        git(clone, "commit", "-q", "-m", message)

    def remote_change(self, name: str, text: str):
        self.write(self.other, name, text)
        self.commit(self.other, "remote")
        git(self.other, "push", "-q")

    def run_sync(self, *args: str) -> tuple[int, dict]:
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.local / "knowledge"), *args],
                                text=True, capture_output=True)
        return result.returncode, json.loads(result.stdout)

    def test_report_only_does_not_change_the_checkout(self):
        self.remote_change("page.md", "line one\nline two\nremote three\n")
        head = git(self.local, "rev-parse", "HEAD")
        code, report = self.run_sync()
        self.assertEqual((code, report["state"], report["behind"]), (0, "behind", 1))
        self.assertEqual(git(self.local, "rev-parse", "HEAD"), head)

    def test_behind_fast_forwards_and_keeps_unrelated_uncommitted_edits(self):
        self.remote_change("page.md", "line one\nline two\nremote three\n")
        self.write(self.local, "draft.md", "work in progress\n")
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["state"], report["actions"]), (0, "up_to_date", ["fast-forward"]))
        self.assertIn("remote three", (self.local / "knowledge/page.md").read_text())
        self.assertEqual((self.local / "knowledge/draft.md").read_text(), "work in progress\n")

    def test_overlapping_uncommitted_edit_blocks_without_losing_either_side(self):
        self.remote_change("page.md", "line one\nremote two\n")
        self.write(self.local, "page.md", "line one\nlocal two\n")
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["state"]), (3, "blocked_by_local_changes"))
        self.assertIn("local two", (self.local / "knowledge/page.md").read_text())
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s"), "remote")

    def test_ahead_pushes_without_force(self):
        self.write(self.local, "new.md", "local page\n")
        self.commit(self.local, "local")
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["actions"], report["ahead"]), (0, ["push"], 0))
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s"), "local")

    def test_diverged_rebases_onto_remote_then_pushes(self):
        self.remote_change("other.md", "remote page\n")
        self.write(self.local, "new.md", "local page\n")
        self.commit(self.local, "local")
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["actions"]), (0, ["rebase", "push"]))
        self.assertEqual(git(self.remote, "log", "--format=%s", "-3").splitlines(), ["local", "remote", "init"])

    def test_conflict_aborts_by_default_and_can_be_left_for_resolution(self):
        self.remote_change("page.md", "line one\nremote two\n")
        self.write(self.local, "page.md", "line one\nlocal two\n")
        self.commit(self.local, "local")
        head = git(self.local, "rev-parse", "HEAD")
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["state"], report["conflicts"]), (3, "conflict", ["knowledge/page.md"]))
        self.assertFalse(report["left_in_progress"])
        self.assertEqual(git(self.local, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s"), "remote")  # remote untouched

        code, report = self.run_sync("--apply", "--keep-conflicts")
        self.assertEqual((code, report["left_in_progress"]), (3, True))
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["state"], report["operation"]), (3, "in_progress", "rebase"))
        self.write(self.local, "page.md", "line one\nremote two\nlocal two\n")
        git(self.local, "add", "knowledge/page.md")
        subprocess.run(["git", "-C", str(self.local), "-c", "core.editor=true", "rebase", "--continue"],
                       check=True, capture_output=True)
        code, report = self.run_sync("--apply")
        self.assertEqual((code, report["state"], report["actions"]), (0, "up_to_date", ["push"]))

    def test_detached_and_non_git_roots_are_not_synced(self):
        git(self.local, "switch", "-q", "--detach")
        self.assertEqual(self.run_sync("--apply")[1]["state"], "detached")
        with tempfile.TemporaryDirectory() as plain:
            result = subprocess.run([sys.executable, str(SCRIPT), "--root", plain], text=True, capture_output=True)
            self.assertEqual(json.loads(result.stdout)["state"], "no_git")


if __name__ == "__main__":
    unittest.main()
