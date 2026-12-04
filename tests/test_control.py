"""`rite control`: a done criterion that passed before the work measures nothing."""

from __future__ import annotations

import json
import os
import unittest

from fixtures import Fixture


@unittest.skipUnless(os.name == "posix", "the criteria are shell commands")
class ControlTest(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture("subfolder")
        self.addCleanup(self.fx.cleanup)
        self.task = self.fx.root / "docs/rite/cycles/alpha/01-harness.md"

    def criteria(self, *bullets: str) -> None:
        text = self.task.read_text(encoding="utf-8")
        head, _, rest = text.partition("## Done criteria")
        tail = rest[rest.index("\n## "):] if "\n## " in rest else ""
        self.task.write_text(head + "## Done criteria\n\n" + "".join(f"- [ ] {b}\n" for b in bullets) + tail,
                             encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "docs: criteria")

    def test_a_criterion_green_before_the_work_is_weak(self):
        self.criteria("`test -f src/harness.py` — the harness exists", "`test -f rite.toml` — configured",
                      "`cat src/harness.py` prints the harness", "reads well")
        self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        self.assertEqual(self.fx.rite("finish", "ALP-TASK-01")[0], 0)
        code, out, err = self.fx.rite("control", "ALP-TASK-01", "--json")
        data = json.loads(out)
        self.assertEqual(code, 1, err)
        self.assertEqual([c["verdict"] for c in data["criteria"]], ["measures", "weak", "measures", "undecided"])
        self.assertEqual(data["weak"], ["`test -f rite.toml` — configured"])

    def test_a_criterion_whose_output_changed_is_not_weak(self):
        (self.fx.root / "src").mkdir(exist_ok=True)
        self.fx.work_commit("src/harness.py", "x = 0\n", "chore: stub")
        self.criteria("`cat src/harness.py` prints `x = 1`")
        self.fx.work_commit("src/harness.py", "x = 1\n", "feat: harness")
        self.assertEqual(self.fx.rite("finish", "ALP-TASK-01")[0], 0)
        code, out, _ = self.fx.rite("control", "ALP-TASK-01", "--json")
        self.assertEqual((code, json.loads(out)["criteria"][0]["verdict"]), (0, "changed"))

    def test_control_is_for_a_task_closed_as_done(self):
        code, _, err = self.fx.rite("control", "ALP-TASK-01")
        self.assertEqual(code, 1)
        self.assertIn("closed as done", err)

    def test_check_warns_of_a_criterion_with_no_command(self):
        self.criteria("`test -f src/harness.py` — the harness exists", "the code reads well")
        _, out, _ = self.fx.rite("check", "--json")
        warned = [f for f in json.loads(out)["findings"] if "names no command" in f["message"]]
        # the other tasks of the fixture say "it works": warned of too, the one with a command is not
        self.assertEqual(len([w for w in warned if "the code reads well" in w["message"]]), 1)
        self.assertFalse([w for w in warned if "harness exists" in w["message"]])


if __name__ == "__main__":
    unittest.main()
