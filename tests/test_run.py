"""`rite run`: the driver picks the steps a person would, and stops where a person is needed."""

from __future__ import annotations

import json
import os
import time
import sys
import unittest
from pathlib import Path
from unittest import mock

from fixtures import Fixture, fields, write

FAKE = Path(__file__).with_name("fake_claude.py")


@unittest.skipUnless(os.name == "posix", "the stand-in for claude is run by its shebang")
class RunTest(unittest.TestCase):
    """alpha: ALP-TASK-01 and -02 in phase 1, the closing ALP-TASK-03 (after -02) in phase 2."""

    def setUp(self):
        self.fx = Fixture("subfolder")
        self.root = self.fx.root
        self.cyc = self.root / "docs/rite/cycles/alpha"
        self.scenario = self.root.parent / f"{self.root.name}-scenario.json"
        self.configure()
        env = mock.patch.dict(os.environ, {"FAKE_CLAUDE": str(self.scenario)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: self.scenario.unlink(missing_ok=True))
        self.addCleanup(self.fx.cleanup)

    def configure(self, extra: str = "") -> None:
        text = (self.root / "rite.toml").read_text(encoding="utf-8").split("\n[run]")[0]
        (self.root / "rite.toml").write_text(
            f'{text}\n[run]\nclaude = "{FAKE}"\nclaude_args = []\n{extra}', encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "chore: run config")

    def given(self, **scenario) -> None:
        self.scenario.write_text(json.dumps(scenario), encoding="utf-8")

    def calls(self) -> list[str]:
        return json.loads(self.scenario.read_text(encoding="utf-8")).get("calls", [])

    def run_cycle(self, *args, code=0) -> dict:
        got, out, err = self.fx.rite("run", "alpha", *args, "--json")
        self.assertEqual(got, code, err + out)
        return json.loads(out)

    def status(self, name: str) -> str:
        return fields(next(self.cyc.glob(name)))["status"]

    # --- the order of the steps ------------------------------------------------------
    def test_a_phase_runs_execute_review_then_the_phase_review_and_stops_at_the_gate(self):
        self.given()
        res = self.run_cycle()
        self.assertEqual(self.calls(), ["/rite:execute-phase alpha 1", "/rite:review-all alpha",
                                        "/rite:review-phase alpha 1"])
        self.assertEqual((res["stop"]["reason"], res["stop"]["phase"], res["ok"]), ("gate", "1", True))
        self.assertEqual(res["cost_usd"], 1.5)
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

        res = self.run_cycle()  # running again passes the gate
        self.assertEqual(self.calls()[3:], ["/rite:execute-phase alpha 2", "/rite:review-all alpha",
                                            "/rite:review-phase alpha 2"])
        self.assertEqual(res["stop"]["reason"], "done")
        self.assertIn("/rite:close-cycle alpha", res["stop"]["detail"])
        self.assertEqual(self.fx.rite("archive", "alpha", "--dry-run")[0], 0)

    def test_gate_auto_goes_through_every_phase(self):
        self.given()
        res = self.run_cycle("--gate", "auto")
        self.assertEqual(res["stop"]["reason"], "done")
        self.assertEqual(len(res["steps"]), 6)

    def test_fixes_a_review_opened_are_repaired_before_the_phase_is_reviewed(self):
        self.given(fix_on={"ALP-TASK-01": "low", "ALP-TASK-02": "high"})
        self.run_cycle()
        self.assertEqual(self.calls(), ["/rite:execute-phase alpha 1", "/rite:review-all alpha",
                                        "/rite:fix-all alpha", "/rite:review-phase alpha 1"])
        self.assertEqual(self.status("FIX-ALP-001.md"), "done")

    def test_one_phase_only(self):
        self.given()
        res = self.run_cycle("--phase", "1")
        self.assertEqual((res["stop"]["reason"], len(res["steps"])), ("phase-done", 3))
        self.assertEqual(self.fx.rite("run", "alpha", "--phase", "9")[0], 1)

    def test_dry_run_names_the_first_step_and_runs_nothing(self):
        self.given()
        res = self.run_cycle("--dry-run")
        self.assertEqual(res["next"]["prompt"], "/rite:execute-phase alpha 1")
        self.assertEqual(res["command"][:3], [str(FAKE), "-p", "/rite:execute-phase alpha 1"])
        self.assertIn("--permission-mode", res["command"])
        self.assertNotIn("--dangerously-skip-permissions", res["command"])
        self.assertEqual((res["limits"]["max_steps"], res["limits"]["phase_gate"]), (40, "human"))
        self.assertEqual(self.calls(), [])

    # --- repairs that did not hold -----------------------------------------------------
    def journal(self, event: str | None = None) -> list[dict]:
        _, out, _ = self.fx.rite("run", "alpha", "--log", "--tail", "200", "--json")
        return [e for e in json.loads(out)["entries"] if event is None or e.get("event") == event]

    def test_a_closed_fix_whose_verification_is_red_gets_a_fix_of_its_own(self):
        self.given(fix_on={"ALP-TASK-01": "high"}, verification="test -f held.txt", green_at=2)
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 2)
        again = fields(next(self.cyc.glob("FIX-ALP-002*")))
        self.assertEqual((again["origin"], again["status"]), ("FIX-ALP-001", "done"))
        self.assertEqual(again["title"], "FIX-ALP-001 is red again: its verification fails at HEAD")
        text = next(self.cyc.glob("FIX-ALP-002*")).read_text(encoding="utf-8")
        self.assertIn("$ test -f held.txt\n# exit 1", text)
        first, second = self.journal("verify")
        self.assertEqual(first["opened"], [{"id": "FIX-ALP-002", "red": "FIX-ALP-001", "origin": "FIX-ALP-001"}])
        self.assertEqual(({r["verdict"] for r in second["ran"]}, second["opened"]), ({"green"}, []))

    def test_the_second_time_a_fix_turns_red_the_user_is_asked(self):
        self.given(fix_on={"ALP-TASK-01": "high"}, verification="test -f held.txt")
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "decisions")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 2)
        third = fields(next(self.cyc.glob("FIX-ALP-003*")))
        # one fix for the two that are red: the repair of the repair failing is FIX-ALP-001 red once more
        self.assertEqual((third["origin"], third["status"], third["title"][:11]),
                         ("FIX-ALP-002", "blocked", "FIX-ALP-001"))
        self.assertEqual(list(self.cyc.glob("FIX-ALP-004*")), [])
        _, out, _ = self.fx.rite("decision", "list", "--cycle", "alpha", "--json")
        asked = json.loads(out)["decisions"][0]
        self.assertEqual((asked["item"], asked["kind"]), ("FIX-ALP-003", "regression"))

    def test_what_a_verification_leaves_behind_is_stashed_not_left(self):
        self.given(fix_on={"ALP-TASK-01": "high"}, verification="touch left-by-verification.txt")
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        self.assertIn("rite run: left by the ", self.fx.git("stash", "list"))

    def test_verify_off_runs_no_verification(self):
        self.configure("verify = false\n")
        self.given(fix_on={"ALP-TASK-01": "low"}, verification="test -f held.txt")
        res = self.run_cycle()
        self.assertEqual((res["stop"]["reason"], self.journal("verify")), ("gate", []))

    def test_rite_verify_says_which_closed_fix_is_red(self):
        self.configure("verify = false\n")
        self.given(fix_on={"ALP-TASK-01": "low"}, verification="test -f held.txt")
        self.run_cycle()
        code, out, _ = self.fx.rite("verify", "--cycle", "alpha", "--json")
        data = json.loads(out)
        self.assertEqual((code, data["red"], data["fixes"][0]["verdict"]), (1, ["FIX-ALP-001"], "red"))
        (self.root / "held.txt").write_text("x\n", encoding="utf-8")
        code, out, _ = self.fx.rite("verify", "FIX-ALP-001", "--cycle", "alpha", "--task", "ALP-TASK-01", "--json")
        self.assertEqual((code, json.loads(out)["fixes"][0]["verdict"]), (0, "green"))

    def test_a_verification_that_runs_rite_verify_is_never_run(self):
        """It ran itself without end, thousands of processes deep (#35)."""
        self.configure("verify = false\n")
        self.given(fix_on={"ALP-TASK-01": "low"},
                   verification='sh "$RITE_HOME/bin/rite" verify --task ALP-TASK-01 --cycle alpha')
        self.run_cycle()
        started = time.monotonic()
        code, out, _ = self.fx.rite("verify", "--cycle", "alpha", "--json")
        [fix] = json.loads(out)["fixes"]
        self.assertEqual(fix["verdict"], "undecided")
        self.assertIn("runs rite verify", fix["why"])
        self.assertLess(time.monotonic() - started, 30)
        _, out, _ = self.fx.rite("check", "--cycle", "alpha", "--json")
        self.assertTrue(any("runs `rite verify`" in f["message"] for f in json.loads(out)["findings"]))
        _, out, _ = self.fx.rite("reproduce", "FIX-ALP-001", "--cycle", "alpha", "--json")
        self.assertTrue(json.loads(out)["fixes"][0]["cannot_decide"])

    def test_a_bare_grep_c_of_an_absence_is_undecided_not_red(self):
        """`grep -c` prints 0 and exits 1 when nothing matches: correct fixes were reopened (#38)."""
        self.configure("verify = false\n")
        self.given(fix_on={"ALP-TASK-01": "low"}, verification="grep -c placeholder notes.md")
        self.run_cycle()
        (self.root / "notes.md").write_text("done\n", encoding="utf-8")
        code, out, _ = self.fx.rite("verify", "--cycle", "alpha", "--json")
        [fix] = json.loads(out)["fixes"]
        self.assertEqual((code, fix["verdict"]), (0, "undecided"))
        self.assertIn("printed 0 and exited 1", fix["why"])
        _, out, _ = self.fx.rite("check", "--cycle", "alpha", "--json")
        self.assertTrue(any("bare `grep -c`" in f["message"] for f in json.loads(out)["findings"]))
        (self.root / "notes.md").write_text("placeholder\n", encoding="utf-8")
        _, out, _ = self.fx.rite("verify", "--cycle", "alpha", "--json")
        self.assertEqual(json.loads(out)["fixes"][0]["verdict"], "green")

    def test_an_absence_written_with_test_is_green_and_not_warned(self):
        self.configure("verify = false\n")
        self.given(fix_on={"ALP-TASK-01": "low"},
                   verification='test "$(grep -c placeholder notes.md)" -eq 0 && echo ok')
        self.run_cycle()
        (self.root / "notes.md").write_text("done\n", encoding="utf-8")
        _, out, _ = self.fx.rite("verify", "--cycle", "alpha", "--json")
        self.assertEqual(json.loads(out)["fixes"][0]["verdict"], "green")
        _, out, _ = self.fx.rite("check", "--cycle", "alpha", "--json")
        self.assertFalse(any("grep -c" in f["message"] for f in json.loads(out)["findings"]))

    def test_a_check_run_from_inside_a_block_is_refused(self):
        with mock.patch.dict(os.environ, {"RITE_IN_BLOCK": "1"}):
            code, _, err = self.fx.rite("verify", "--cycle", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("does not run Rite's checks again", err)

    def test_temp_folders_of_killed_blocks_are_removed_after_a_day(self):
        import tempfile
        from rite_lib import compose
        old = Path(tempfile.mkdtemp(prefix="rite-block-"))
        new = Path(tempfile.mkdtemp(prefix="rite-block-"))
        self.addCleanup(lambda: [__import__("shutil").rmtree(d, ignore_errors=True) for d in (old, new)])
        two_days = time.time() - 2 * 86400
        os.utime(old, (two_days, two_days))
        compose._prune_tmp()
        self.assertEqual((old.exists(), new.exists()), (False, True))

    # --- rounds, cost, what a step may see ---------------------------------------------
    def test_a_minor_repair_of_a_repair_is_the_users_to_decide(self):
        self.given(fix_on={"ALP-TASK-01": "low"}, refix=5)
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "decisions")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 1)  # the second round is not started
        self.assertEqual(self.status("FIX-ALP-002*"), "blocked")

    def test_two_rounds_that_leave_as_many_open_fixes_stop_the_retries(self):
        self.configure("max_fix_rounds = 0\nmax_minor_rounds = 0\n")
        self.given(fix_on={"ALP-TASK-01": "high"}, refix=9)
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "decisions")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 2)
        _, out, _ = self.fx.rite("decision", "list", "--cycle", "alpha", "--json")
        self.assertEqual([d["kind"] for d in json.loads(out)["decisions"]], ["stalled"])

    def test_a_repair_of_a_repair_is_given_what_was_tried(self):
        self.configure("max_fix_rounds = 0\nmax_minor_rounds = 0\n")
        self.given(fix_on={"ALP-TASK-01": "high"}, refix=1)
        self.run_cycle("--max-steps", "3", code=1)
        context = self.fx.rite("context", "FIX-ALP-002")[1]
        self.assertIn("earlier repairs FIX-ALP-002 stands on", context)
        self.assertIn("- FIX-ALP-001 [done] found — commit ", context)

    def test_dry_run_prices_the_steps_ahead(self):
        self.given()
        est = self.run_cycle("--dry-run")["estimate"]
        self.assertEqual(est["steps"], ["execute-phase", "review-all", "review-phase"] * 2)
        self.assertEqual((est["low_usd"], est["samples"]), (2.12, {}))
        self.run_cycle()  # three steps at the stand-in's 0.50 each: now the repository's own prices
        est = self.run_cycle("--dry-run")["estimate"]
        self.assertEqual((est["steps"], est["low_usd"]), (["execute-phase", "review-all", "review-phase"], 1.5))
        self.assertGreater(est["high_usd"], est["low_usd"])

    def test_the_time_left_is_the_median_per_item_of_the_steps_run_here(self):
        from rite_lib import config, run as runmod
        from rite_lib.model import Project
        self.given()
        est = self.run_cycle("--dry-run")["estimate"]
        self.assertEqual((est["low_s"], est["time_basis"]), (None, ""))  # nothing ran here: no invented time
        self.assertNotIn("to the next stop", self.fx.rite("run", "alpha", "--dry-run")[1])
        self.run_cycle()
        starts = self.journal("step-start")
        self.assertEqual([(e["command"], e["units"]) for e in starts],
                         [("execute-phase", 2), ("review-all", 2), ("review-phase", 1)])
        self.assertEqual([e["units"] for e in self.journal("step")], [2, 2, 1])
        project = Project(config.load(self.root))
        cycle = project.resolve_cycle("alpha")
        past = [{"event": "step", "command": "execute-phase", "seconds": 200, "units": 2},
                {"event": "step", "command": "execute-phase", "seconds": 240, "units": 2},
                {"event": "step", "command": "review-phase", "seconds": 90},
                {"event": "step", "command": "execute-phase", "seconds": 9999, "units": 1, "timed_out": True}]
        durations = runmod._durations(past)
        self.assertEqual(runmod.step_seconds("execute-phase", 3, durations), 330)  # 110 per task
        self.assertEqual(runmod.step_seconds("review-phase", 1, durations), 90)  # an older journal: per step
        self.assertIsNone(runmod.step_seconds("fix-all", 2, durations))
        est = runmod.estimate(cycle, past)
        self.assertEqual((est["steps"], est["units"]), (["execute-phase", "review-all", "review-phase"], [1, 1, 1]))
        self.assertEqual((est["low_s"], est["partial"]), (110 + 90, True))  # phase 2 has one task left
        self.assertEqual((runmod.human(200), runmod.human(4800), runmod.human(3600)), ("~3m", "~1h 20m", "~1h"))
        self.assertIn("to the next stop", self.fx.rite("run", "alpha", "--dry-run")[1])
        others = [{"event": "step", "command": "fix-all", "seconds": 60, "units": 1},
                  {"event": "step", "command": "fix-all", "seconds": 80, "units": 1},
                  {"event": "step", "command": "execute-phase", "seconds": 1, "units": 1}]
        mixed = runmod.durations_of(past, others)
        self.assertEqual(runmod.step_seconds("fix-all", 2, mixed), 140)  # another cycle's, for a kind not run here
        self.assertEqual(runmod.step_seconds("execute-phase", 1, mixed), 110)  # its own wins

    def test_a_phase_stops_at_its_own_budget(self):
        self.configure("phase_budget_usd = 0.9\n")
        self.given()
        res = self.run_cycle(code=1)
        self.assertEqual((res["stop"]["reason"], len(res["steps"])), ("budget", 2))
        self.assertIn("phase 1", res["stop"]["detail"])

    def test_notify_is_run_when_the_run_stops(self):
        out = self.root.parent / f"{self.root.name}-notified.txt"
        self.addCleanup(lambda: out.unlink(missing_ok=True))
        self.configure(f"""notify = 'echo "$RITE_RUN_CYCLE $RITE_RUN_STOP $RITE_RUN_STEPS" > {out}'\n""")
        self.given()
        res = self.run_cycle()
        self.assertEqual((out.read_text().strip(), res["notify_error"]), ("alpha gate 3", None))

    def test_a_step_does_not_inherit_what_looks_like_a_secret(self):
        from rite_lib import run as runmod
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "x", "MY_API_KEY": "y", "ANTHROPIC_API_KEY": "z",
                                          "EDITOR": "vi", "DEPLOY_SECRET": "s"}):
            env = runmod.step_env({"env_strip": True, "env_keep": ["DEPLOY_SECRET"]})
            self.assertEqual({k for k in ("GITHUB_TOKEN", "MY_API_KEY", "ANTHROPIC_API_KEY", "EDITOR", "DEPLOY_SECRET")
                              if k in env}, {"ANTHROPIC_API_KEY", "EDITOR", "DEPLOY_SECRET"})
            self.assertIn("GITHUB_TOKEN", runmod.step_env({"env_strip": False, "env_keep": []}))

    def test_a_step_costing_many_times_its_kind_is_an_anomaly(self):
        from rite_lib import run as runmod
        past = [{"event": "step", "command": "fix-all", "cost_usd": c} for c in (0.2, 0.3, 0.25)]
        step = {"command": "fix-all", "prompt": "/rite:fix-all a", "cost_usd": 2.0}
        self.assertIn("8.0 times", runmod._anomaly(past, [step], step, 4))
        self.assertIsNone(runmod._anomaly(past, [step], {**step, "cost_usd": 0.6}, 4))
        self.assertIsNone(runmod._anomaly(past[:2], [step], step, 4))  # too few to call anything odd

    def test_the_sandbox_is_asked_for_in_the_steps_own_settings(self):
        self.configure("sandbox = true\n")
        self.given()
        command = self.run_cycle("--dry-run")["command"]
        self.assertTrue(json.loads(command[command.index("--settings") + 1])["sandbox"]["enabled"])

    # --- criteria that measure nothing -------------------------------------------------
    def test_a_task_closed_on_a_criterion_green_before_the_work_is_worth_a_look(self):
        task = next(self.cyc.glob("01-*.md"))
        task.write_text(task.read_text(encoding="utf-8").replace("- [ ] it works", "- [ ] `test -f rite.toml` is there"),
                        encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "docs: criterion")
        self.given()
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        self.assertEqual([(t["id"], t["criteria"]) for t in res["look_at"]],
                         [("ALP-TASK-01", ["`test -f rite.toml` is there"])])
        self.assertEqual(res["steps"][0]["weak_criteria"][0]["id"], "ALP-TASK-01")

    # --- what the runs leave to read ---------------------------------------------------
    def test_a_dropped_finding_is_kept_and_shown_when_the_run_stops(self):
        self.given()
        code, _, _ = self.fx.rite("run", "alpha", "--note", "slugify  may loop on empty input: no evidence",
                                  "--kind", "dropped", "--item", "ALP-TASK-01")
        self.assertEqual(code, 0)
        res = self.run_cycle()
        self.assertEqual([(n["item"], n["text"]) for n in res["dropped"]],
                         [("ALP-TASK-01", "slugify may loop on empty input: no evidence")])

    def test_stats_count_what_the_runs_spent_and_what_reviews_let_through(self):
        self.configure("max_minor_rounds = 0\n")
        self.given(fix_on={"ALP-TASK-01": "high"}, refix=1)
        self.run_cycle()
        runs = json.loads(self.fx.rite("stats", "alpha", "--json")[1])["runs"]
        self.assertEqual((runs["steps"], runs["cost_usd"], runs["extra_fix_rounds"], runs["wasted_usd"]),
                         (5, 2.5, 1, 0.5))
        # a fix found once the task was reviewed: that review let it through
        with mock.patch.dict(os.environ, {"RITE_NOW": "2099-01-01T00:00:00+00:00"}):
            late = json.loads(self.fx.rite("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-02", "--title",
                                           "late", "--severity", "low", "--json")[1])["id"]
        stats = json.loads(self.fx.rite("stats", "alpha", "--json")[1])
        self.assertEqual((stats["escapes"]["fixes"], stats["escapes"]["reviews_measured"]), ([late], 2))
        risk = json.loads(self.fx.rite("risk", "alpha", "--json")[1])
        first = risk["tasks"][0]
        self.assertEqual(first["id"], "ALP-TASK-02")
        self.assertTrue(any("found after its review" in r for r in first["reasons"]))
        self.assertEqual(risk["look_at"], ["ALP-TASK-02"])

    def test_a_task_worth_a_look_is_reviewed_a_second_time_once(self):
        self.configure("second_review = true\n")
        task = next(self.cyc.glob("01-*.md"))
        task.write_text(task.read_text(encoding="utf-8").replace("- [ ] it works", "- [ ] `test -f rite.toml` is there"),
                        encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "docs: criterion")  # weak, and no declared files: worth a look
        self.given(second_finds=["ALP-TASK-01"])
        res = self.run_cycle()
        self.assertEqual(self.calls(), ["/rite:execute-phase alpha 1", "/rite:review-all alpha",
                                        "Second review alpha ALP-TASK-01", "/rite:fix-all alpha",
                                        "/rite:review-phase alpha 1"])
        self.assertEqual((res["stop"]["reason"], self.status("FIX-ALP-001*")), ("gate", "done"))

    def test_a_second_review_that_finds_nothing_is_an_answer(self):
        self.configure("second_review = true\n")
        task = next(self.cyc.glob("01-*.md"))
        task.write_text(task.read_text(encoding="utf-8").replace("- [ ] it works", "- [ ] `test -f rite.toml` is there"),
                        encoding="utf-8")
        self.fx.git("commit", "-q", "-am", "docs: criterion")
        self.given()
        res = self.run_cycle()
        self.assertEqual((res["stop"]["reason"], self.calls().count("Second review alpha ALP-TASK-01")), ("gate", 1))

    def test_the_board_shows_the_last_run_and_the_decisions_that_wait(self):
        from rite_lib.board import Board
        board = Board(self.root)
        folder = "docs/rite/cycles/alpha"
        self.assertIsNone(board.cycle(folder)["run"])
        before = board.snapshot()
        self.given(fix_on={"ALP-TASK-01": "low"}, queue_on=["FIX-ALP-001"])
        self.run_cycle()
        data = board.cycle(folder)
        self.assertEqual((data["run"]["running"], data["run"]["stop"]["reason"], len(data["run"]["steps"])),
                         (False, "decisions", 6))
        self.assertEqual([(d["id"], d["item"]) for d in data["decisions"]], [("DEC-ALP-001", "FIX-ALP-001")])
        self.assertNotEqual(board.snapshot()[folder], before[folder])  # a step ending reaches the page

    # --- a checkout of its own ---------------------------------------------------------
    def in_worktree(self):
        cache = self.root.parent / f"{self.root.name}-cache"
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(cache, ignore_errors=True))
        self.configure("worktree = true\n")

    def fx_project(self):
        from rite_lib import config
        from rite_lib.model import Project
        return Project(config.load(self.root))

    def head(self) -> str:
        return self.fx.git("rev-parse", "HEAD").strip()

    def test_a_run_in_a_worktree_leaves_this_branch_alone_until_it_is_landed(self):
        self.in_worktree()
        self.given()
        before = self.head()
        res = self.run_cycle()
        wt = res["worktree"]
        self.assertEqual((res["stop"]["reason"], wt["branch"], self.head()), ("gate", "rite/run-alpha", before))
        self.assertGreater(wt["ahead"], 0)
        self.assertEqual(self.status("01-*.md"), "pending")  # here nothing moved
        self.assertTrue((Path(wt["path"]) / ".git").exists())
        code, out, _ = self.fx.rite("run", "alpha", "--land", "--json")
        self.assertEqual((code, json.loads(out)["landed"]), (0, wt["ahead"]))
        self.assertEqual(self.status("01-*.md"), "done")
        # the journal is one, wherever the run worked
        self.assertEqual(len(self.journal("step")), 3)

    def test_in_a_worktree_a_step_may_run_any_bash_unless_told_otherwise(self):
        self.in_worktree()
        self.given()
        self.assertIn("Bash", self.run_cycle("--dry-run")["command"])
        self.assertNotIn("Bash", self.run_cycle("--dry-run", "--no-worktree")["command"])
        self.configure("worktree = true\nworktree_bash = false\n")
        self.assertNotIn("Bash", self.run_cycle("--dry-run")["command"])

    def test_a_decision_answered_here_reaches_the_runs_branch_by_fast_forward(self):
        self.in_worktree()
        self.given(fix_on={"ALP-TASK-01": "low"}, queue_on=["FIX-ALP-001"])
        self.assertEqual(self.run_cycle()["stop"]["reason"], "decisions")
        # answered before landing: both branches moved, and the run says so instead of guessing
        self.assertEqual(self.fx.rite("run", "alpha", "--land")[0], 0)
        self.assertEqual(self.fx.rite("decision", "answer", "DEC-ALP-001", "--cycle", "alpha", "--answer", "Fix now")[0], 0)
        self.given()
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        self.assertEqual(self.fx.rite("run", "alpha", "--land")[0], 0)
        self.assertEqual(self.status("FIX-ALP-001*"), "done")

    def test_uncommitted_work_here_refuses_a_worktree_run(self):
        self.in_worktree()
        self.given()
        (self.root / "note.txt").write_text("x\n", encoding="utf-8")
        code, _, err = self.fx.rite("run", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("commit or stash first", err)

    # --- permissions -------------------------------------------------------------------
    def test_a_step_is_given_the_rules_the_repository_declares(self):
        self.given()
        command = self.run_cycle("--dry-run")["command"]
        rules = command[command.index("--allowedTools") + 1:]
        _, out, _ = self.fx.rite("permissions", "alpha", "--json")
        generated = json.loads(out)["generated"]
        self.assertEqual(rules[:len(generated)], generated)
        self.assertTrue(any(r.startswith('Bash(sh "') and r.endswith('/bin/rite":*)') for r in generated))
        self.assertIn("Bash(git commit:*)", generated)
        self.assertFalse([r for r in generated if "push" in r or "reset" in r or "git clean" in r])

    def test_a_bullets_span_is_a_rule_only_when_it_reads_as_a_command(self):
        task = next(self.cyc.glob("01-*.md"))
        task.write_text(task.read_text(encoding="utf-8") + "\n- [ ] `make check` exits 0\n"
                        "- [ ] `[Graphics] RacingLine=off` is written to the ini\n"
                        "- [ ] the build prints `require … >0`\n- [ ] `./tools/smoke.sh --fast` passes\n"
                        "- [ ] `MODE=x make` is how it is built\n", encoding="utf-8")
        _, out, _ = self.fx.rite("permissions", "alpha", "--json")
        generated = json.loads(out)["generated"]
        self.assertIn("Bash(make check)", generated)
        self.assertIn("Bash(./tools/smoke.sh --fast:*)", generated)
        self.assertFalse([r for r in generated if "Graphics" in r or "…" in r or "MODE=" in r])

    def test_a_generator_and_its_check_are_allowed(self):
        _, out, _ = self.fx.rite("permissions", "alpha", "--json")
        generated = json.loads(out)["generated"]  # the fixture: check = "python tools/gen.py --check"
        self.assertIn("Bash(python tools/gen.py --check)", generated)
        self.assertIn("Bash(python tools/gen.py:*)", generated)

    def test_auto_allow_off_gives_only_what_is_configured(self):
        self.configure('auto_allow = false\nallowed_tools = ["Bash(make:*)"]\n')
        self.given()
        command = self.run_cycle("--dry-run")["command"]
        self.assertEqual(command[command.index("--allowedTools") + 1], "Bash(make:*)")
        self.assertNotIn("Bash(git commit:*)", command)

    def test_a_step_denied_its_commands_stops_the_run_naming_them(self):
        self.given(denied=["execute-phase"])
        res = self.run_cycle(code=1)
        self.assertEqual((res["stop"]["reason"], res["stop"]["denied"]), ("permission", ["Bash: make all"]))

    def test_a_verification_fence_without_prompts_is_its_commands(self):
        from rite_lib import compose
        text = "## Verification\n\n```sh\ntest -f a && test -f b\n```\n\nMust exit 0.\n"
        self.assertEqual(compose.verification_commands(text, ["Verification"])["commands"], ["test -f a && test -f b"])
        # a result noted on the command's line, as a real worker wrote it: not a redirection
        text = "## Verification\n\n```text\n$ make check   ->  Ran 5 tests ... OK\n$ wc -l f  -> exit 0\n(exit 0)\n```\n"
        self.assertEqual(compose.verification_commands(text, ["Verification"])["commands"], ["make check", "wc -l f"])
        text = "## Verification\n\n```text\n$ make check\nOK\n```\n"
        self.assertEqual(compose.verification_commands(text, ["Verification"])["commands"], ["make check"])

    # --- where it stops ----------------------------------------------------------------
    def test_a_queued_decision_stops_the_run_once_nothing_else_can_be_picked(self):
        self.given(fix_on={"ALP-TASK-01": "low"}, queue_on=["FIX-ALP-001"])
        res = self.run_cycle()
        self.assertEqual((res["stop"]["reason"], res["ok"]), ("decisions", True))
        self.assertEqual(res["open_decisions"], ["DEC-ALP-001"])
        self.assertEqual(self.status("FIX-ALP-001.md"), "blocked")
        self.assertNotIn("/rite:review-phase alpha 1", self.calls())

        self.assertEqual(self.fx.rite("decision", "answer", "DEC-ALP-001", "--cycle", "alpha",
                                      "--answer", "Fix now")[0], 0)
        self.given()  # this time the fix is repaired
        res = self.run_cycle()
        self.assertEqual([s["prompt"] for s in res["steps"]], ["/rite:fix-all alpha", "/rite:review-phase alpha 1"])
        self.assertEqual(res["stop"]["reason"], "gate")

    def test_repairs_that_keep_needing_repair_are_handed_to_the_user(self):
        self.configure("max_fix_rounds = 2\nmax_minor_rounds = 0\n")
        self.given(fix_on={"ALP-TASK-01": "low"}, refix=5)
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "decisions")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 2)  # depth 1 and 2 tried, 3 asked
        decision = json.loads(self.fx.rite("decision", "list", "--cycle", "alpha", "--json")[1])["decisions"][0]
        self.assertEqual((decision["kind"], decision["item"]), ("rounds", "FIX-ALP-003"))
        self.assertEqual(self.status("FIX-ALP-003.md"), "blocked")
        # the user says go on: that fix is tried again and is not asked about twice
        self.fx.rite("decision", "answer", decision["id"], "--cycle", "alpha", "--answer", "Keep trying")
        self.given()
        res = self.run_cycle()
        self.assertEqual(res["steps"][0]["prompt"], "/rite:fix-all alpha")
        self.assertEqual(self.status("FIX-ALP-003.md"), "done")

    def test_a_step_that_changes_nothing_stops_the_run(self):
        self.given(noop=["review-all"])
        res = self.run_cycle(code=1)
        self.assertEqual((res["stop"]["reason"], res["ok"]), ("no-progress", False))
        self.assertEqual(self.calls(), ["/rite:execute-phase alpha 1", "/rite:review-all alpha"])

    def test_a_failed_step_stops_the_run(self):
        self.given(fail=["execute-phase"])
        res = self.run_cycle(code=1)
        self.assertEqual(res["stop"]["reason"], "step-failed")
        self.assertIn("the model gave up", res["stop"]["detail"])

    def test_uncommitted_files_left_by_a_step_stop_the_run(self):
        self.given(dirty=["execute-phase"])
        res = self.run_cycle(code=1)
        self.assertEqual(res["stop"]["reason"], "audit")
        self.assertIn("left-behind.txt", res["stop"]["detail"])

    def test_a_guarded_path_written_from_the_shell_stops_the_run(self):
        self.given(guarded=["execute-phase"])
        res = self.run_cycle(code=1)
        self.assertEqual(res["stop"]["reason"], "audit")
        self.assertIn("vendor/lib.py is read-only", res["stop"]["detail"])

    def test_a_generated_path_in_a_commit_is_judged_by_its_check(self):
        self.given(generated=["execute-phase"])  # the fixture's check runs tools/gen.py: absent, so it fails
        res = self.run_cycle(code=1)
        self.assertEqual(res["stop"]["reason"], "audit")
        self.assertIn("src/gen/out.py is generated", res["stop"]["detail"])
        self.assertIn("not the generator's output", res["stop"]["detail"])

    def test_a_generated_path_whose_check_passes_does_not_stop_the_run(self):
        (self.root / "tools").mkdir()
        (self.root / "tools/gen.py").write_text("")
        self.fx.git("add", "tools/gen.py")
        self.fx.git("commit", "-q", "-m", "chore: generator")
        self.given(generated=["execute-phase"])
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        self.assertEqual((res["steps"][0]["audit"], res["steps"][0]["generated"]), ([], []))

    def test_a_generated_path_with_no_check_is_noted_and_the_run_goes_on(self):
        toml = self.root / "rite.toml"
        toml.write_text(toml.read_text().replace('check = "python tools/gen.py --check"\n', ""))
        self.fx.git("commit", "-q", "-am", "chore: no check")
        self.given(generated=["execute-phase"])
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "gate")
        [note] = res["steps"][0]["generated"]
        self.assertIn("src/gen/out.py is generated (src/gen/**)", note)

    def test_a_session_that_ends_over_its_subagents_stops_the_run(self):
        self.given(stream=[
            {"type": "system", "subtype": "task_started", "task_id": "a1", "task_type": "local_agent",
             "description": "Review ALP-TASK-01"},
            {"type": "system", "subtype": "task_started", "task_id": "b1", "task_type": "local_bash"},
            {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "stopped"},
            {"type": "system", "subtype": "task_notification", "task_id": "a1", "status": "stopped",
             "summary": "Review ALP-TASK-01"}])
        res = self.run_cycle(code=1)
        self.assertEqual((res["stop"]["reason"], res["stop"]["killed"]), ("step-failed", ["Review ALP-TASK-01"]))
        self.assertNotIn("background", json.loads(self.scenario.read_text()))  # subagents in the foreground

    def test_a_fix_blocked_on_an_open_decision_is_not_rechecked(self):
        self.given(fix_on={"ALP-TASK-01": "low"}, wait_on=["FIX-ALP-001"])
        res = self.run_cycle()
        self.assertEqual(res["stop"]["reason"], "decisions")
        self.assertEqual(self.calls().count("/rite:fix-all alpha"), 1)  # no session to re-run a test that fails

    def test_the_claude_version_is_recorded_and_another_one_said(self):
        from rite_lib import run as runmod
        self.assertIsNone(runmod.version_warning("2.1.336"))
        self.assertIsNone(runmod.version_warning("2.1.400"))
        self.assertIn("tested with 2.1.336", runmod.version_warning("2.1.300"))
        self.assertIn("tested with 2.1.336", runmod.version_warning("2.2.0"))
        self.assertIn("could not read", runmod.version_warning(None))
        self.given()
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_VERSION": "2.0.1 (Claude Code)"}):
            got, out, err = self.fx.rite("run", "alpha", "--json")
        self.assertIn("Claude Code 2.0.1 runs the steps", err)
        [start] = self.journal("start")
        self.assertEqual(start["claude_version"], "2.0.1")

    def test_every_step_is_denied_what_no_step_needs(self):
        self.given()
        command = self.run_cycle("--dry-run")["command"]
        denied = command[command.index("--disallowedTools") + 1:]
        self.assertIn("Bash(git push:*)", denied)
        self.assertIn("Bash(git reset --hard:*)", denied)

    def test_bash_open_works_in_a_checkout_of_its_own_with_every_command(self):
        self.in_worktree()
        self.configure("bash = \"open\"\n")
        self.given()
        res = self.run_cycle("--dry-run")
        self.assertIn("Bash", res["command"])
        self.assertEqual(res["limits"]["bash"], "open")
        self.assertNotIn("--settings", res["command"])
        code, _, err = self.fx.rite("run", "alpha", "--bash", "open", "--no-worktree", "--dry-run")
        self.assertEqual(code, 1)
        self.assertIn("checkout of the run's own", err)

    def test_bash_sandbox_confines_the_step_to_its_checkouts(self):
        from rite_lib import run as runmod
        self.in_worktree()
        self.configure('bash = "sandbox"\nsandbox_write = ["~/games/work"]\nsandbox_sockets = ["/tmp/.X11-unix"]\n')
        self.given()
        with mock.patch.object(runmod, "sandbox_problem", return_value=None):
            res = self.run_cycle("--dry-run")
        command = res["command"]
        sandbox = json.loads(command[command.index("--settings") + 1])["sandbox"]
        self.assertTrue(sandbox["failIfUnavailable"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])
        writes = sandbox["filesystem"]["allowWrite"]
        self.assertIn(str((self.root / ".git").resolve()), writes)  # a worktree's commit writes there
        self.assertIn(str(Path.home() / "games/work"), writes)
        self.assertIn(str(Path.home() / ".ssh"), sandbox["filesystem"]["denyRead"])
        self.assertEqual(sandbox["network"]["allowUnixSockets"], ["/tmp/.X11-unix"])

    def test_a_sandbox_that_cannot_run_stops_the_run_before_its_first_step(self):
        from rite_lib import run as runmod
        self.given()
        with mock.patch.object(runmod, "sandbox_problem", return_value="no bwrap here"):
            res = self.run_cycle("--bash", "sandbox", code=1)
        self.assertEqual((res["stop"]["reason"], res["stop"]["detail"], res["steps"]), ("sandbox", "no bwrap here", []))
        self.assertEqual(self.calls(), [])

    def test_a_step_has_no_key_to_push_and_git_reaches_no_remote(self):
        from rite_lib import run as runmod
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/run/agent", "GH_TOKEN": "x", "PATH": os.environ["PATH"]}):
            env = runmod.step_env(runmod.settings(self.fx_project()))
        self.assertNotIn("SSH_AUTH_SOCK", env)
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual((env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]), ("protocol.allow", "never"))

    def test_each_step_leaves_the_head_it_started_from(self):
        self.given()
        before = self.head()
        res = self.run_cycle()
        refs = self.fx.git("for-each-ref", "--format=%(refname) %(objectname)", "refs/rite/before").splitlines()
        self.assertEqual(len(refs), len(res["steps"]))
        self.assertTrue(refs[0].endswith(before))

    def test_remember_writes_the_choice_and_commits_it(self):
        self.given()
        code, _, err = self.fx.rite("run", "alpha", "--bash", "off", "--remember", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn('bash = "off"', (self.root / "rite.toml").read_text())
        self.assertEqual(self.fx.git("log", "-1", "--format=%s").strip(), "chore(rite): run bash = off")
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

    def test_limits_on_steps_and_on_cost(self):
        self.given()
        res = self.run_cycle("--max-steps", "1", code=1)
        self.assertEqual((res["stop"]["reason"], len(res["steps"])), ("max-steps", 1))
        res = self.run_cycle("--budget", "0.4", code=1)  # the step that crosses the budget is the last
        self.assertEqual((res["stop"]["reason"], len(res["steps"])), ("budget", 1))

    def test_a_blocked_task_is_rechecked_once_then_the_run_says_it_is_blocked(self):
        self.assertEqual(self.fx.rite("mark", "ALP-TASK-01", "blocked", "--reason", "no emulator", "--commit")[0], 0)
        self.given()
        res = self.run_cycle()
        self.assertEqual(self.calls()[0], "/rite:execute alpha ALP-TASK-01")  # cause gone: it ran on
        self.assertEqual(res["stop"]["reason"], "gate")

    # --- the run's own files --------------------------------------------------------------
    def test_the_journal_records_each_step_outside_the_work_tree(self):
        self.given()
        self.run_cycle()
        code, out, _ = self.fx.rite("run", "alpha", "--log", "--json")
        log = json.loads(out)
        self.assertEqual([e["event"] for e in log["entries"]],
                         ["start", "step-start", "step-pid", "step", "step-start", "step-pid", "step", "step-start",
                          "step-pid", "step", "stop"])
        start, first = log["entries"][0], log["entries"][1]
        self.assertEqual(start["limits"]["max_steps"], 40)
        self.assertIn(".", start["repos"])
        self.assertEqual((first["n"], first["command"]), (1, "execute-phase"))
        self.assertTrue(first["heads"]["."])
        self.assertEqual(log["entries"][3]["closed"], ["ALP-TASK-01", "ALP-TASK-02"])
        self.assertIn("/.git/rite/", log["journal"])
        self.assertEqual(log["entries"][3]["cost_usd"], 0.5)
        self.assertEqual(self.fx.git("status", "--porcelain"), "")

    def test_a_step_is_read_as_it_runs_and_its_stream_is_kept(self):
        said = [{"type": "system", "subtype": "init", "session_id": "s-1", "model": "fake"},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make check"}}],
                    "usage": {"output_tokens": 5}}}]
        self.given(stream=said)
        res = self.run_cycle("--max-steps", "1", code=1)
        self.assertEqual((res["steps"][0]["session_id"], res["steps"][0]["cost_usd"]), ("s-1", 0.5))
        kept = sorted((self.root / ".git/rite/run-alpha").glob("*.jsonl"))
        self.assertEqual([p.name for p in kept], [f"{res['run']}-01.jsonl"])
        lines = [json.loads(line) for line in kept[0].read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines[:2], said)
        self.assertEqual(lines[-1]["result"], "done")
        self.assertFalse((self.root / ".git/rite/run-alpha.live.json").exists())  # the step ended

    def test_without_live_a_step_is_one_json_object_at_its_end(self):
        self.configure("live = false\n")
        self.given(stream=[{"type": "system", "subtype": "init", "session_id": "s-1"}])
        res = self.run_cycle("--max-steps", "1", code=1)
        self.assertEqual((res["steps"][0]["cost_usd"], res["steps"][0]["session_id"]), (0.5, None))
        self.assertFalse((self.root / ".git/rite/run-alpha").exists())

    @unittest.skipUnless(os.name == "posix", "the session is killed with its process group")
    def test_a_step_past_its_time_is_killed_not_waited_for(self):
        self.configure("step_timeout_s = 1\n")
        self.given(slow=60)
        started = time.monotonic()
        res = self.run_cycle(code=1)
        self.assertEqual(res["stop"]["reason"], "timeout")
        self.assertLess(time.monotonic() - started, 30)
        pid = json.loads(self.scenario.read_text(encoding="utf-8"))["pid"]
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail(f"the session (pid {pid}) outlived its step")

    def test_a_step_timeout_of_0_or_minus_1_is_no_limit(self):
        from rite_lib import run as runmod
        self.assertIsNone(runmod.step_timeout({"step_timeout_s": 0}))
        self.assertIsNone(runmod.step_timeout({"step_timeout_s": -1}))
        self.assertEqual(runmod.step_timeout({"step_timeout_s": 90}), 90.0)
        self.configure("step_timeout_s = 0\n")
        self.given(slow=1)
        res = self.run_cycle("--max-steps", "1", code=1)
        self.assertEqual(res["stop"]["reason"], "max-steps")


    def test_a_negative_step_timeout_other_than_minus_1_is_refused(self):
        self.configure("step_timeout_s = -2\n")
        code, _, err = self.fx.rite("check")
        self.assertNotEqual(code, 0)
        self.assertIn("step_timeout_s", err)

    @unittest.skipUnless(os.name == "posix", "signals")
    def test_a_driver_stopped_by_a_signal_kills_its_step_and_says_so(self):
        import signal
        import subprocess
        from fixtures import ROOT
        self.given(slow=60)
        proc = subprocess.Popen([sys.executable, str(ROOT / "bin/rite.py"), "run", "alpha", "--json"],
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                )
        for _ in range(100):
            if self.scenario.exists() and "pid" in json.loads(self.scenario.read_text(encoding="utf-8") or "{}"):
                break
            time.sleep(0.1)
        step = json.loads(self.scenario.read_text(encoding="utf-8"))["pid"]
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assertEqual(self.journal("stop")[-1]["reason"], "interrupted")
        for _ in range(50):
            try:
                os.kill(step, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail(f"the step (pid {step}) outlived the driver")
        self.assertFalse((self.root / ".git/rite/run-alpha.lock").exists())

    # --- stopping a run ----------------------------------------------------------------
    def start_driver(self, slow: float):
        import subprocess
        from fixtures import ROOT
        self.given(slow=slow)
        proc = subprocess.Popen([sys.executable, str(ROOT / "bin/rite.py"), "run", "alpha", "--json"],
                                cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        for _ in range(150):
            if self.scenario.exists() and "pid" in json.loads(self.scenario.read_text(encoding="utf-8") or "{}"):
                break
            time.sleep(0.1)
        return proc, json.loads(self.scenario.read_text(encoding="utf-8"))["pid"]

    def gone(self, pid: int) -> bool:
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            time.sleep(0.1)
        return False

    def test_stop_safe_lets_the_step_end_and_stops_before_the_next(self):
        proc, _ = self.start_driver(slow=2)
        code, out, err = self.fx.rite("run", "alpha", "--stop", "--safe", "--wait", "60", "--json")
        self.assertEqual(code, 0, err + out)
        res = json.loads(out)
        self.assertEqual((res["stopped"], res["clean"], res["kept"], res["unknown"]), ("flag", True, [], []))
        got = json.loads(proc.communicate(timeout=30)[0])
        self.assertEqual((got["stop"]["reason"], got["ok"], len(got["steps"])), ("stopped", True, 1))
        self.assertFalse((self.root / ".git/rite/run-alpha.stop").exists())
        self.assertEqual(self.fx.git("status", "--porcelain"), "")
        self.assertEqual(self.run_cycle("--dry-run")["next"]["kind"], "step")  # nothing in the way of the next

    def test_stop_kills_the_step_and_the_driver_says_so(self):
        proc, step = self.start_driver(slow=60)
        code, out, err = self.fx.rite("run", "alpha", "--stop", "--json")
        res = json.loads(out)
        self.assertEqual(res["stopped"], "term", err + out)
        proc.communicate(timeout=30)
        self.assertEqual(self.journal("stop")[-1]["reason"], "interrupted")
        self.assertTrue(self.gone(step), f"the step (pid {step}) outlived the stop")
        self.assertFalse((self.root / ".git/rite/run-alpha.lock").exists())
        self.assertIn("step-pid", [e["event"] for e in self.journal()])

    def test_stop_with_no_run_going(self):
        code, _, err = self.fx.rite("run", "alpha", "--stop")
        self.assertEqual(code, 1)
        self.assertIn("no run of alpha is going", err)
        code, out, err = self.fx.rite("run", "alpha", "--stop", "--safe", "--json")
        self.assertEqual((code, json.loads(out)["stopped"]), (0, "already"), err)

    def test_salvage_keeps_the_work_of_a_step_cut_short_and_lists_the_rest(self):
        from rite_lib import run as runmod
        from rite_lib.model import Project
        from rite_lib import config
        self.assertEqual(self.fx.rite("set", "ALP-TASK-01", "--files", "src/a.py")[0], 0)
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: files", "--allow-empty")
        project = Project(config.load(self.root))
        cycle = project.resolve_cycle("alpha")
        runmod._log(project, cycle, "r9", "start", pid=999999999)
        runmod._log(project, cycle, "r9", "step-start", n=1, command="execute-phase", prompt="/rite:execute-phase alpha 1")
        self.assertEqual(self.fx.rite("mark", "ALP-TASK-01", "in-progress")[0], 0)  # the step's state, not committed
        write(self.root / "src/a.py", "half done\n")
        write(self.root / "junk.txt", "scratch\n")
        code, _, err = self.fx.rite("run", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("--stop --safe", err)  # refused before a paid step finds the mess
        code, out, err = self.fx.rite("run", "alpha", "--stop", "--safe", "--json")
        self.assertEqual(code, 1, err + out)
        res = json.loads(out)
        self.assertEqual([(k["item"], k["paths"]) for k in res["kept"]], [("ALP-TASK-01", ["src/a.py"])])
        self.assertEqual((res["unknown"], res["in_progress"], res["clean"]), ([".: junk.txt"], ["ALP-TASK-01"], False))
        self.assertTrue(res["state_commit"])
        wip = self.fx.git("log", "--format=%B", "-1", res["kept"][0]["sha"])
        self.assertIn("wip: ", wip)
        self.assertIn("Refs: ALP-TASK-01", wip)
        self.assertEqual(self.fx.git("status", "--porcelain").strip(), "?? junk.txt")  # never discarded
        self.assertIn("**Interrupted**", (self.cyc / "01-harness.md").read_text(encoding="utf-8"))
        self.assertEqual(self.status("01-harness.md"), "in-progress")
        self.assertIn("salvage", [e["event"] for e in self.journal()])
        (self.root / "junk.txt").unlink()
        self.assertEqual(self.run_cycle("--dry-run")["next"]["prompt"], "/rite:execute-phase alpha 1")

    def test_salvage_works_in_the_runs_own_checkout(self):
        import shutil
        import subprocess
        from fixtures import rite
        from rite_lib import config, run as runmod
        from rite_lib.model import Project
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root.parent / f"{self.root.name}-cache")})
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(lambda: shutil.rmtree(os.environ["XDG_CACHE_HOME"], ignore_errors=True))
        self.assertEqual(self.fx.rite("set", "ALP-TASK-01", "--files", "src/a.py")[0], 0)
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: files", "--allow-empty")
        head = self.fx.git("rev-parse", "HEAD").strip()
        home = Project(config.load(self.root))
        cycle = home.resolve_cycle("alpha")
        inside, _ = runmod.prepare_worktree(home, cycle)
        runmod._log(home, cycle, "r9", "start", root=str(inside.root),
                    worktree={"path": str(inside.root), "branch": runmod.branch_name(cycle)})
        self.assertEqual(rite(inside.root, "mark", "ALP-TASK-01", "in-progress")[0], 0)
        write(inside.root / "src/a.py", "half done\n")
        code, out, err = self.fx.rite("run", "alpha", "--stop", "--safe", "--json")
        self.assertEqual(code, 0, err + out)
        res = json.loads(out)
        self.assertEqual(([k["item"] for k in res["kept"]], res["clean"], res["land"]),
                         (["ALP-TASK-01"], True, "rite run alpha --land"))
        on_branch = subprocess.run(["git", "-C", str(inside.root), "log", "--format=%s", "-3"],
                                   capture_output=True, text=True, check=True).stdout
        self.assertIn("wip: ", on_branch)
        self.assertEqual(subprocess.run(["git", "-C", str(inside.root), "status", "--porcelain"],
                                        capture_output=True, text=True).stdout, "")
        self.assertEqual(self.fx.git("rev-parse", "HEAD").strip(), head)  # nothing moved here

    def test_a_second_driver_on_the_same_cycle_is_refused(self):
        lock = self.root / ".git/rite/run-alpha.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getpid()), encoding="ascii")
        code, _, err = self.fx.rite("run", "alpha")
        self.assertEqual(code, 1)
        self.assertIn("already being driven", err)

    def test_a_step_of_a_run_never_pushes(self):
        from rite_lib import compose, config
        from rite_lib.model import Project
        (self.root / "rite.toml").write_text(
            (self.root / "rite.toml").read_text(encoding="utf-8") + '\n[commit]\npush = "after-each-item"\n',
            encoding="utf-8")
        project = Project(config.load(self.root))
        item = project.find_item("ALP-TASK-01", None)[1]
        with mock.patch.dict(os.environ, {"RITE_RUN": "1"}), \
                mock.patch.object(compose.gitutil, "push", side_effect=AssertionError("pushed")):
            self.assertEqual(compose._push_after_commit(project, item, False), [])


if __name__ == "__main__":
    unittest.main()
