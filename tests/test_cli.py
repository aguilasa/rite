import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixtures import (PROFILE, ROOT, Fixture, add_item, fields, remove_item, rite, set_fields,  # noqa: F401
                      task, write)


class FixtureCase(unittest.TestCase):
    layout = "subfolder"

    def setUp(self):
        self.fx = Fixture(self.layout)
        self.root = self.fx.root

    def tearDown(self):
        self.fx.cleanup()

    def ok(self, *args) -> str:
        code, out, err = self.fx.rite(*args)
        self.assertEqual(code, 0, f"rite {' '.join(args)} failed: {err}{out}")
        return out

    def js(self, *args) -> dict:
        return json.loads(self.ok(*args, "--json"))

    def check_errors(self, *args) -> list[str]:
        code, out, _ = self.fx.rite("check", "--json", *args)
        data = json.loads(out)
        self.assertEqual(code, 1 if data["errors"] else 0)
        return [f"{f['path']}: {f['message']}" for f in data["findings"] if f["level"] == "error"]

    def log(self, n: int = 20) -> list[str]:
        return self.fx.git("log", f"-{n}", "--format=%s").splitlines()


class LoopTest(FixtureCase):
    """execute -> close -> review (with finding) -> fix -> close, all through the CLI."""

    def test_full_loop(self):
        cyc = self.root / "docs/rite/cycles/alpha"
        self.assertEqual(self.check_errors("--all"), [])

        pick = self.js("next", "task", "--cycle", "alpha")
        self.assertEqual(pick["id"], "ALP-TASK-01")

        self.ok("mark", "ALP-TASK-01", "in-progress")
        self.assertEqual(self.js("next", "task", "--cycle", "alpha")["reason"], "in-progress task resumes first")

        sha = self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual(res["done_commit"], sha)
        self.assertEqual(self.log(2), ["chore(rite): close ALP-TASK-01", "feat: harness"])
        f = fields(cyc / "01-harness.md")
        self.assertEqual((f["status"], f["done_commit"], f["reviewed_on"]), ("done", sha, "pending"))
        self.assertEqual(f["done_on"], self.fx.git("show", "-s", "--format=%cs", sha).strip())
        body = (cyc / "01-harness.md").read_text(encoding="utf-8")
        self.assertIn("`A src/harness.py`", body)
        self.assertIn("| done |", (cyc / "progress.md").read_text(encoding="utf-8"))
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

        # closing again, or closing from a bookkeeping commit, is refused
        self.assertEqual(self.fx.rite("close", "ALP-TASK-01")[0], 1)
        self.assertEqual(self.fx.rite("close", "ALP-TASK-02")[0], 1)  # HEAD is chore(rite)

        self.assertEqual(self.js("next", "review", "--cycle", "alpha")["id"], "ALP-TASK-01")
        new = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Off by one",
                      "--severity", "high")
        self.assertEqual(new["id"], "FIX-ALP-001")
        self.ok("mark-reviewed", "ALP-TASK-01", "--fixes", "FIX-ALP-001")
        self.assertEqual(self.log(1), ["chore(rite): review ALP-TASK-01 (1 fix: FIX-ALP-001)"])
        self.assertIn("FIX-ALP-001.md", self.fx.git("show", "--name-only", "--format=", "HEAD"))
        self.assertRegex(fields(cyc / "01-harness.md")["reviewed_on"], r"^\d{4}-\d{2}-\d{2}$")

        status = self.js("status", "--cycle", "alpha")["cycles"][0]
        self.assertEqual(status["suggestion"]["command"], "fix")
        self.assertEqual(status["open_fixes"]["high"], 1)

        self.assertEqual(self.js("next", "fix", "--cycle", "alpha")["id"], "FIX-ALP-001")
        self.fx.work_commit("src/harness.py", "x = 2\n", "fix: off by one")
        self.ok("close", "FIX-ALP-001")
        self.assertEqual(fields(cyc / "FIX-ALP-001.md")["status"], "done")

        # a second fix found later goes stale when its symptom is gone
        self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Flaky", "--severity", "low")
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore(rite): open FIX-ALP-002")
        self.assertEqual(self.fx.rite("mark-stale", "FIX-ALP-002", "--reason", " ")[0], 1)
        self.ok("mark-stale", "FIX-ALP-002", "--reason", "10/10 runs green at HEAD")
        self.assertEqual(fields(cyc / "FIX-ALP-002.md")["status"], "stale")

        self.assertEqual(self.check_errors("--all"), [])
        self.assertEqual(self.js("next", "task", "--cycle", "alpha")["id"], "ALP-TASK-02")

    def test_a_defect_older_than_the_wave_is_fixed_before_the_wave_resumes(self):
        # a batch aborted on a red gate leaves its task in progress; the high fix it opened comes first
        self.ok("mark", "ALP-TASK-01", "in-progress")
        self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Gate red before the wave",
                "--severity", "high")
        status = self.js("status", "--cycle", "alpha")["cycles"][0]
        self.assertEqual(status["suggestion"]["command"], "fix")

    def test_the_review_column_follows_the_review(self):
        progress = self.root / "docs/rite/cycles/alpha/progress.md"

        def review():
            row = next(line for line in progress.read_text(encoding="utf-8").splitlines()
                       if line.startswith("| [ALP-TASK-01]"))
            return row.rstrip(" |").rsplit("| ", 1)[-1]

        self.assertEqual(review(), "—")
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        self.ok("close", "ALP-TASK-01")
        self.assertEqual(review(), "awaiting")
        self.ok("begin", "review", "--cycle", "alpha")
        self.assertEqual(review(), "in review")
        self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Off", "--severity", "high")
        self.ok("mark-reviewed", "ALP-TASK-01", "--fixes", "FIX-ALP-001")
        self.assertEqual(review(), "changes")
        self.fx.work_commit("src/a.py", "b\n", "fix: off")
        self.ok("close", "FIX-ALP-001")
        self.assertEqual(review(), "approved")
        self.assertEqual(self.check_errors("--all"), [])

    def test_review_without_finding_commits(self):
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        self.ok("close", "ALP-TASK-01")
        self.ok("mark-reviewed", "ALP-TASK-01")
        self.assertEqual(self.log(1), ["chore(rite): review ALP-TASK-01 (no finding)"])

    def test_close_with_explicit_sha_and_no_commit(self):
        sha = self.fx.work_commit("src/a.py", "a\n", "feat: a")
        self.fx.work_commit("src/b.py", "b\n", "feat: b")
        res = self.js("close", "ALP-TASK-01", "--sha", sha, "--no-commit")
        self.assertEqual(res["done_commit"], sha)
        self.assertIsNone(res["commit"])
        self.assertEqual(self.log(1), ["feat: b"])

    def test_close_warns_about_files_outside_the_declared_ones(self):
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        set_fields(path, {"files": ["src/*.py", "./docs/notes/"]})
        write(self.root / "src/a.py", "a\n")
        write(self.root / "docs/notes/n.md", "n\n")
        write(self.root / "docs/other.md", "o\n")
        self.fx.git("add", "--", "src/a.py", "docs/notes/n.md", "docs/other.md")
        self.fx.git("commit", "-q", "-m", "feat: a")
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual(res["outside_files"], ["docs/other.md"])
        self.assertEqual(fields(path)["status"], "done")
        text = path.read_text(encoding="utf-8")
        self.assertIn("**Outside declared files** (`src/*.py`, `./docs/notes/`):", text)
        self.assertIn("    - `docs/other.md`", text)

    def test_close_does_not_count_the_cycles_own_files_as_outside(self):
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        self.ok("set", "ALP-TASK-01", "--files", "src/a.py")
        write(self.root / "src/a.py", "a\n")
        cyc = "docs/rite/cycles/alpha"
        self.fx.git("add", "--", "src/a.py", f"{cyc}/progress.json", f"{cyc}/progress.md")
        self.fx.git("commit", "-q", "-m", "feat: a")
        self.assertIn(f"{cyc}/progress.json", self.fx.git("show", "--name-only", "--format=", "HEAD"))
        self.assertEqual(self.js("close", "ALP-TASK-01")["outside_files"], [])
        self.assertNotIn("Outside declared files", path.read_text(encoding="utf-8"))

    def test_close_inside_the_declared_files_or_a_fix_without_any_has_no_warning(self):
        set_fields(self.root / "docs/rite/cycles/alpha/01-harness.md", {"files": ["src/a.py"]})
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual(res["outside_files"], [])
        self.assertNotIn("Outside declared files",
                         (self.root / "docs/rite/cycles/alpha/01-harness.md").read_text(encoding="utf-8"))
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t", "--severity", "low")
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: fix item")
        self.fx.work_commit("src/b.py", "b\n", "fix: b")
        self.assertEqual(self.js("close", fix["id"])["outside_files"], [])

    def test_close_of_a_task_without_files_lists_its_whole_commit(self):
        path = self.root / "docs/rite/cycles/alpha/02-report.md"
        self.fx.work_commit("src/b.py", "b\n", "feat: b")
        self.assertEqual(self.js("close", "ALP-TASK-02")["outside_files"], ["src/b.py"])
        text = path.read_text(encoding="utf-8")
        self.assertIn("  - **No files declared** — the work commit changed:\n    - `src/b.py`", text)

    def test_retitle_changes_the_state_the_heading_and_the_views(self):
        # a decision moved part of the task's scope: the old title promised it (#41)
        cyc = self.root / "docs/rite/cycles/alpha"
        res = self.js("retitle", "ALP-TASK-01", "--title", "Harness  for S-2 only", "--reason", "DEC-ALP-001")
        self.assertEqual((res["old_title"], res["title"], res["heading"]), ("Harness", "Harness for S-2 only", True))
        state = json.loads((cyc / "progress.json").read_text(encoding="utf-8"))
        self.assertEqual(state["tasks"][0]["title"], "Harness for S-2 only")
        text = (cyc / "01-harness.md").read_text(encoding="utf-8")  # the file keeps its name
        self.assertIn("\n# ALP-TASK-01 — Harness for S-2 only\n", text)
        self.assertNotIn("# ALP-TASK-01 — Harness\n", text)
        self.assertRegex(text, r'- \*\*Retitled\*\* \(\d{4}-\d{2}-\d{2}\): "Harness" → "Harness for S-2 only" — DEC-ALP-001')
        self.assertIn("Harness for S-2 only", (cyc / "progress.md").read_text(encoding="utf-8"))
        self.assertEqual(self.log(1), ["chore(rite): retitle ALP-TASK-01"])
        self.assertEqual(self.check_errors("--cycle", "alpha"), [])

    def test_retitle_a_fix_and_refuse_an_empty_or_unchanged_title(self):
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Broken", "--severity", "low")
        res = self.js("retitle", fix["id"], "--title", "Broken on S-2", "--no-commit")
        self.assertIsNone(res["commit"])
        self.assertIn(f"# {fix['id']} — Broken on S-2", (self.root / res["file"]).read_text(encoding="utf-8"))
        self.assertIn("Broken on S-2", (self.root / "docs/rite/cycles/alpha/fixes.md").read_text(encoding="utf-8"))
        for title, why in (("  ", "non-empty"), ("Broken on S-2", "already titled")):
            code, _, err = self.fx.rite("retitle", fix["id"], "--title", title)
            self.assertEqual(code, 1)
            self.assertIn(why, err)

    def test_close_lists_the_earlier_commits_of_the_same_work(self):
        # a WIP commit left by an interrupted step, then the commit that completes the work (#39)
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        self.ok("set", "ALP-TASK-01", "--files", "src/a.py", "--files", "src/b.py")
        self.ok("mark", "ALP-TASK-01", "in-progress")
        wip = self.fx.work_commit("src/a.py", "a\n", "wip: harness")
        self.fx.work_commit("src/other.py", "o\n", "feat: unrelated")
        self.fx.work_commit("src/b.py", "b\n", "feat: harness")
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual([e["commit"] for e in res["earlier_commits"]], [wip])
        self.assertEqual(res["earlier_commits"][0]["files"], ["A src/a.py"])
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"  - Earlier commit `{wip}`", text)
        self.assertIn(f": wip: harness — `git show --name-status {wip}`:\n    - `A src/a.py`", text)
        self.assertNotIn("unrelated", text)

    def test_close_leaves_out_another_items_work_commit_and_items_without_files(self):
        self.ok("set", "ALP-TASK-01", "--files", "src/a.py")
        self.ok("set", "ALP-TASK-02", "--files", "src/a.py")
        self.ok("mark", "ALP-TASK-01", "in-progress")
        self.ok("mark", "ALP-TASK-02", "in-progress")
        self.fx.work_commit("src/a.py", "a\n", "feat: two")
        self.assertEqual(self.js("close", "ALP-TASK-02")["earlier_commits"], [])
        self.fx.work_commit("src/a.py", "a2\n", "feat: one")
        self.assertEqual(self.js("close", "ALP-TASK-01")["earlier_commits"], [])
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t", "--severity", "low")
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: fix item")
        self.ok("mark", fix["id"], "in-progress")
        self.fx.work_commit("src/a.py", "a3\n", "wip: fix")
        self.fx.work_commit("src/a.py", "a4\n", "fix: a")
        self.assertEqual(self.js("close", fix["id"])["earlier_commits"], [])

    def _two_on_one_file(self) -> tuple[str, str]:
        """ALP-TASK-01 and ALP-TASK-02 on one file, both in progress; 02's WIP lands, then 01's work."""
        self.ok("set", "ALP-TASK-01", "--files", "src/a.py")
        self.ok("set", "ALP-TASK-02", "--files", "src/a.py")
        self.ok("mark", "ALP-TASK-01", "in-progress")
        self.ok("mark", "ALP-TASK-02", "in-progress")
        wip = self.fx.work_commit("src/a.py", "two\n", "wip: two")
        done = self.fx.work_commit("src/a.py", "one\n", "feat: one")
        return wip, done

    def test_close_does_not_claim_a_commit_made_while_another_item_on_its_files_was_in_progress(self):
        # 01 finished first and took 02's WIP as its own earlier commit (#40)
        wip, _ = self._two_on_one_file()
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual(res["earlier_commits"], [])
        self.assertEqual([(e["commit"], e["while"]) for e in res["shared_commits"]], [(wip, ["ALP-TASK-02"])])
        text = (self.root / "docs/rite/cycles/alpha/01-harness.md").read_text(encoding="utf-8")
        self.assertIn(f"  - Commit on the same files while ALP-TASK-02 was in progress `{wip}`", text)
        self.assertNotIn("Earlier commit", text)

    def test_close_follows_the_refs_trailer_of_an_earlier_commit(self):
        self.ok("set", "ALP-TASK-01", "--files", "src/a.py")
        self.ok("mark", "ALP-TASK-01", "in-progress")

        def commit(rel: str, message: str) -> str:
            write(self.root / rel, message + "\n")
            self.fx.git("add", "--", rel)
            self.fx.git("commit", "-q", "-m", message)
            return self.fx.git("rev-parse", "--short", "HEAD").strip()

        commit("src/a.py", "feat: theirs\n\nRefs: ALP-TASK-02")
        mine = commit("src/z.py", "wip: mine, outside its files\n\nRefs: ALP-TASK-01")
        self.fx.work_commit("src/a.py", "done\n", "feat: harness")
        res = self.js("close", "ALP-TASK-01")
        self.assertEqual([e["commit"] for e in res["earlier_commits"]], [mine])
        self.assertEqual(res["shared_commits"], [])

    def test_rebind_relog_rewrites_the_earlier_lines_of_a_finished_item(self):
        wip, done = self._two_on_one_file()
        self.ok("close", "ALP-TASK-01")
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        # what `finish` wrote before #40
        text = path.read_text(encoding="utf-8")
        shared = f"  - Commit on the same files while ALP-TASK-02 was in progress `{wip}`"
        path.write_text(text.replace(shared, f"  - Earlier commit `{wip}`"), encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "chore: an old log")
        res = self.js("rebind", "ALP-TASK-01", "--sha", done, "--relog")
        self.assertTrue(res["relogged"]["changed"])
        self.assertEqual(res["done_commit"], done)
        self.assertEqual(self.log(1), ["chore(rite): relog ALP-TASK-01"])
        text = path.read_text(encoding="utf-8")
        self.assertIn(shared, text)
        self.assertNotIn("Earlier commit", text)
        self.assertRegex(text, r"- \*\*Relogged\*\* \(\d{4}-\d{2}-\d{2}\): earlier commits of `\w+` recomputed — "
                               r"0 earlier, 1 shared")
        self.assertEqual(fields(path)["reviewed_on"], "pending")
        again = self.js("rebind", "ALP-TASK-01", "--sha", done, "--relog")
        self.assertEqual((again["relogged"]["changed"], again["commit"]), (False, None))
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        code, _, err = self.fx.rite("rebind", "ALP-TASK-01", "--sha", done)
        self.assertEqual(code, 1)
        self.assertIn("already points at", err)

    def test_close_amend_files_adds_the_paths_outside_the_declared_ones(self):
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        set_fields(path, {"files": ["src/*.py"]})
        write(self.root / "src/a.py", "a\n")
        write(self.root / "docs/other.md", "o\n")
        self.fx.git("add", "--", "src/a.py", "docs/other.md")
        self.fx.git("commit", "-q", "-m", "feat: a")
        res = self.js("close", "ALP-TASK-01", "--amend-files")
        self.assertEqual(res["outside_files"], [])
        self.assertEqual(res["amended_files"], ["docs/other.md"])
        self.assertEqual(fields(path)["files"], ["src/*.py", "docs/other.md"])
        text = path.read_text(encoding="utf-8")
        self.assertIn("  - **Files amended** — added to `files`:\n    - `docs/other.md`", text)
        self.assertNotIn("Outside declared files", text)
        self.assertEqual(self.log(2)[1], "feat: a")  # one bookkeeping commit on top of the work

    def test_finish_amend_files_on_a_task_without_files_declares_its_commit(self):
        path = self.root / "docs/rite/cycles/alpha/02-report.md"
        self.fx.work_commit("src/b.py", "b\n", "feat: b")
        closed = self.js("finish", "ALP-TASK-02", "--amend-files")["closed"]
        self.assertEqual(closed["amended_files"], ["src/b.py"])
        self.assertEqual(fields(path)["files"], ["src/b.py"])
        self.assertNotIn("No files declared", path.read_text(encoding="utf-8"))

    def test_close_amend_files_with_nothing_outside_changes_nothing(self):
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        set_fields(path, {"files": ["src/a.py"]})
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        res = self.js("close", "ALP-TASK-01", "--amend-files")
        self.assertEqual(res["amended_files"], [])
        self.assertEqual(fields(path)["files"], ["src/a.py"])
        self.assertNotIn("Files amended", path.read_text(encoding="utf-8"))

    def test_close_amend_files_needs_a_work_commit(self):
        code, out, err = self.fx.rite("close", "ALP-TASK-01", "--no-repo", "--reason", "doc", "--amend-files")
        self.assertNotEqual(code, 0)
        self.assertIn("--amend-files needs a work commit", err + out)

    def test_close_without_work_commit(self):
        self.fx.work_commit("src/a.py", "a\n", "feat: unrelated")
        code, _, err = self.fx.rite("close", "ALP-TASK-01", "--no-repo")
        self.assertEqual(code, 1)
        self.assertIn("needs --reason", err)
        code, _, err = self.fx.rite("close", "ALP-TASK-01", "--no-repo", "--sha", "HEAD", "--reason", "x")
        self.assertEqual(code, 1)
        self.assertIn("exclude each other", err)

        res = self.js("close", "ALP-TASK-01", "--no-repo", "--reason", "edited docs/notes.md outside git")
        self.assertEqual((res["done_commit"], res["work_subject"]), ("none", None))
        path = self.root / "docs/rite/cycles/alpha/01-harness.md"
        f = fields(path)
        self.assertEqual((f["status"], f["done_commit"], f["reviewed_on"]), ("done", "none", "pending"))
        self.assertIn("no work commit", path.read_text(encoding="utf-8"))
        self.assertEqual(self.log(1), ["chore(rite): close ALP-TASK-01"])
        self.assertEqual(self.check_errors("--all"), [])
        self.assertEqual(self.check_errors("--all", "--quick"), [])

        # a work commit found later can still be attached
        sha = self.fx.work_commit("src/b.py", "b\n", "feat: late work")
        self.assertEqual(self.js("rebind", "ALP-TASK-01", "--sha", sha)["done_commit"], sha)

    def test_order_overrides_id_order(self):
        # a task split late (04) must run before 02 and 03, without renumbering them
        self.js("new-task", "--cycle", "alpha", "--title", "Split", "--type", "feature", "--phase", "1",
                "--source-of-truth", "/docs/plans/PLAN-alpha.md#1")
        progress = self.root / "docs/rite/cycles/alpha/progress.md"
        self.ok("set-cycle", "--cycle", "alpha", "--order", "ALP-TASK-01,ALP-TASK-04,ALP-TASK-02,ALP-TASK-03")
        table = progress.read_text(encoding="utf-8")
        self.assertLess(table.index("[ALP-TASK-04]"), table.index("[ALP-TASK-02]"))
        # the JSON reads in execution order too
        state = json.loads(progress.with_name("progress.json").read_text(encoding="utf-8"))
        self.assertEqual([t["id"] for t in state["tasks"]], ["ALP-TASK-01", "ALP-TASK-04", "ALP-TASK-02", "ALP-TASK-03"])
        self.assertEqual(self.fx.rite("set-cycle", "--cycle", "alpha", "--order", "ALP-TASK-09")[0], 1)
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        self.ok("close", "ALP-TASK-01")
        self.assertEqual(self.js("next", "task", "--cycle", "alpha")["id"], "ALP-TASK-04")
        self.assertEqual([i["id"] for i in self.js("batch-plan", "2", "--cycle", "alpha")["items"]],
                         ["ALP-TASK-04", "ALP-TASK-02"])
        self.assertEqual(self.check_errors("--all"), [])

    def test_a_late_task_others_depend_on_runs_before_them_without_order(self):
        # 04 is added after 02 and 03 were planned; 02 comes to depend on it. No `order` is written.
        self.js("new-task", "--cycle", "alpha", "--title", "Late", "--type", "feature", "--phase", "1",
                "--source-of-truth", "/docs/plans/PLAN-alpha.md#1", "--depends-on", "ALP-TASK-01")
        self.ok("set", "ALP-TASK-02", "--depends-on", "ALP-TASK-01,ALP-TASK-04")
        state = json.loads((self.root / "docs/rite/cycles/alpha/progress.json").read_text(encoding="utf-8"))
        self.assertEqual([t["id"] for t in state["tasks"]], ["ALP-TASK-01", "ALP-TASK-04", "ALP-TASK-02", "ALP-TASK-03"])
        table = (self.root / "docs/rite/cycles/alpha/progress.md").read_text(encoding="utf-8")
        self.assertLess(table.index("[ALP-TASK-04]"), table.index("[ALP-TASK-02]"))
        self.assertEqual(self.check_errors("--all"), [])

    def test_order_against_a_dependency_warns_and_the_dependency_wins(self):
        self.ok("set-cycle", "--cycle", "alpha", "--order", "ALP-TASK-02,ALP-TASK-01")
        state = json.loads((self.root / "docs/rite/cycles/alpha/progress.json").read_text(encoding="utf-8"))
        self.assertEqual([t["id"] for t in state["tasks"]], ["ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"])
        _, out, _ = self.fx.rite("check", "--json", "--all")
        warns = [f["message"] for f in json.loads(out)["findings"] if f["level"] == "warn"]
        self.assertTrue(any("lists ALP-TASK-02 before ALP-TASK-01" in w for w in warns), warns)

    def test_order_with_an_unknown_id_is_red(self):
        progress = self.root / "docs/rite/cycles/alpha/progress.md"
        set_fields(progress, {"order": ["ALP-TASK-02", "ALP-TASK-09", "ALP-TASK-02"]})
        errors = self.check_errors("--all")
        self.assertTrue(any("ALP-TASK-09, which is not a task" in e for e in errors), errors)
        self.assertTrue(any("lists ALP-TASK-02 twice" in e for e in errors), errors)

    def test_blocked_selection(self):
        self.ok("mark", "ALP-TASK-01", "blocked", "--reason", "waiting on hardware")
        pick = json.loads(self.fx.rite("next", "task", "--cycle", "alpha", "--json")[1])
        self.assertIsNone(pick["id"])
        self.assertEqual(pick["blocked_by"], {"ALP-TASK-02": ["ALP-TASK-01"], "ALP-TASK-03": ["ALP-TASK-02"]})

    def test_new_task_allocates_next_id(self):
        res = self.js("new-task", "--cycle", "alpha", "--title", "Extra report", "--type", "tool", "--phase", "2",
                      "--depends-on", "ALP-TASK-01", "--source-of-truth", "/docs/plans/PLAN-alpha.md#2.2")
        self.assertEqual(res["id"], "ALP-TASK-04")
        self.assertTrue(res["path"].endswith("04-extra-report.md"))
        # a stale file squatting on the next number must not be overwritten
        write(self.root / "docs/rite/cycles/alpha/05-squat.md", "squatter\n")
        res2 = self.js("new-task", "--cycle", "alpha", "--title", "Squat", "--type", "tool", "--phase", "2",
                       "--source-of-truth", "/docs/plans/PLAN-alpha.md#2.2", "--slug", "squat")
        self.assertEqual(res2["id"], "ALP-TASK-06")
        self.assertEqual((self.root / "docs/rite/cycles/alpha/05-squat.md").read_text(), "squatter\n")

    def test_fix_ids_are_per_prefix_across_archive(self):
        arch = self.root / "docs/rite/cycles/archive/old"
        write(arch / "progress.json", '{"schema": 1, "cycle": "old", "prefix": "ALP", "tasks": []}')
        write(arch / "fixes.json", '{"schema": 1, "cycle": "old", "fixes": [{"id": "FIX-ALP-007", '
                                   '"file": "FIX-ALP-007.md"}]}')
        write(arch / "FIX-ALP-007.md", "---\nid: FIX-ALP-007\n---\n")
        res = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t", "--severity", "low")
        self.assertEqual(res["id"], "FIX-ALP-008")

    def test_sync_is_idempotent(self):
        progress = self.root / "docs/rite/cycles/alpha/progress.md"
        before = progress.read_bytes()
        self.ok("sync", "--all")
        self.ok("sync", "--all")
        self.assertEqual(progress.read_bytes(), before)
        self.assertIn("Plan: [PLAN-alpha]", progress.read_text(encoding="utf-8"))

    def test_resolve_cycle(self):
        code, _, err = self.fx.rite("resolve-cycle")
        self.assertEqual(code, 1)
        self.assertIn("several live cycles", err)
        data = self.js("resolve-cycle", "beta")
        self.assertEqual((data["prefix"], data["profile"]), ("BET", "docs/rite/profiles/beta.md"))

    def test_guard(self):
        self.assertEqual(self.fx.rite("guard", "vendor/x.js")[0], 1)
        code, out, _ = self.fx.rite("guard", "src/gen/a.py")
        self.assertEqual(code, 1)
        self.assertIn("tools/gen.py", out)
        self.assertEqual(self.fx.rite("guard", "src/app.py")[0], 0)


class PhaseTest(FixtureCase):
    """rite phase: one phase's tasks, commits, fixes and logs, finished or in progress."""

    def test_phase_reports_what_it_delivered_and_what_remains(self):
        code, _, err = self.fx.rite("phase", "alpha")
        self.assertEqual(code, 1)  # nothing done yet: no default phase
        self.assertIn("--phase", err)

        self.ok("mark", "ALP-TASK-01", "in-progress")
        sha = self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        self.ok("close", "ALP-TASK-01")
        self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Off by one",
                "--severity", "high")
        self.js("new-fix", "--cycle", "alpha", "--origin", "FIX-ALP-001", "--title", "Regression",
                "--severity", "low")

        data = self.js("phase", "alpha")
        self.assertEqual((data["phase"], data["phases"]), ("1", ["1", "2"]))  # the last phase with a task done
        self.assertEqual([t["id"] for t in data["tasks"]], ["ALP-TASK-01", "ALP-TASK-02"])
        first = data["tasks"][0]
        self.assertEqual((first["status"], first["done_commit"]), ("done", sha))
        self.assertIn("src/harness.py", first["log"]["text"])  # the Execution Log, as written
        # a fix of a fix counts against the root task's phase
        self.assertEqual([f["id"] for f in data["fixes"]], ["FIX-ALP-001", "FIX-ALP-002"])
        self.assertEqual((data["pending"], data["blocked"]), (["ALP-TASK-02"], {}))
        self.assertFalse(data["finished"])
        self.assertEqual(data["next"]["command"], "fix")  # a high fix is open
        self.assertEqual((data["unreviewed"], data["open_fixes"], data["reviewable"]),
                         (["ALP-TASK-01"], ["FIX-ALP-001", "FIX-ALP-002"], False))

        later = self.js("phase", "alpha", "--phase", "2")
        self.assertEqual((later["fixes"], later["pending"]), ([], []))
        self.assertEqual(later["blocked"], {"ALP-TASK-03": ["ALP-TASK-02"]})

        code, _, err = self.fx.rite("phase", "alpha", "--phase", "9")
        self.assertEqual(code, 1)
        self.assertIn("phases: 1, 2", err)


class GeneratedArtifactsTest(FixtureCase):
    """A profile's Generated artifacts line is prose; only [[guards.generated]] guards it (#29)."""

    def warnings(self, section: str) -> list[str]:
        profile = self.root / "docs/rite/profiles/alpha.md"
        profile.write_text(profile.read_text(encoding="utf-8") + f"\n## Generated artifacts\n\n{section}\n",
                           encoding="utf-8")
        _, out, _ = self.fx.rite("check", "--cycle", "alpha", "--json")
        return [f["message"] for f in json.loads(out)["findings"]
                if f["level"] == "warn" and "Generated artifacts" in f["message"]]

    def test_a_line_rite_toml_does_not_guard_is_a_warning(self):
        found = self.warnings("- `out/data.bin` -> tools/pack.py -> python tools/pack.py --check\n")
        self.assertEqual(len(found), 1)
        self.assertIn("`out/data.bin`", found[0])
        self.assertIn("[[guards.generated]]", found[0])

    def test_a_guarded_output_and_template_hints_are_not(self):
        self.assertEqual(self.warnings("<!-- Output -> generator -> check command. -->\n"
                                       "- `src/gen/a.py` -> tools/gen.py -> python tools/gen.py --check\n"
                                       "- src/gen/** → tools/gen.py → python tools/gen.py --check\n"
                                       "Plain prose about src/gen without an arrow.\n"), [])


class CheckRedTest(FixtureCase):
    """Planted defects must turn `check` red."""

    def cyc(self, name: str = "alpha") -> Path:
        return self.root / "docs/rite/cycles" / name

    def assert_red(self, needle: str) -> None:
        errors = self.check_errors("--all")
        self.assertTrue(any(needle in e for e in errors), f"{needle!r} not in {errors}")

    def test_relative_link_in_root_absolute_repo(self):
        p = self.cyc() / "progress.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n[plan](../../../plans/PLAN-alpha.md)\n", encoding="utf-8")
        self.assert_red("must be root-absolute")

    def test_missing_anchor(self):
        add_item(self.cyc() / "04-x.md", task("ALP-TASK-04", "X", sot="/docs/plans/PLAN-alpha.md#9.9"))
        self.ok("sync", "--all")
        self.assert_red("no heading/anchor '#9.9'")

    def test_depends_on_crosses_cycle(self):
        add_item(self.cyc() / "04-x.md", task("ALP-TASK-04", "X", depends_on="[BET-TASK-01]",
                                           sot="/docs/plans/PLAN-alpha.md#1"))
        self.ok("sync", "--all")
        self.assert_red("crosses into cycle beta")

    def test_view_out_of_sync(self):
        p = self.cyc() / "01-harness.md"
        set_fields(p, {"title": "Renamed"})
        self.assert_red("out of sync")

    def test_duplicate_id(self):
        add_item(self.cyc() / "04-dup.md", task("ALP-TASK-01", "Dup", sot="/docs/plans/PLAN-alpha.md#1"))
        self.ok("sync", "--all")
        self.assert_red("duplicate ID ALP-TASK-01")

    def test_done_by_hand(self):
        p = self.cyc() / "01-harness.md"
        set_fields(p, {"status": "done"})
        self.ok("sync", "--all")
        self.assert_red("done without done_commit")

    def test_unknown_commit(self):
        p = self.cyc() / "01-harness.md"
        set_fields(p, {
            "status": "done", "done_on": "2026-01-01", "done_commit": "deadbee", "reviewed_on": "pending"})
        self.ok("sync", "--all")
        self.assert_red("is not a commit")

    def test_bad_vocabulary(self):
        p = self.cyc() / "01-harness.md"
        set_fields(p, {"status": "finished"})
        self.ok("sync", "--all")
        self.assert_red("status 'finished' not in")

    def test_phase_is_reviewable_once_done_reviewed_and_without_open_fixes(self):
        for n, item_id in enumerate(("ALP-TASK-01", "ALP-TASK-02")):
            self.fx.work_commit(f"src/{n}.py", "x\n", f"feat: {item_id}")
            self.ok("close", item_id)
        data = self.js("phase", "alpha", "--phase", "1")
        self.assertEqual((data["finished"], data["unreviewed"], data["reviewable"]),
                         (True, ["ALP-TASK-01", "ALP-TASK-02"], False))
        self.ok("mark-reviewed", "ALP-TASK-01")
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-02", "--title", "t", "--severity", "low")
        self.ok("mark-reviewed", "ALP-TASK-02", "--fixes", fix["id"])
        data = self.js("phase", "alpha", "--phase", "1")
        self.assertEqual((data["unreviewed"], data["open_fixes"], data["reviewable"]), ([], [fix["id"]], False))
        self.fx.work_commit("src/fix.py", "y\n", "fix: t")
        self.ok("close", fix["id"])
        self.assertTrue(self.js("phase", "alpha", "--phase", "1")["reviewable"])
        self.assertIn("ready for /rite:review-phase", self.ok("phase", "alpha", "--phase", "1"))
        # a document of the phase review in the cycle folder is not an item
        write(self.root / "docs/rite/cycles/alpha/phase-1-review.md", "# Phase 1 review\n")
        self.assertEqual(self.check_errors("--cycle", "alpha"), [])

    def test_phase_without_profile_entry(self):
        add_item(self.cyc() / "04-x.md", task("ALP-TASK-04", "X", phase=7, sot="/docs/plans/PLAN-alpha.md#1"))
        self.ok("sync", "--all")
        self.assert_red("no entry for phase 7")

    def test_a_phase_range_covers_every_phase_in_it(self):
        # one entry often serves phases that share their checks ("Phase 6-7")
        prof = self.root / "docs/rite/profiles/alpha.md"
        prof.write_text(prof.read_text(encoding="utf-8") + "\n### Phase 6-8 — late\n- same checks\n",
                        encoding="utf-8")
        add_item(self.cyc() / "04-x.md", task("ALP-TASK-04", "X", phase=7, sot="/docs/plans/PLAN-alpha.md#1"))
        add_item(self.cyc() / "05-y.md", task("ALP-TASK-05", "Y", phase=9, sot="/docs/plans/PLAN-alpha.md#1"))
        self.ok("sync", "--all")
        errors = self.check_errors("--all")
        self.assertFalse([e for e in errors if "phase 7" in e], errors)
        self.assertTrue([e for e in errors if "phase 9" in e], errors)

    def test_profile_over_limit(self):
        p = self.root / "docs/rite/profiles/alpha.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n" + ("pitfall line\n" * 1200), encoding="utf-8")
        self.assert_red("> [profile].max_kb")

    def test_dependency_cycle(self):
        p = self.cyc() / "01-harness.md"
        set_fields(p, {"depends_on": ["ALP-TASK-03"]})
        self.ok("sync", "--all")
        self.assert_red("dependency cycle")


class FlatLayoutTest(FixtureCase):
    layout = "flat"

    def test_flat_cycle_resolves_without_argument(self):
        self.assertEqual(self.js("resolve-cycle")["path"], "docs/tasks")
        self.fx.work_commit("a.txt", "a\n", "feat: first")
        self.ok("close", "FLT-TASK-01")
        self.assertEqual(self.js("next", "task")["id"], "FLT-TASK-02")
        self.assertEqual(self.check_errors(), [])


class LegacyLayoutTest(FixtureCase):
    layout = "legacy"

    def test_legacy_names_and_relative_links(self):
        self.assertEqual(self.check_errors(), [])
        self.fx.work_commit("tools/extract.py", "x\n", "feat: extrair tabelas")
        self.ok("close", "WTE-TASK-01")
        cyc = self.root / "docs/tasks/wte"
        body = (cyc / "01-extrair-tabelas.md").read_text(encoding="utf-8")
        self.assertIn("## Log de Execução", body)
        res = self.js("new-fix", "--origin", "WTE-TASK-01", "--title", "Tabela truncada", "--severity", "critical")
        self.assertEqual(res["id"], "CORR-WTE-001")
        text = (cyc / "CORR-WTE-001.md").read_text(encoding="utf-8")
        self.assertIn("Origin: [WTE-TASK-01](01-extrair-tabelas.md)", text)
        self.assertIn("## Log de Execução", text)
        self.assertIn("(CORR-WTE-001.md)", (cyc / "correcoes-progresso.md").read_text(encoding="utf-8"))
        self.ok("mark-reviewed", "WTE-TASK-01", "--fixes", "CORR-WTE-001")
        self.assertEqual(self.check_errors(), [])
        code, out, _ = self.fx.rite("guard", "roms/original.bin")
        self.assertEqual(code, 1)
        self.assertIn("ROMs originais", out)


class BatchCase(FixtureCase):
    def add(self, n: int, *, files: str, resources: str = "[]", deps: str = "[]", type_: str = "feature") -> str:
        item_id = f"BET-TASK-{n:02}"
        add_item(self.root / f"docs/rite/cycles/beta/{n:02}-t{n}.md",
                 task(item_id, f"T{n}", depends_on=deps, type_=type_, sot="/docs/plans/PLAN-alpha.md#1",
                      extra=f"files: {files}\nresources: {resources}\n"))
        return item_id

    def setUp(self):
        super().setUp()
        cfg = self.root / "rite.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8")
                       + '\n[resources]\nserialized = [{ name = "display", why = "one screen" }]\n', encoding="utf-8")
        remove_item(self.root / "docs/rite/cycles/beta/01-other.md")

    def plan(self, *targets: str, kind: str = "task") -> dict:
        return self.js("batch-plan", *targets, "--kind", kind, "--cycle", "beta")


class BatchPlanTest(BatchCase):
    def test_serialized_resource_splits_waves(self):
        a = self.add(1, files="[src/a.py]", resources="[display]")
        b = self.add(2, files="[src/b.py]", resources="[display]")
        c = self.add(3, files="[src/c.py]")
        data = self.plan("3")
        self.assertEqual(data["waves"], [[a, c], [b]])
        self.assertEqual(data["items"][0]["conflicts"], {b: ["resources: display"]})

    def test_file_overlap_dependency_and_closing(self):
        a = self.add(1, files="[src/lib/**]")
        b = self.add(2, files="[src/lib/x.py]")
        c = self.add(3, files="[docs/c.md]", deps="[BET-TASK-01]")
        d = self.add(4, files="[docs/d.md]", type_="closing")
        e = self.add(5, files="[docs/e.md]")
        data = self.plan(e, d, c, b, a)
        self.assertEqual(data["waves"], [[a, e], [b, c], [d]])
        conflicts = {i["id"]: i["conflicts"] for i in data["items"]}
        self.assertIn("files: src/lib/**", conflicts[a][b])
        self.assertIn("depends_on", conflicts[a][c])

    def test_default_two_and_unknown_files_run_alone(self):
        self.add(1, files="[]")
        self.add(2, files="[src/b.py]")
        self.add(3, files="[src/c.py]")
        data = self.plan()
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["waves"], [["BET-TASK-01"], ["BET-TASK-02"]])
        self.assertTrue(any("no predicted files" in w for w in data["warnings"]))

    def test_phase_selects_every_remaining_task_of_it(self):
        set_fields(self.root / "docs/rite/cycles/alpha/01-harness.md", {"files": ["src/a.py"]})
        set_fields(self.root / "docs/rite/cycles/alpha/02-report.md", {"files": ["src/b.py"]})
        data = self.js("batch-plan", "--phase", "1", "--cycle", "alpha")
        self.assertEqual((data["phase"], data["waves"]), ("1", [["ALP-TASK-01"], ["ALP-TASK-02"]]))
        code, _, err = self.fx.rite("batch-plan", "--phase", "2", "--cycle", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("no selectable task in phase 2", err)
        for n, item_id in enumerate(("ALP-TASK-01", "ALP-TASK-02")):
            self.fx.work_commit(f"src/{n}.py", "x\n", f"feat: {item_id}")
            self.ok("close", item_id)
        self.assertEqual(self.js("batch-plan", "--phase", "2", "--cycle", "alpha")["waves"], [["ALP-TASK-03"]])

    def test_phase_drops_a_task_waiting_on_a_blocked_one(self):
        self.ok("mark", "ALP-TASK-01", "blocked", "--reason", "no harness")
        code, _, err = self.fx.rite("batch-plan", "--phase", "1", "--cycle", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("ALP-TASK-01 blocked, ALP-TASK-02 pending", err)

    def test_phase_is_refused_with_targets_another_kind_or_an_unknown_phase(self):
        for args, message in ((["--phase", "9"], "its phases: 1, 2"),
                              (["--phase", "1", "2"], "exclude each other"),
                              (["--phase", "1", "--kind", "fix"], "--phase plans tasks")):
            code, _, err = self.fx.rite("batch-plan", *args, "--cycle", "alpha")
            self.assertEqual(code, 1, args)
            self.assertIn(message, err)

    def test_all_is_for_fixes_only(self):
        self.add(1, files="[src/a.py]")
        self.assertEqual(self.fx.rite("batch-plan", "all", "--cycle", "beta")[0], 1)
        for title in ("one", "two", "three"):
            self.js("new-fix", "--cycle", "beta", "--origin", "BET-TASK-01", "--title", title, "--severity", "low")
        self.assertEqual(len(self.plan("all", kind="fix")["items"]), 3)

    def test_a_path_cited_at_a_line_still_conflicts(self):
        # two fixes name one file, one of them as `grep -n` prints it: they must not share a wave
        self.add(1, files="[src/a.py]")
        ids = []
        for title, cited in (("one", "`src/shared.py:12`"), ("two", "`src/shared.py`")):
            fix_id = self.js("new-fix", "--cycle", "beta", "--origin", "BET-TASK-01", "--title", title,
                             "--severity", "low")["id"]
            path = self.root / "docs/rite/cycles/beta" / f"{fix_id}.md"
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace("## Files\n\n-\n", f"## Files\n\n- {cited}\n"), encoding="utf-8")
            ids.append(fix_id)
        data = self.plan("all", kind="fix")
        self.assertEqual([i["files"] for i in data["items"]], [["src/shared.py"], ["src/shared.py"]])
        self.assertEqual(data["waves"], [[ids[0]], [ids[1]]])
        self.assertIn("files: src/shared.py", data["items"][0]["conflicts"][ids[1]])


class ReviewBatchPlanTest(BatchCase):
    def done(self, n: int, *, files: str = "[src/x.py]", resources: str = "[]", deps: str = "[]",
             type_: str = "feature") -> str:
        item_id = f"BET-TASK-{n:02}"
        text = task(item_id, f"T{n}", depends_on=deps, type_=type_, sot="/docs/plans/PLAN-alpha.md#1",
                    status="done", extra=f"files: {files}\nresources: {resources}\n")
        text = (text.replace("done_on: null", "done_on: 2026-10-01")
                .replace("done_commit: null", "done_commit: abc1234")
                .replace("reviewed_on: null", "reviewed_on: pending"))
        add_item(self.root / f"docs/rite/cycles/beta/{n:02}-t{n}.md", text)
        return item_id

    def test_files_dependencies_and_closing_do_not_split_reviewers(self):
        # reviewers edit nothing: what serializes executors does not serialize them
        a = self.done(1, files="[src/lib/**]")
        b = self.done(2, files="[src/lib/x.py]", deps="[BET-TASK-01]")
        c = self.done(3, files="[]", type_="closing")
        self.add(4, files="[src/d.py]")  # pending: not in the queue
        data = self.plan("all", kind="review")
        self.assertEqual(data["kind"], "review")
        self.assertEqual(data["waves"], [[a, b, c]])
        self.assertEqual(data["warnings"], [])

    def test_a_serialized_resource_and_the_cap_split_waves(self):
        ids = [self.done(n, resources="[display]" if n <= 2 else "[]") for n in range(1, 6)]
        cfg = self.root / "rite.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8") + "\n[limits]\nreview_parallel = 2\n", encoding="utf-8")
        data = self.plan("all", kind="review")
        self.assertEqual(data["parallel_cap"], 2)
        self.assertEqual(data["waves"], [[ids[0], ids[2]], [ids[1], ids[3]], [ids[4]]])
        self.assertEqual(data["items"][0]["conflicts"], {ids[1]: ["resources: display"]})

    def test_named_tasks_must_await_review(self):
        a = self.done(1)
        b = self.add(2, files="[src/b.py]")
        self.assertEqual([i["id"] for i in self.plan(a, kind="review")["items"]], [a])
        code, _, err = self.fx.rite("batch-plan", b, "--kind", "review", "--cycle", "beta")
        self.assertEqual(code, 1)
        self.assertIn(f"not awaiting review: {b}", err)

    def test_an_empty_queue_selects_nothing(self):
        self.add(1, files="[src/a.py]")
        code, _, err = self.fx.rite("batch-plan", "all", "--kind", "review", "--cycle", "beta")
        self.assertEqual(code, 1)
        self.assertIn("no selectable review", err)


class TimingTest(FixtureCase):
    """Active execution time of tasks and fixes, and review time of tasks, kept in the cycle's JSON."""

    T0 = "2026-10-18T10:00:00-03:00"

    def at(self, seconds: int) -> str:
        import datetime as dt
        return (dt.datetime.fromisoformat(self.T0) + dt.timedelta(seconds=seconds)).isoformat()

    def run_at(self, seconds: int, *args) -> dict:
        from unittest import mock
        with mock.patch.dict(os.environ, {"RITE_NOW": self.at(seconds)}):
            return self.js(*args)

    def commit_at(self, seconds: int, rel: str) -> str:
        from unittest import mock
        with mock.patch.dict(os.environ, {"GIT_COMMITTER_DATE": self.at(seconds)}):
            return self.fx.work_commit(rel, "x\n", "feat: work")

    def entry(self, item_id: str) -> dict:
        state = "progress.json" if "-TASK-" in item_id else "fixes.json"
        data = json.loads((self.root / "docs/rite/cycles/alpha" / state).read_text(encoding="utf-8"))
        return next(e for e in data["tasks" if state == "progress.json" else "fixes"] if e["id"] == item_id)

    def test_a_task_counts_from_its_claim_to_its_work_commit_and_its_review(self):
        self.run_at(0, "begin", "task", "--cycle", "alpha")
        self.assertEqual(self.entry("ALP-TASK-01")["active_since"], self.at(0))
        sha = self.commit_at(90, "src/a.py")
        self.run_at(500, "finish", "ALP-TASK-01", "--sha", sha)  # a batch finishes later: the commit ends it
        e = self.entry("ALP-TASK-01")
        self.assertEqual((e["started_at"], e["active_s"], e["active_since"], e["finished_at"]),
                         (self.at(0), 90, None, self.at(90)))

        self.run_at(1000, "begin", "review", "--cycle", "alpha", "--no-claim")
        self.assertNotIn("review_started_at", self.entry("ALP-TASK-01"))
        self.run_at(1000, "begin", "review", "--cycle", "alpha")
        self.run_at(1300, "mark-reviewed", "ALP-TASK-01")
        self.assertEqual(self.entry("ALP-TASK-01")["review_s"], 300)
        self.assertEqual(self.check_errors(), [])

        stats = self.js("stats", "alpha")["durations"]
        self.assertEqual(stats["task_active_s"], {"measured": 1, "median": 90, "max": 90, "total": 90})
        self.assertEqual(stats["task_review_s"]["total"], 300)

    def test_a_pause_does_not_count_and_a_stale_fix_is_measured(self):
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T",
                      "--severity", "low")["id"]
        self.ok("commit-new", fix)
        self.run_at(0, "begin", "fix", "--cycle", "alpha", "--id", fix)
        self.run_at(60, "mark", fix, "blocked", "--reason", "no device", "--unblocked-by", "true")
        self.run_at(300, "mark", fix, "pending", "--reason", "device back")
        self.run_at(600, "begin", "fix", "--cycle", "alpha", "--id", fix)
        self.run_at(660, "mark-stale", fix, "--reason", "gone")
        e = self.entry(fix)
        self.assertEqual((e["started_at"], e["active_s"], e["finished_at"]), (self.at(0), 120, self.at(660)))

    def test_an_item_older_than_the_fields_gets_nothing_invented(self):
        set_fields(self.root / "docs/rite/cycles/alpha/01-harness.md", {"status": "in-progress"})
        sha = self.commit_at(90, "src/a.py")
        self.run_at(100, "finish", "ALP-TASK-01", "--sha", sha)
        e = self.entry("ALP-TASK-01")
        self.assertNotIn("active_s", e)
        self.assertNotIn("finished_at", e)

    def test_check_flags_a_period_left_open(self):
        self.run_at(0, "begin", "task", "--cycle", "alpha")
        set_fields(self.root / "docs/rite/cycles/alpha/01-harness.md", {"status": "pending"})
        self.assertTrue(any("active_since set but status is pending" in e for e in self.check_errors()))


class DeleteTest(FixtureCase):
    """`rite delete`: an item created by mistake goes, and its ID is never handed out again."""

    ALPHA = "docs/rite/cycles/alpha"

    def state(self, name: str = "progress.json") -> dict:
        return json.loads((self.root / self.ALPHA / name).read_text(encoding="utf-8"))

    def refused(self, *args) -> str:
        code, _, err = self.fx.rite("delete", *args)
        self.assertEqual(code, 1)
        return err

    def test_a_pending_task_goes_with_its_file_and_leaves_its_id(self):
        res = self.js("delete", "ALP-TASK-03", "--reason", "duplicate of ALP-TASK-02")
        self.assertFalse((self.root / self.ALPHA / "03-close-phase.md").exists())
        self.assertNotIn("ALP-TASK-03", [t["id"] for t in self.state()["tasks"]])
        self.assertEqual(self.state()["deleted"][0]["id"], "ALP-TASK-03")
        self.assertEqual(self.log(1), ["chore(rite): delete ALP-TASK-03 (duplicate of ALP-TASK-02)"])
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        self.assertEqual(res["commit"], self.fx.git("rev-parse", "--short", "HEAD").strip())
        self.assertEqual(self.check_errors(), [])
        again = self.js("new-task", "--cycle", "alpha", "--title", "Again", "--type", "feature",
                        "--phase", "2", "--source-of-truth", "/docs/plans/PLAN-alpha.md#3")
        self.assertEqual(again["id"], "ALP-TASK-04")

    def test_work_already_done_or_started_is_given_up_not_deleted(self):
        self.js("begin", "task", "--cycle", "alpha")
        self.assertIn("mark it skipped", self.refused("ALP-TASK-01", "--reason", "x"))
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T",
                      "--severity", "low")["id"]
        self.ok("commit-new", fix)
        self.ok("mark-stale", fix, "--reason", "gone")
        self.assertIn("mark-stale it", self.refused(fix, "--reason", "x"))

    def test_dependents_detach_but_an_origin_and_a_link_always_block(self):
        err = self.refused("ALP-TASK-02", "--reason", "x")
        self.assertIn("ALP-TASK-03 depends_on ALP-TASK-02", err)
        plan = self.js("delete", "ALP-TASK-02", "--dry-run")
        self.assertFalse(plan["eligible"])
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-02", "--title", "T",
                      "--severity", "low")["id"]
        self.ok("commit-new", fix)
        self.assertIn(f"{fix} has origin ALP-TASK-02", self.refused("ALP-TASK-02", "--reason", "x", "--detach"))
        self.js("delete", fix, "--reason", "opened by mistake")  # never committed work: it goes first

        note = self.root / self.ALPHA / "01-harness.md"
        note.write_text(note.read_text(encoding="utf-8") + "\nSee [the report](02-report.md).\n", encoding="utf-8")
        self.assertIn(f"{self.ALPHA}/01-harness.md:", self.refused("ALP-TASK-02", "--reason", "x", "--detach"))
        note.write_text(note.read_text(encoding="utf-8").replace("See [the report](02-report.md).", ""),
                        encoding="utf-8")
        self.fx.git("commit", "-qam", "docs: drop link")

        self.js("delete", "ALP-TASK-02", "--reason", "merged into ALP-TASK-01", "--detach")
        self.assertEqual(next(t for t in self.state()["tasks"] if t["id"] == "ALP-TASK-03")["depends_on"], [])
        self.assertEqual(self.check_errors(), [])

    def test_a_fix_never_committed_is_removed_and_its_number_kept(self):
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T",
                      "--severity", "low")["id"]
        self.js("delete", fix, "--reason", "created by mistake")
        self.assertEqual(self.state("fixes.json")["deleted"][0]["id"], fix)
        nxt = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "U",
                      "--severity", "low")["id"]
        self.assertNotEqual(nxt, fix)

    def test_a_local_cycle_writes_and_commits_nothing(self):
        set_fields(self.root / self.ALPHA / "progress.md", {"local": True})
        res = self.js("delete", "ALP-TASK-03", "--reason", "dup")
        self.assertIsNone(res["commit"])
        self.assertFalse((self.root / self.ALPHA / "03-close-phase.md").exists())

    def test_a_reason_is_required_and_check_flags_a_deleted_id_reused(self):
        self.assertIn("needs --reason", self.refused("ALP-TASK-03"))
        self.js("delete", "ALP-TASK-03", "--reason", "dup")
        data = self.state()
        data["deleted"].append({"id": "ALP-TASK-01", "kind": "task", "reason": "x"})
        (self.root / self.ALPHA / "progress.json").write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(any("ALP-TASK-01 is listed as deleted" in e for e in self.check_errors()))


class HookTest(FixtureCase):
    def hook(self, script: str, event: dict) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(ROOT / "hooks" / script)], input=json.dumps(event),
                              capture_output=True, text=True, encoding="utf-8")

    def test_guard_blocks_read_only_and_generated(self):
        ev = {"cwd": str(self.root), "tool_name": "Write", "tool_input": {"file_path": "vendor/lib.js"}}
        res = self.hook("guard.py", ev)
        self.assertEqual(res.returncode, 2)
        self.assertIn("read-only", res.stderr)
        ev["tool_input"] = {"file_path": str(self.root / "src/gen/out.py")}
        res = self.hook("guard.py", ev)
        self.assertEqual(res.returncode, 2)
        self.assertIn("tools/gen.py", res.stderr)
        ev["tool_input"] = {"file_path": str(self.root / "src/app.py")}
        self.assertEqual(self.hook("guard.py", ev).returncode, 0)

    def test_guard_is_inert_without_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = {"cwd": tmp, "tool_name": "Write", "tool_input": {"file_path": "vendor/x"}}
            self.assertEqual(self.hook("guard.py", ev).returncode, 0)

    def test_stop_check_warns_only_when_enabled(self):
        p = self.root / "docs/rite/cycles/alpha/01-harness.md"
        set_fields(p, {"title": "Drift"})
        ev = {"cwd": str(self.root)}
        self.assertEqual(self.hook("stop_check.py", ev).stdout, "")
        cfg = self.root / "rite.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8") + "\n[hooks]\nstop_check = true\n", encoding="utf-8")
        res = self.hook("stop_check.py", ev)
        self.assertEqual(res.returncode, 0)
        self.assertIn("out of sync", json.loads(res.stdout)["systemMessage"])

    def test_commit_new(self):
        res = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T", "--severity", "low")
        self.ok("commit-new", res["id"])
        self.assertEqual(self.log(1), [f"chore(rite): open {res['id']}"])
        self.assertEqual(self.fx.git("status", "--porcelain"), "")


class ComposeTest(FixtureCase):
    """begin / gates / sweep / finish: one call where the rite used to spend several turns."""

    def test_begin_takes_the_item_and_answers_the_first_turn(self):
        data = self.js("begin", "task", "--cycle", "alpha")
        self.assertEqual(data["item"]["id"], "ALP-TASK-01")
        self.assertEqual(data["item"]["status"], "in-progress")
        self.assertTrue(data["taken"])
        self.assertEqual(data["item"]["source_of_truth"], "/docs/plans/PLAN-alpha.md#2.1")
        self.assertEqual(data["paths"]["profile"], "docs/rite/profiles/alpha.md")
        self.assertEqual(data["commit"]["trailers"], ["Refs: ALP-TASK-01"])
        self.assertIs(data["commit"]["co_author_footer"], True)
        self.assertEqual(data["config"]["read_only"], ["vendor/**"])
        self.assertTrue(data["config"]["generated"][0]["generator"])
        self.assertIsInstance(data["repo_kb"], int)

        again = self.js("begin", "task", "--cycle", "alpha")  # idempotent
        self.assertEqual(again["item"]["id"], "ALP-TASK-01")
        self.assertFalse(again["taken"])
        self.assertEqual(self.fx.git("status", "--porcelain").count("progress.json"), 1)

    def test_session_language_reaches_every_entry_point(self):
        # every command starts from begin, resolve-cycle or status: each one carries the reply language
        def seen() -> list[str]:
            return [self.js("begin", "task", "--cycle", "alpha")["config"]["languages"]["session_language"],
                    self.js("resolve-cycle", "alpha")["session_language"],
                    self.js("status", "--all")["session_language"]]
        self.assertEqual(seen(), ["", "", ""])
        toml = self.root / "rite.toml"
        toml.write_text(toml.read_text(encoding="utf-8").replace(
            'name = "fixture-subfolder"', 'name = "fixture-subfolder"\nsession_language = "pt-BR"'),
            encoding="utf-8", newline="\n")
        self.assertEqual(seen(), ["pt-BR", "pt-BR", "pt-BR"])

    def test_begin_no_claim_leaves_the_item_pending(self):
        # a run that only plans must not decide what the next run picks: in-progress resumes first
        fix_id = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T",
                         "--severity", "low")["id"]
        self.ok("commit-new", fix_id)
        path = self.root / "docs/rite/cycles/alpha" / f"{fix_id}.md"
        before = path.read_bytes()
        data = self.js("begin", "fix", "--cycle", "alpha", "--no-claim")
        self.assertEqual(data["item"]["id"], fix_id)
        self.assertEqual(data["item"]["status"], "pending")
        self.assertFalse(data["taken"])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

        taken = self.js("begin", "fix", "--cycle", "alpha")
        self.assertEqual(taken["item"]["id"], fix_id)
        self.assertTrue(taken["taken"])
        self.assertEqual({k: v for k, v in data.items() if k not in ("item", "taken")},
                         {k: v for k, v in taken.items() if k not in ("item", "taken")})

    def test_begin_named_item_and_refusals(self):
        data = self.js("begin", "task", "--cycle", "alpha", "--id", "ALP-TASK-01")
        self.assertEqual(data["reason"], "named explicitly")
        code, _, err = self.fx.rite("begin", "task", "--cycle", "alpha", "--id", "ALP-TASK-02")
        self.assertEqual(code, 1)
        self.assertIn("waits for ALP-TASK-01", err)
        code, _, err = self.fx.rite("begin", "fix", "--cycle", "alpha", "--id", "ALP-TASK-01")
        self.assertEqual(code, 1)
        self.assertIn("is a task", err)
        code, out, _ = self.fx.rite("begin", "review", "--cycle", "alpha", "--json")
        self.assertEqual(code, 1)  # nothing to review yet
        self.assertIsNone(json.loads(out)["item"])

    def test_gates_pass_fail_and_truncation(self):
        gates_section = '## Gates\n\n- `python -c "print(7)"`\n\n## Confirmed decisions'
        write(self.root / "docs/rite/profiles/alpha.md",
              PROFILE.format(cycle="alpha").replace("## Confirmed decisions", gates_section))
        data = self.js("gates", "--cycle", "alpha")
        self.assertTrue(data["passed"])
        self.assertEqual(data["gates"][0]["command"], 'python -c "print(7)"')
        self.assertIn("7", data["gates"][0]["output"])

        cfg = self.root / "rite.toml"
        red = '\n[gates]\nglobal = ["python -c \\"import sys; sys.exit(\'boom\')\\""]\n'
        cfg.write_text(cfg.read_text(encoding="utf-8") + red, encoding="utf-8", newline="\n")
        code, out, _ = self.fx.rite("gates", "--cycle", "alpha", "--json")
        self.assertEqual(code, 1)
        failing = json.loads(out)["gates"][0]
        self.assertFalse(failing["passed"])
        self.assertIn("boom", failing["output"])  # a red gate keeps its whole output

    def test_gates_run_in_bash_unless_the_project_says_system(self):
        cfg = self.root / "rite.toml"
        base = cfg.read_text(encoding="utf-8")
        # POSIX quoting: true only when bash parses it
        posix = r'''
[gates]
global = ["test \"$(echo 'a  b')\" = \"a  b\""]
'''
        cfg.write_text(base + posix, encoding="utf-8", newline="\n")
        code, out, err = self.fx.rite("gates", "--cycle", "alpha", "--json")
        data = json.loads(out)
        if data["shell"] == "system":
            self.skipTest("no bash on this machine")
        self.assertEqual((code, data["passed"]), (0, True), err + out)
        cfg.write_text(base + posix + 'shell = "system"\n', encoding="utf-8", newline="\n")
        code, out, _ = self.fx.rite("gates", "--cycle", "alpha", "--json")
        self.assertEqual(json.loads(out)["shell"], "system")
        if sys.platform == "win32":  # the control: cmd.exe reads the same gate as text, and fails
            self.assertEqual(code, 1)
        cfg.write_text(base + '\n[gates]\nshell = "zsh"\n', encoding="utf-8", newline="\n")
        code, _, err = self.fx.rite("status")
        self.assertEqual(code, 1)
        self.assertIn("shell", err)

    def test_sweep_finds_mentions_outside_the_item(self):
        write(self.root / "docs/rite/cycles/alpha/03-close-phase.md",
              (self.root / "docs/rite/cycles/alpha/03-close-phase.md").read_text(encoding="utf-8")
              + "\nMentions card_diff() here.\n")
        data = self.js("sweep", "--terms", "card_diff,absent_term", "--cycle", "alpha",
                       "--id", "ALP-TASK-01")
        hits = data["results"]["card_diff"]["hits"]
        self.assertTrue(any(h["file"].endswith("03-close-phase.md") for h in hits), hits)
        self.assertEqual(data["results"]["absent_term"]["hits"], [])

    def test_finish_closes_checks_and_names_the_next_item(self):
        self.js("begin", "task", "--cycle", "alpha")
        self.fx.work_commit("src/a.py", "a\n", "feat: harness")
        data = self.js("finish", "ALP-TASK-01", "--cycle", "alpha")
        self.assertEqual(data["closed"]["done_commit"], self.fx.git("rev-parse", "--short", "HEAD~1").strip())
        self.assertEqual(data["check"]["errors"], [])
        self.assertEqual((data["next"]["kind"], data["next"]["id"]), ("review", "ALP-TASK-01"))
        self.assertEqual(self.log(1), ["chore(rite): close ALP-TASK-01"])
        self.assertEqual(data["pushed"], [])

    def push_after_each_item(self) -> None:
        cfg = self.root / "rite.toml"
        cfg.write_text(cfg.read_text(encoding="utf-8") + '\n[commit]\npush = "after-each-item"\n',
                       encoding="utf-8")

    def test_finish_pushes_when_configured(self):
        with tempfile.TemporaryDirectory() as bare:
            subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
            self.fx.git("remote", "add", "origin", bare)
            self.fx.git("push", "-q", "-u", "origin", "HEAD")
            self.push_after_each_item()
            self.js("begin", "task", "--cycle", "alpha")
            self.fx.work_commit("src/a.py", "a\n", "feat: harness")
            data = self.js("finish", "ALP-TASK-01", "--cycle", "alpha")
            self.assertEqual(data["pushed"], [{"repo": ".", "ok": True, "error": None, "skipped": None}])
            remote = subprocess.run(["git", "-C", bare, "log", "-2", "--format=%s"], check=True,
                                    capture_output=True, text=True).stdout.splitlines()
            self.assertEqual(remote, ["chore(rite): close ALP-TASK-01", "feat: harness"])

    def test_a_repository_without_remote_is_skipped(self):
        self.push_after_each_item()  # no remote at all
        self.js("begin", "task", "--cycle", "alpha")
        self.fx.work_commit("src/a.py", "a\n", "feat: harness")
        data = self.js("finish", "ALP-TASK-01", "--cycle", "alpha")
        self.assertEqual(data["closed"]["id"], "ALP-TASK-01")
        self.assertEqual(data["pushed"], [{"repo": ".", "ok": True, "error": None, "skipped": "no remote"}])
        self.assertEqual(self.log(1), ["chore(rite): close ALP-TASK-01"])

    def test_a_repository_with_a_remote_still_fails_its_push(self):
        self.fx.git("remote", "add", "origin", str(self.root / "no-such-remote"))
        self.push_after_each_item()
        self.js("begin", "task", "--cycle", "alpha")
        self.fx.work_commit("src/a.py", "a\n", "feat: harness")
        [push] = self.js("finish", "ALP-TASK-01", "--cycle", "alpha")["pushed"]
        self.assertFalse(push["ok"])
        self.assertIsNone(push["skipped"])
        self.assertIn("git push", push["error"])

    def new_fix(self) -> str:
        return self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "T",
                       "--severity", "low")["id"]

    def test_commit_new_does_not_push_by_default(self):
        data = self.js("commit-new", self.new_fix(), "--cycle", "alpha")
        self.assertEqual(data["pushed"], [])

    def test_commit_new_pushes_when_configured(self):
        with tempfile.TemporaryDirectory() as bare:
            subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
            self.fx.git("remote", "add", "origin", bare)
            self.fx.git("push", "-q", "-u", "origin", "HEAD")
            self.push_after_each_item()
            self.fx.git("commit", "-q", "-am", "chore: push after each item")
            fix_id = self.new_fix()
            data = self.js("commit-new", fix_id, "--cycle", "alpha")
            self.assertEqual(data["pushed"], [{"repo": ".", "ok": True, "error": None, "skipped": None}])
            remote = subprocess.run(["git", "-C", bare, "log", "-1", "--format=%s"], check=True,
                                    capture_output=True, text=True).stdout.splitlines()
            self.assertEqual(remote, [f"chore(rite): open {fix_id}"])
            self.assertNotIn("ahead", self.fx.git("status", "-sb"))

    def test_commit_new_skips_a_repository_without_remote(self):
        self.push_after_each_item()  # no remote at all
        fix_id = self.new_fix()
        data = self.js("commit-new", fix_id, "--cycle", "alpha")
        [push] = data["pushed"]
        self.assertEqual((push["ok"], push["skipped"]), (True, "no remote"))
        self.assertEqual(self.log(1), [f"chore(rite): open {fix_id}"])


class DependsOnTest(FixtureCase):
    """`rite set --depends-on`: a closing task grows with its phase (#7)."""

    def warnings(self) -> list[str]:
        _, out, _ = self.fx.rite("check", "--all", "--json")
        return [f["message"] for f in json.loads(out)["findings"] if f["level"] == "warn"]

    def test_a_closing_task_covers_a_task_added_after_it(self):
        new = self.js("new-task", "--cycle", "alpha", "--title", "Measured later", "--type", "tool",
                      "--phase", "2", "--depends-on", "ALP-TASK-01",
                      "--source-of-truth", "/docs/plans/PLAN-alpha.md#3")["id"]
        self.assertIn(f"closing task ALP-TASK-03 does not depend on {new} of phase 2 "
                      f"(rite set ALP-TASK-03 --depends-on ALP-TASK-02,{new})", self.warnings())
        res = self.js("set", "ALP-TASK-03", "--depends-on", "ALP-TASK-02", "--depends-on", new)
        self.assertEqual(res["depends_on"], ["ALP-TASK-02", new])
        self.assertEqual(fields(self.root / "docs/rite/cycles/alpha/03-close-phase.md")["depends_on"],
                         ["ALP-TASK-02", new])
        self.assertFalse([w for w in self.warnings() if "closing task" in w])
        self.assertEqual(self.check_errors("--all"), [])

    def test_a_dependency_through_another_task_covers_the_phase(self):
        self.assertFalse([w for w in self.warnings() if "closing task" in w])

    def add_phase_2_task(self, depends_on: str) -> str:
        return self.js("new-task", "--cycle", "alpha", "--title", "Added later", "--type", "tool",
                       "--phase", "2", "--depends-on", depends_on,
                       "--source-of-truth", "/docs/plans/PLAN-alpha.md#3")["id"]

    def test_a_task_that_waits_on_the_closing_task_is_not_left_out(self):
        self.add_phase_2_task("ALP-TASK-03")  # covering it would close a loop (#9)
        self.assertFalse([w for w in self.warnings() if "closing task" in w])

    def test_a_closing_task_that_already_ran_is_not_warned_about(self):
        self.fx.work_commit("src/close.py", "c\n", "chore: close phase")
        self.ok("close", "ALP-TASK-03")
        self.add_phase_2_task("ALP-TASK-01")  # `rite set` refuses a done item: nothing could clear it
        self.assertFalse([w for w in self.warnings() if "closing task" in w])

    def test_refusals(self):
        for deps, msg in ((["ALP-TASK-01"], "cannot depend on itself"),
                          (["ALP-TASK-99"], "is not an item of cycle alpha"),
                          (["ALP-TASK-03"], "ALP-TASK-01 -> ALP-TASK-03 -> ALP-TASK-02 -> ALP-TASK-01")):
            code, _, err = self.fx.rite("set", "ALP-TASK-01", "--depends-on", ",".join(deps))
            self.assertEqual(code, 1, deps)
            self.assertIn(msg, err)
        self.fx.work_commit("src/a.py", "a\n", "feat: a")
        self.ok("close", "ALP-TASK-01")
        code, _, err = self.fx.rite("set", "ALP-TASK-01", "--depends-on", "")
        self.assertEqual(code, 1)
        self.assertIn("is done", err)

    def test_an_empty_value_clears_the_list(self):
        self.assertEqual(self.js("set", "ALP-TASK-02", "--depends-on", "")["depends_on"], [])
        self.assertEqual(self.check_errors("--all"), [])


class NoConfigTest(unittest.TestCase):
    def test_exit_code_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = rite(Path(tmp), "status")
        self.assertEqual(code, 3)
        self.assertIn("no rite.toml", err)

    def test_bad_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(Path(tmp) / "rite.toml", "[paths]\nlink_style = \"weird\"\n[bogus]\n")
            code, _, err = rite(Path(tmp), "status")
        self.assertEqual(code, 1)
        self.assertIn("link_style", err)
        self.assertIn("unknown section [bogus]", err)

class TokensTest(unittest.TestCase):
    """`rite tokens` is the token report, run without a rite.toml."""

    def test_same_numbers_as_the_tool(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import token_report
        with tempfile.TemporaryDirectory() as tmp:
            transcripts = Path(tmp) / "projects"
            write(transcripts / "s.jsonl", "\n".join(json.dumps(e) for e in [
                {"type": "user", "message": {"content": "<command-name>/rite:review</command-name>"}},
                {"type": "assistant", "message": {"id": "m1", "content": [], "usage": {
                    "input_tokens": 3, "cache_creation_input_tokens": 40, "output_tokens": 7}}},
            ]))
            code, out, _ = rite(Path(tmp), "tokens", "--dir", str(transcripts), "--json")
            self.assertEqual(code, 0)
            direct = io.StringIO()
            with contextlib.redirect_stdout(direct):
                self.assertEqual(token_report.main(["--dir", str(transcripts), "--json"]), 0)
        self.assertEqual(json.loads(out), json.loads(direct.getvalue()))
        self.assertEqual(json.loads(out)["groups"]["/rite:review"]["billed"], 50)

    def test_axes_and_filters_reach_the_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcripts = Path(tmp) / "projects"
            for name in ("keep", "skip"):
                write(transcripts / name / "s.jsonl", "\n".join(json.dumps(e) for e in [
                    {"type": "user", "timestamp": "2026-09-20T10:00:00Z", "sessionId": name,
                     "message": {"content": "a plain prompt"}},
                    {"type": "assistant", "message": {"id": "m1", "content": [], "usage": {"output_tokens": 7}}},
                ]))
            report = Path(tmp) / "usage.md"
            code, out, _ = rite(Path(tmp), "tokens", "--dir", str(transcripts), "--project", "*keep*",
                                "--by", "day", "--since", "2026-09-20", "--markdown", str(report), "--json")
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual((data["by"], data["invocations"], list(data["groups"])), ("day", 1, ["2026-09-20"]))
            self.assertIn("# Token report", report.read_text(encoding="utf-8"))
            os.utime(transcripts / "skip" / "s.jsonl", (2_000_000_000, 2_000_000_000))
            code, out, _ = rite(Path(tmp), "tokens", "--dir", str(transcripts), "--latest", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["window"]["projects"], 1)
            self.assertTrue(json.loads(out)["window"]["latest"])

    def test_nothing_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = rite(Path(tmp), "tokens", "--dir", tmp)
        self.assertEqual(code, 2)
        self.assertIn("no invocation", err)

    def test_suggest_limits_reaches_the_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcripts = Path(tmp) / "t"
            write(transcripts / "s.jsonl", json.dumps(
                {"type": "user", "message": {"content": "<command-name>/rite:review</command-name>"}}))
            code, out, _ = rite(Path(tmp), "tokens", "--dir", str(transcripts), "--suggest-limits", "--json")
        self.assertEqual(code, 2)  # a review is no fix-all: too little to suggest, and said so
        self.assertIn("no /rite:fix-all invocation in the window", json.loads(out)["insufficient"])


if __name__ == "__main__":
    unittest.main()
