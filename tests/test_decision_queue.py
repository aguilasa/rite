"""The decision queue: a question nobody can answer now is kept, blocks its item, and is answered later."""

from __future__ import annotations

import json
import unittest

from fixtures import Fixture, fields


class DecisionQueueTest(unittest.TestCase):
    """alpha: ALP-TASK-01 and -02 in phase 1, the closing ALP-TASK-03 (after -02) in phase 2."""

    def setUp(self):
        self.fx = Fixture("subfolder")
        self.cyc = self.fx.root / "docs/rite/cycles/alpha"

    def tearDown(self):
        self.fx.cleanup()

    def js(self, *args) -> dict:
        code, out, err = self.fx.rite(*args, "--json")
        self.assertEqual(code, 0, err + out)
        return json.loads(out)

    def status(self) -> dict:
        return next(c for c in self.js("status", "--all")["cycles"] if c["cycle"] == "alpha")

    def ask(self, *extra) -> dict:
        return self.js("decision", "new", "--cycle", "alpha", "--question", "Defer it?", "--option", "Fix now",
                       "--option", "Defer", "--recommended", "Fix now", *extra)

    def fix(self, severity="low") -> str:
        fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t",
                      "--severity", severity)["id"]
        self.assertEqual(self.fx.rite("commit-new", fix)[0], 0)
        return fix

    def log(self, n=1) -> list[str]:
        return self.fx.git("log", f"-{n}", "--format=%s").splitlines()

    def test_a_question_is_queued_committed_and_listed(self):
        d = self.ask("--item", "ALP-TASK-01", "--kind", "defer", "--context", "out of scope")
        self.assertEqual((d["id"], d["status"], d["blocks"]), ("DEC-ALP-001", "open", False))
        self.assertEqual(self.log(), ["chore(rite): ask DEC-ALP-001"])
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        listed = self.js("decision", "list", "--cycle", "alpha")
        self.assertEqual((listed["open"], [x["id"] for x in listed["decisions"]]), (1, ["DEC-ALP-001"]))
        self.assertEqual(self.status()["open_decisions"], ["DEC-ALP-001"])
        self.assertEqual(self.ask()["id"], "DEC-ALP-002")  # numbers are never reused

    def test_a_question_needs_two_options_and_a_known_item(self):
        for args in (("--question", "q", "--option", "only"),
                     ("--question", "q", "--option", "a", "--option", "a"),
                     ("--question", "q", "--option", "a", "--option", "b", "--recommended", "c"),
                     ("--question", "q", "--option", "a", "--option", "b", "--item", "NOPE"),
                     ("--question", "q", "--option", "a", "--option", "b", "--block")):
            code, _, err = self.fx.rite("decision", "new", "--cycle", "alpha", *args)
            self.assertEqual(code, 1, args)
            self.assertIn("rite:", err)
        self.assertFalse((self.cyc / "decisions.json").exists())

    def test_blocking_a_task_and_answering_puts_it_back(self):
        d = self.ask("--item", "ALP-TASK-01", "--block")
        self.assertEqual(fields(self.cyc / "01-harness.md")["status"], "blocked")
        self.assertIn("awaits decision DEC-ALP-001", (self.cyc / "01-harness.md").read_text(encoding="utf-8"))
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        self.assertEqual(self.fx.rite("decision", "check", d["id"], "--cycle", "alpha")[0], 1)

        res = self.js("decision", "answer", d["id"], "--cycle", "alpha", "--answer", "Defer", "--note", "next cycle")
        self.assertEqual((res["status"], res["answer"], res["unblocked"]), ("answered", "Defer", "ALP-TASK-01"))
        self.assertEqual(fields(self.cyc / "01-harness.md")["status"], "pending")
        self.assertEqual(self.log(), ["chore(rite): decide DEC-ALP-001"])
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        self.assertEqual(self.fx.rite("decision", "check", d["id"], "--cycle", "alpha")[0], 0)
        self.assertEqual(self.status()["open_decisions"], [])
        # answered once: a second answer is refused, the first stays
        self.assertEqual(self.fx.rite("decision", "answer", d["id"], "--cycle", "alpha", "--answer", "Fix now")[0], 1)
        # whoever works the item next reads the answer
        context = self.fx.rite("context", "ALP-TASK-01")[1]
        self.assertIn("answer: Defer — next cycle", context)

    def test_a_blocked_fix_names_the_decision_as_its_exit_test(self):
        fix = self.fix()
        d = self.ask("--item", fix, "--block")
        f = fields(self.cyc / f"{fix}.md")
        self.assertEqual(f["status"], "blocked")
        self.assertIn(f"decision check {d['id']} --cycle alpha", f["unblocked_by"])
        self.js("decision", "answer", d["id"], "--cycle", "alpha", "--answer", "anything the user says")
        f = fields(self.cyc / f"{fix}.md")
        self.assertEqual((f["status"], f["unblocked_by"]), ("pending", None))

    def test_a_fix_blocked_on_a_question_about_no_item_is_handed_its_answer(self):
        fix = self.fix()
        d = self.ask()["id"]  # asked about no item in particular
        self.js("mark", fix, "blocked", "--cycle", "alpha", "--reason", "waits on the user", "--unblocked-by",
                f'sh "$RITE_HOME/bin/rite" decision check {d} --cycle alpha', "--commit")
        self.js("decision", "answer", d, "--cycle", "alpha", "--answer", "Defer")
        self.js("mark", fix, "pending", "--cycle", "alpha", "--reason", "answered", "--commit")
        ctx = self.js("context", fix)
        [part] = [x for x in ctx["parts"] if "decisions on" in x["name"]]
        self.assertIn("carried out as written", part["name"])
        self.assertIn("answer: Defer", part["text"])

    def test_an_item_waiting_on_two_decisions_returns_after_the_last(self):
        first = self.ask("--item", "ALP-TASK-01", "--block")["id"]
        second = self.ask("--item", "ALP-TASK-01", "--block")["id"]
        self.assertIsNone(self.js("decision", "answer", first, "--cycle", "alpha", "--answer", "Defer")["unblocked"])
        self.assertEqual(fields(self.cyc / "01-harness.md")["status"], "blocked")
        self.assertEqual(self.js("decision", "answer", second, "--cycle", "alpha", "--answer", "Defer")["unblocked"],
                         "ALP-TASK-01")

    def test_a_closed_item_cannot_be_blocked(self):
        self.fx.work_commit("src/a.py", "x\n", "feat: a")
        self.assertEqual(self.fx.rite("close", "ALP-TASK-01")[0], 0)
        code, _, err = self.fx.rite("decision", "new", "--cycle", "alpha", "--question", "q", "--option", "a",
                                    "--option", "b", "--item", "ALP-TASK-01", "--block")
        self.assertEqual(code, 1)
        self.assertIn("a closed item waits on nothing", err)

    def test_status_suggests_decide_when_only_decisions_remain(self):
        for item_id in ("ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"):
            self.ask("--item", item_id, "--block")
        s = self.status()["suggestion"]
        self.assertEqual((s["command"], s["id"]), ("decide", None))
        self.assertIn("3 decision(s) wait", s["reason"])
        self.assertIn("decisions waiting: DEC-ALP-001", self.fx.rite("status", "--all")[1])

    def test_work_that_can_go_on_comes_before_the_decisions(self):
        self.ask("--item", "ALP-TASK-02", "--block")
        s = self.status()["suggestion"]
        self.assertEqual((s["command"], s["id"]), ("execute", "ALP-TASK-01"))

    def test_a_cycle_does_not_close_over_an_open_decision(self):
        d = self.ask()
        code, out, _ = self.fx.rite("archive", "alpha", "--dry-run", "--json")
        self.assertIn(f"{d['id']} is not answered", " ".join(json.loads(out)["blockers"]))

    def test_check_reads_the_queue_and_the_guard_keeps_hands_off(self):
        self.ask("--item", "ALP-TASK-01")
        self.assertEqual(self.js("check", "--cycle", "alpha", "--quick")["errors"], 0)
        path = self.cyc / "decisions.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["decisions"][0]["item"] = "ALP-TASK-99"
        path.write_text(json.dumps(data), encoding="utf-8")
        code, out, _ = self.fx.rite("check", "--cycle", "alpha", "--quick", "--json")
        self.assertEqual(code, 1)
        self.assertIn("ALP-TASK-99, which is not an item", out)
        code, out, _ = self.fx.rite("guard", "docs/rite/cycles/alpha/decisions.json", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["kind"], "state")

    def test_no_commit_leaves_the_file_for_the_caller(self):
        self.ask("--no-commit")
        self.assertIn("decisions.json", self.fx.git("status", "--porcelain"))


if __name__ == "__main__":
    unittest.main()
