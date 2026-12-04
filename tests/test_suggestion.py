"""`rite status --json`: the suggestion names its command, the item, the phase and the arguments."""

from __future__ import annotations

import json
import unittest

from fixtures import Fixture


class SuggestionTest(unittest.TestCase):
    """alpha: ALP-TASK-01 and -02 in phase 1, the closing ALP-TASK-03 (after -02) in phase 2."""

    def setUp(self):
        self.fx = Fixture("subfolder")

    def tearDown(self):
        self.fx.cleanup()

    def js(self, *args) -> dict:
        code, out, err = self.fx.rite(*args, "--json")
        self.assertEqual(code, 0, err + out)
        return json.loads(out)

    def suggestion(self) -> dict:
        return next(c for c in self.js("status", "--all")["cycles"] if c["cycle"] == "alpha")["suggestion"]

    def close(self, item_id: str) -> None:
        self.fx.work_commit(f"src/{item_id}.py", "x\n", f"feat: {item_id}")
        self.assertEqual(self.fx.rite("close", item_id)[0], 0)

    def test_execute_names_the_task_its_phase_and_the_cycle(self):
        s = self.suggestion()
        self.assertEqual((s["command"], s["id"], s["phase"], s["args"]),
                         ("execute", "ALP-TASK-01", "1", ["alpha"]))

    def test_fix_takes_the_phase_of_its_root_task_through_fixes_of_fixes(self):
        self.close("ALP-TASK-01")
        first = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "a",
                        "--severity", "high")["id"]
        self.assertEqual(self.fx.rite("mark", first, "blocked", "--reason", "r", "--unblocked-by", "true")[0], 0)
        second = self.js("new-fix", "--cycle", "alpha", "--origin", first, "--title", "b",
                         "--severity", "critical")["id"]
        s = self.suggestion()
        self.assertEqual((s["command"], s["id"], s["phase"], s["args"]), ("fix", second, "1", ["alpha"]))

    def test_fix_load_counts_per_root_task_only_while_fixes_are_open(self):
        self.close("ALP-TASK-01")
        new = lambda origin: self.js("new-fix", "--cycle", "alpha", "--origin", origin, "--title", "t",  # noqa: E731
                                     "--severity", "low")["id"]
        first = new("ALP-TASK-01")
        second = new(first)
        third = new(second)
        status = next(c for c in self.js("status", "--all")["cycles"] if c["cycle"] == "alpha")
        self.assertEqual(status["fix_load"], {"ALP-TASK-01": {"total": 3, "open": 3, "depth": 3}})
        for fix in (first, second):
            self.assertEqual(self.fx.rite("mark-stale", fix, "--reason", "gone", "--no-commit")[0], 0)
        status = next(c for c in self.js("status", "--all")["cycles"] if c["cycle"] == "alpha")
        self.assertEqual(status["fix_load"], {"ALP-TASK-01": {"total": 3, "open": 1, "depth": 3}})
        self.assertEqual(self.fx.rite("mark-stale", third, "--reason", "gone", "--no-commit")[0], 0)
        status = next(c for c in self.js("status", "--all")["cycles"] if c["cycle"] == "alpha")
        self.assertEqual(status["fix_load"], {})

    def test_review_names_the_first_task_of_the_queue(self):
        for item_id in ("ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"):
            self.close(item_id)
        s = self.suggestion()
        self.assertEqual((s["command"], s["id"], s["phase"]), ("review", "ALP-TASK-01", "1"))

    def test_a_blocked_task_is_the_argument_not_a_phrase_in_the_reason(self):
        for item_id in ("ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"):
            self.assertEqual(self.fx.rite("mark", item_id, "blocked", "--reason", "no emulator")[0], 0)
        s = self.suggestion()
        self.assertEqual((s["command"], s["id"], s["args"]), ("execute", "ALP-TASK-01", ["ALP-TASK-01"]))

    def test_a_command_on_the_whole_cycle_has_no_item(self):
        for item_id in ("ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"):
            self.close(item_id)
            self.assertEqual(self.fx.rite("mark-reviewed", item_id)[0], 0)
        s = self.suggestion()
        self.assertEqual((s["command"], s["id"], s["phase"], s["args"]), ("close-cycle", None, None, ["alpha"]))


if __name__ == "__main__":
    unittest.main()
