"""A close whose bookkeeping commit failed after the state was written can be run again."""

from __future__ import annotations

import json
import os
import unittest

from fixtures import Fixture, fields


@unittest.skipUnless(os.name == "posix", "the failing hook is a shell script")
class ResumeCloseTest(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture("subfolder")
        self.cyc = self.fx.root / "docs/rite/cycles/alpha"
        self.hook = self.fx.root / ".git/hooks/pre-commit"

    def tearDown(self):
        self.fx.cleanup()

    def refuse_commits(self) -> None:
        self.hook.parent.mkdir(parents=True, exist_ok=True)
        self.hook.write_text("#!/bin/sh\necho 'hook says no' >&2\nexit 1\n", encoding="utf-8")
        self.hook.chmod(0o755)

    def test_the_same_close_finishes_what_the_failed_commit_left(self):
        sha = self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        self.refuse_commits()
        code, _, err = self.fx.rite("finish", "ALP-TASK-01")
        self.assertEqual(code, 1)
        self.assertIn("hook says no", err)
        self.assertEqual(fields(self.cyc / "01-harness.md")["status"], "done")  # written, not committed
        self.assertNotEqual(self.fx.git("status", "--porcelain"), "")

        self.hook.unlink()
        code, out, err = self.fx.rite("finish", "ALP-TASK-01", "--json")
        self.assertEqual(code, 0, err + out)
        res = json.loads(out)["closed"]
        self.assertTrue(res["resumed"])
        self.assertEqual(res["done_commit"], sha)
        self.assertEqual(self.fx.git("log", "-1", "--format=%s").strip(), "chore(rite): close ALP-TASK-01")
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        # once committed there is nothing to resume: closing again is refused as before
        self.assertEqual(self.fx.rite("finish", "ALP-TASK-01")[0], 1)

    def test_another_commit_is_not_taken_for_the_same_close(self):
        self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        self.refuse_commits()
        self.assertEqual(self.fx.rite("close", "ALP-TASK-01")[0], 1)
        self.hook.unlink()
        self.fx.work_commit("src/other.py", "y = 1\n", "feat: other")
        code, _, err = self.fx.rite("close", "ALP-TASK-01")
        self.assertEqual(code, 1)
        self.assertIn("only pending/in-progress items can be closed", err)


if __name__ == "__main__":
    unittest.main()
