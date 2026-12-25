"""`rite serve`: port fallback, the board's API, and the change events it pushes."""

import json
import os
import queue
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from fixtures import Fixture, fields, write
from rite_lib import board, config
from rite_lib.model import RiteError


def _listening(port: int = 0) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", port))
    s.listen()
    return s


class BindTest(unittest.TestCase):
    def test_taken_port_moves_to_the_next(self):
        taken = _listening()
        port = taken.getsockname()[1]
        try:
            server = board.bind("127.0.0.1", port, tries=20)
        except RiteError:
            self.skipTest("the ports after the taken one are busy too")
        try:
            self.assertGreater(server.server_address[1], port)
            self.assertEqual(board.url_of(server), f"http://127.0.0.1:{server.server_address[1]}/")
        finally:
            server.server_close()
            taken.close()

    def test_no_free_port_is_an_error(self):
        taken = _listening()
        try:
            with self.assertRaisesRegex(RiteError, "no free port"):
                board.bind("127.0.0.1", taken.getsockname()[1], tries=1)
        finally:
            taken.close()


class BoardTest(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture("subfolder")
        self.root = self.fx.root
        arch = self.root / "docs/rite/cycles/archive/old"
        write(arch / "progress.json", '{"schema": 1, "cycle": "old", "prefix": "OLD", "tasks": []}')
        self.board = board.Board(self.root, poll=0.05)
        self.server = board.bind("127.0.0.1", _free_port(), tries=50)
        self.server.board = self.board
        self.server.token = "t0ken"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self.board.watch, daemon=True).start()
        self.assertTrue(self.board.watching.wait(5), "the watcher took no snapshot")
        self.url = board.url_of(self.server)

    def tearDown(self):
        self.board.close()
        self.server.shutdown()
        self.server.server_close()
        self.fx.cleanup()

    def get(self, path: str):
        with urllib.request.urlopen(self.url + path.lstrip("/"), timeout=5) as res:
            body = res.read().decode("utf-8")
            return json.loads(body) if res.headers.get_content_type() == "application/json" else body

    def status_of(self, path: str) -> int:
        try:
            urllib.request.urlopen(self.url + path.lstrip("/"), timeout=5).close()
        except urllib.error.HTTPError as exc:
            return exc.code
        return 200

    def test_page(self):
        page = self.get("/")
        self.assertIn('<div id="app"', page)
        self.assertIn("data-filters", page)

    def test_cycles_open_and_closed(self):
        data = self.get("/api/cycles")
        self.assertEqual([c["name"] for c in data["open"]], ["alpha", "beta"])
        self.assertEqual([c["folder"] for c in data["closed"]], ["docs/rite/cycles/archive/old"])
        alpha = data["open"][0]
        self.assertEqual((alpha["prefix"], alpha["tasks"]["total"], alpha["open_fixes"]), ("ALP", 3, 0))
        self.assertIsNone(alpha["seq"])

    def test_cycles_follow_seq_not_their_names(self):
        code, _, err = self.fx.rite("set-cycle", "--cycle", "beta", "--seq", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual([(c["name"], c["seq"]) for c in self.get("/api/cycles")["open"]],
                         [("beta", 1), ("alpha", None)])

    def test_cycle_has_the_columns_of_the_markdown_views(self):
        self.fx.rite("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Broken", "--severity", "high")
        data = self.get("/api/cycle?folder=docs/rite/cycles/alpha")
        self.assertEqual([t["id"] for t in data["tasks"]], ["ALP-TASK-01", "ALP-TASK-02", "ALP-TASK-03"])
        self.assertEqual(list(data["tasks"][0]), [*board.TASK_COLUMNS, "exec"])
        self.assertEqual(data["tasks"][1]["depends_on"], ["ALP-TASK-01"])
        self.assertIsNone(data["tasks"][0]["review"])  # pending: nothing to review yet
        self.assertEqual(list(data["fixes"][0]), list(board.FIX_COLUMNS))
        self.assertEqual((data["fixes"][0]["origin"], data["fixes"][0]["severity"]), ("ALP-TASK-01", "high"))

    def test_the_cycle_carries_every_value_a_filter_can_take(self):
        vocab = self.get("/api/cycle?folder=docs/rite/cycles/alpha")["vocab"]
        self.assertEqual(vocab["tasks"]["status"], list(config.TASK_STATUSES))
        self.assertEqual(vocab["tasks"]["review"], ["awaiting", "in review", "changes", "approved"])
        self.assertEqual(vocab["tasks"]["type"], ["feature", "tool", "research", "verification", "closing"])
        self.assertEqual(vocab["fixes"], {"severity": list(config.SEVERITIES), "status": list(config.FIX_STATUSES)})
        # the project's own task types, in the order rite.toml gives them
        toml = self.root / "rite.toml"
        toml.write_text(toml.read_text(encoding="utf-8") + '\n[vocab]\ntask_types = ["spike", "feature", "closing"]\n',
                        encoding="utf-8")
        vocab = self.get("/api/cycle?folder=docs/rite/cycles/alpha")["vocab"]
        self.assertEqual(vocab["tasks"]["type"], ["spike", "feature", "closing"])

    def test_tasks_carry_their_execution_order_and_the_cycle_its_phases(self):
        # a task split late: a higher ID that runs first in its phase
        code, out, err = self.fx.rite("new-task", "--cycle", "alpha", "--title", "Split late", "--type", "feature",
                                      "--phase", "1", "--source-of-truth", "/docs/plans/P.md#1", "--json")
        self.assertEqual(code, 0, err)
        late = json.loads(out)["id"]
        code, _, err = self.fx.rite("set-cycle", "--cycle", "alpha", "--order",
                                    f"{late},ALP-TASK-01,ALP-TASK-02,ALP-TASK-03")
        self.assertEqual(code, 0, err)
        data = self.get("/api/cycle?folder=docs/rite/cycles/alpha")
        self.assertEqual([(t["id"], t["exec"]) for t in data["tasks"]],
                         [(late, 0), ("ALP-TASK-01", 1), ("ALP-TASK-02", 2), ("ALP-TASK-03", 3)])
        self.assertEqual(data["phases"], ["1", "2"])

    def test_item_markdown(self):
        data = self.get("/api/item?folder=docs/rite/cycles/alpha&id=ALP-TASK-02")
        self.assertEqual((data["title"], data["kind"], data["path"]),
                         ("Report", "task", "docs/rite/cycles/alpha/02-report.md"))
        self.assertIn("# ALP-TASK-02 — Report", data["markdown"])

    def test_unknown_or_outside_is_404(self):
        self.assertEqual(self.status_of("/api/item?folder=docs/rite/cycles/alpha&id=ALP-TASK-99"), 404)
        self.assertEqual(self.status_of("/api/cycle?folder=../.."), 404)
        self.assertEqual(self.status_of("/api/item?folder=docs/plans&id=x"), 404)
        self.assertEqual(self.status_of("/nothing"), 404)

    def test_a_status_change_is_pushed(self):
        q = self.board.subscribe()
        self.fx.rite("mark", "ALP-TASK-01", "blocked", "--reason", "waiting")
        self.assertEqual(q.get(timeout=5), {"folders": ["docs/rite/cycles/alpha"], "run": [], "cycles": False})

    def test_a_new_cycle_changes_the_list(self):
        q = self.board.subscribe()
        write(self.root / "docs/rite/cycles/gamma/progress.json",
              '{"schema": 1, "cycle": "gamma", "prefix": "GAM", "tasks": []}')
        self.assertEqual(q.get(timeout=5), {"folders": ["docs/rite/cycles/gamma"], "run": [], "cycles": True})

    def test_the_watcher_outlives_a_broken_state_file(self):
        q = self.board.subscribe()
        progress = self.root / "docs/rite/cycles/beta/progress.json"
        good = progress.read_text(encoding="utf-8")
        progress.write_text("{", encoding="utf-8")
        q.get(timeout=5)
        self.assertEqual(self.status_of("/api/cycle?folder=docs/rite/cycles/beta"), 503)
        progress.write_text(good + "\n", encoding="utf-8")
        self.assertIn("docs/rite/cycles/beta", q.get(timeout=5)["folders"])
        self.assertEqual(self.get("/api/cycle?folder=docs/rite/cycles/beta")["name"], "beta")

    def test_event_stream(self):
        lines: queue.Queue = queue.Queue()

        def read():
            with urllib.request.urlopen(self.url + "api/events", timeout=10) as res:
                for raw in res:
                    lines.put(raw.decode("utf-8").rstrip("\n"))

        threading.Thread(target=read, daemon=True).start()
        self.assertEqual(lines.get(timeout=5), "retry: 2000")
        self.fx.rite("mark", "BET-TASK-01", "in-progress")
        got = [lines.get(timeout=5) for _ in range(3)]
        self.assertEqual(got[1:], ["event: change", 'data: {"folders": ["docs/rite/cycles/beta"], "run": [], "cycles": false}'])

    # --- a run, as the journal tells it ---------------------------------------------------
    def journal(self, *events):
        from rite_lib import run as runmod
        project = self.board.project()
        cycle = project.load_cycle(self.root / "docs/rite/cycles/alpha")
        for event, data in events:
            runmod._log(project, cycle, data.pop("run", "r1"), event, **data)
        return project, cycle

    def run_of(self):
        return self.get("/api/cycle?folder=docs%2Frite%2Fcycles%2Falpha")["run"]

    def test_a_cycle_never_driven_has_no_run(self):
        self.assertIsNone(self.run_of())

    def test_a_step_under_way_shows_before_it_ends(self):
        from rite_lib import run as runmod
        project, cycle = self.journal(
            ("start", {"phase": "1", "gate": "human", "pid": os.getpid(),
                       "limits": {"max_steps": 40, "budget_usd": 15, "step_timeout_s": 2700}}),
            ("step-start", {"n": 1, "command": "execute-phase", "args": ["alpha", "1"], "phase": "1",
                            "why": "2 task(s) of phase 1 can run", "prompt": "/rite:execute-phase alpha 1",
                            "model": "sonnet"}))
        lock = runmod.run_dir(project) / "run-alpha.lock"
        lock.write_text(str(os.getpid()), encoding="ascii")
        self.addCleanup(lambda: lock.unlink(missing_ok=True))
        run = self.run_of()
        self.assertTrue(run["running"])
        self.assertEqual((run["current"]["n"], run["current"]["prompt"], run["current"]["model"]),
                         (1, "/rite:execute-phase alpha 1", "sonnet"))
        self.assertEqual((run["steps"], run["limits"]["budget_usd"], run["phase"]), ([], 15, "1"))
        listed = self.get("/api/cycles")["open"][0]["run"]
        self.assertEqual((listed["running"], listed["current"]["command"], listed["steps"]), (True, "execute-phase", 0))
        lock.write_text("999999999", encoding="ascii")  # the driver died: its lock is not a run
        run = self.run_of()
        self.assertEqual((run["running"], run["stop"], run["current"]["n"]), (False, None, 1))

    def test_a_step_under_way_says_how_long_its_kind_usually_takes(self):
        from rite_lib import run as runmod
        project, cycle = self.journal(
            ("start", {"run": "r0"}),
            ("step", {"run": "r0", "n": 1, "command": "execute-phase", "seconds": 300, "units": 2, "changed": True}),
            ("step", {"run": "r0", "n": 2, "command": "execute-phase", "seconds": 500, "units": 2, "changed": True}),
            ("stop", {"run": "r0", "reason": "gate", "detail": "x"}),
            ("start", {"pid": os.getpid(), "limits": {"max_steps": 40}}),
            ("step-start", {"n": 1, "command": "execute-phase", "args": ["alpha", "1"], "phase": "1",
                            "prompt": "/rite:execute-phase alpha 1", "units": 3}))
        lock = runmod.run_dir(project) / "run-alpha.lock"
        lock.write_text(str(os.getpid()), encoding="ascii")
        self.addCleanup(lambda: lock.unlink(missing_ok=True))
        run = self.run_of()
        self.assertEqual((run["running"], run["current"]["units"], run["current"]["expected_s"]), (True, 3, 600))
        self.assertTrue(run["estimate"]["low_s"])
        self.assertIn("per item", run["estimate"]["time_basis"])

    def test_a_stopped_run_says_what_each_step_did_and_what_is_next(self):
        self.journal(
            ("start", {"run": "r0"}), ("step", {"run": "r0", "n": 1, "prompt": "/rite:execute alpha", "seconds": 30,
                                                "cost_usd": 0.5, "changed": True}),
            ("stop", {"run": "r0", "reason": "max-steps", "detail": "one was enough"}),
            ("start", {"limits": {"max_steps": 40}}),
            ("step-start", {"n": 1, "command": "fix-all", "prompt": "/rite:fix-all alpha"}),
            ("step", {"n": 1, "command": "fix-all", "prompt": "/rite:fix-all alpha", "why": "1 fix open", "seconds": 61.5,
                      "cost_usd": 0.4, "turns": 12, "changed": True, "closed": ["FIX-ALP-001"], "opened": [],
                      "denied": [], "audit": [], "check_errors": [], "result": "x" * 3000,
                      "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 7}}),
            ("verify", {"step": 1, "ran": [{"id": "FIX-ALP-001", "verdict": "green"}], "opened": []}),
            ("decision", {"id": "DEC-ALP-001", "item": "FIX-ALP-002", "kind": "rounds"}),
            ("stop", {"reason": "decisions", "detail": "1 decision waits"}))
        run = self.run_of()
        self.assertEqual((run["running"], run["current"], run["stop"]["reason"]), (False, None, "decisions"))
        self.assertIn("/rite:decide", run["advice"])
        step = run["steps"][0]
        self.assertEqual((step["closed"], step["turns"], step["usage"], len(step["result"])),
                         (["FIX-ALP-001"], 12, {"input": 100, "cached": 90, "output": 7}, 1500))
        self.assertEqual([e["text"] for e in step["events"]],
                         ["verified closed fixes: FIX-ALP-001 green", "asked DEC-ALP-001 (rounds) about FIX-ALP-002"])
        self.assertEqual([e["step"] for e in run["events"]], [1, 1])
        self.assertEqual((run["cost_usd"], run["total_cost_usd"]), (0.4, 0.9))
        self.assertEqual([(p["id"], p["steps"], p["stop"], p["cost_usd"]) for p in run["previous"]],
                         [("r0", 1, "max-steps", 0.5)])
        self.assertEqual(run["dropped"], [])

    def test_what_the_step_under_way_does_is_served_and_pushed_apart_from_the_cycle(self):
        from rite_lib import live, run as runmod
        project, cycle = self.journal(
            ("start", {"pid": os.getpid(), "repos": {".": str(self.root)}}),
            ("step-start", {"n": 1, "command": "execute", "prompt": "/rite:execute alpha",
                            "heads": {".": self.fx.git("rev-parse", "HEAD").strip()}}))
        folder = runmod.run_dir(project)
        (folder / "run-alpha.lock").write_text(str(os.getpid()), encoding="ascii")
        self.addCleanup(lambda: (folder / "run-alpha.lock").unlink(missing_ok=True))
        time.sleep(0.3)  # the watcher has seen the journal
        q = self.board.subscribe()
        watch = live.Live(folder, "alpha", "r1", 1, every=0)
        self.addCleanup(watch.close)
        watch.feed(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "make check"}}]}}))
        self.assertEqual(q.get(timeout=5), {"folders": [], "run": ["docs/rite/cycles/alpha"], "cycles": False})
        (self.root / "new.txt").write_text("x", encoding="utf-8")
        self.fx.git("add", "new.txt")
        self.fx.git("commit", "-q", "-m", "feat: a commit of the step")
        got = self.get("/api/run?folder=docs%2Frite%2Fcycles%2Falpha")
        current = got["run"]["current"]
        self.assertEqual((got["folder"], current["live"]["activity"][0]["text"], current["live"]["tools"]),
                         ("docs/rite/cycles/alpha", "make check", 1))
        self.assertEqual([c["subject"] for c in current["commits"]], ["feat: a commit of the step"])
        self.board.show_activity = False  # served to other machines: the counters, not the commands
        hidden = self.run_of()["current"]["live"]
        self.assertEqual((hidden.get("activity"), hidden["tools"], hidden["hidden"]), (None, 1, True))
        watch.feed(json.dumps({"type": "assistant", "message": {"content": []}}))
        other = live.Live(folder, "alpha", "another-run", 1, every=0)  # a file some other step left
        self.addCleanup(other.close)
        self.assertNotIn("live", self.run_of()["current"])

    def test_the_rail_of_the_phase_the_estimate_and_what_would_run_next(self):
        self.journal(("start", {"gate": "human"}),
                     ("step-start", {"n": 1, "command": "execute-phase", "phase": "1", "prompt": "/rite:execute-phase alpha 1"}))
        run = self.run_of()  # the driver died in the step: nothing runs, the state says what is left
        self.assertEqual(run["rail"]["phase"], "1")
        self.assertEqual([(s["name"], s["state"]) for s in run["rail"]["stages"]],
                         [("execute", "todo"), ("review", "—"), ("fix", "—"), ("phase review", "todo")])
        self.assertEqual(run["estimate"]["steps"][0], "execute-phase")
        self.assertGreater(run["estimate"]["high_usd"], run["estimate"]["low_usd"])
        self.assertTrue(run["next"]["prompt"].startswith("/rite:execute"))

    def test_a_run_in_its_own_checkout_is_shown_from_there_until_it_lands(self):
        from rite_lib import run as runmod
        home = self.board.project()
        cycle = home.resolve_cycle("alpha")
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root.parent / f"{self.root.name}-cache")})
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(lambda: shutil.rmtree(os.environ["XDG_CACHE_HOME"], ignore_errors=True))
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: the archive of the fixture")
        inside, there = runmod.prepare_worktree(home, cycle)
        runmod._log(home, cycle, "r1", "start", root=str(inside.root),
                    worktree={"path": str(inside.root), "branch": runmod.branch_name(cycle)})
        folder = "docs%2Frite%2Fcycles%2Falpha"
        self.assertIsNone(self.get(f"/api/cycle?folder={folder}")["viewing"])  # nothing ahead: this checkout
        time.sleep(0.3)
        q = self.board.subscribe()
        from fixtures import rite
        code, out, err = rite(inside.root, "begin", "task", "--id", "ALP-TASK-01", "--cycle", "alpha")
        self.assertEqual(code, 0, err + out)
        # started, not committed yet: the run's branch is not ahead, its checkout is the newer one (#34)
        got = self.get(f"/api/cycle?folder={folder}")
        self.assertEqual((got["viewing"]["ahead"], got["tasks"][0]["status"]), (0, "in-progress"))
        self.assertGreater(got["viewing"]["uncommitted"], 0)
        subprocess.run(["git", "-C", str(inside.root), "commit", "-q", "-am", "chore: begin"], check=True)
        self.assertIn("docs/rite/cycles/alpha", q.get(timeout=5)["folders"])  # the watcher follows that checkout
        got = self.get(f"/api/cycle?folder={folder}")
        self.assertEqual((got["viewing"]["ahead"], got["viewing"]["branch"]), (1, "rite/run-alpha"))
        self.assertEqual(got["tasks"][0]["status"], "in-progress")
        self.assertEqual(home.resolve_cycle("alpha").tasks[0].status, "pending")  # here nothing moved
        self.assertEqual(self.get(f"/api/item?folder={folder}&id=ALP-TASK-01")["status"], "in-progress")

    def test_a_fix_a_run_started_shows_before_its_commit(self):
        from fixtures import rite
        from rite_lib import run as runmod
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root.parent / f"{self.root.name}-cache")})
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(lambda: shutil.rmtree(os.environ["XDG_CACHE_HOME"], ignore_errors=True))
        code, out, err = rite(self.root, "new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "x",
                              "--severity", "low", "--json")
        self.assertEqual(code, 0, err + out)
        fix = json.loads(out)["id"]
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: a fix")
        home = self.board.project()
        cycle = home.resolve_cycle("alpha")
        inside, _ = runmod.prepare_worktree(home, cycle)
        runmod._log(home, cycle, "r1", "start", root=str(inside.root),
                    worktree={"path": str(inside.root), "branch": runmod.branch_name(cycle)})
        folder = "docs%2Frite%2Fcycles%2Falpha"
        self.assertIsNone(self.get(f"/api/cycle?folder={folder}")["viewing"])  # clean there, nothing ahead
        code, out, err = rite(inside.root, "begin", "fix", "--id", fix, "--cycle", "alpha")
        self.assertEqual(code, 0, err + out)
        got = self.get(f"/api/cycle?folder={folder}")
        self.assertEqual((got["viewing"]["ahead"], [f["status"] for f in got["fixes"] if f["id"] == fix]),
                         (0, ["in-progress"]))

    # --- answering a queued decision ---------------------------------------------------
    def asked(self) -> str:
        fix = json.loads(self.fx.rite("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t",
                                      "--severity", "low", "--json")[1])["id"]
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: fix item")
        code, out, err = self.fx.rite("decision", "new", "--cycle", "alpha", "--item", fix, "--block",
                                      "--question", "Defer it?", "--option", "defer", "--option", "fix now",
                                      "--recommended", "fix now", "--json")
        self.assertEqual(code, 0, err)
        self.fix = fix
        return json.loads(out)["id"]

    def post(self, body: dict, headers: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.url + "api/decision", data=data, method="POST",
                                     headers={"Content-Type": "application/json", "X-Rite-Token": "t0ken",
                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_the_page_carries_its_token(self):
        page = self.get("/")
        self.assertIn("const TOKEN = 't0ken';", page)
        self.assertNotIn("__RITE_TOKEN__", page)

    def test_a_decision_is_answered_from_the_board(self):
        dec = self.asked()
        folder = "docs/rite/cycles/alpha"
        code, done = self.post({"folder": folder, "id": dec, "answer": "fix now"})
        self.assertEqual(code, 200, done)
        self.assertEqual((done["answer"], done["unblocked"]), ("fix now", self.fix))
        self.assertEqual(self.fx.git("log", "-1", "--format=%s").strip(), f"chore(rite): decide {dec}")
        self.assertEqual(fields(next((self.root / folder).glob(f"{self.fix}*")))["status"], "pending")
        self.assertEqual(self.get(f"/api/cycle?folder={folder}")["decisions"], [])
        self.assertEqual(self.post({"folder": folder, "id": dec, "answer": "defer"})[0], 409)

    def test_the_users_own_words_and_a_note_are_kept(self):
        dec = self.asked()
        code, done = self.post({"folder": "docs/rite/cycles/alpha", "id": dec, "answer": "split it", "note": "later"})
        self.assertEqual((code, done["answer"], done["note"]), (200, "split it", "later"))

    def test_a_write_from_anywhere_else_is_refused(self):
        dec = self.asked()
        body = {"folder": "docs/rite/cycles/alpha", "id": dec, "answer": "defer"}
        port = self.server.server_address[1]
        for headers in ({"X-Rite-Token": ""}, {"X-Rite-Token": "wrong"}, {"Host": f"evil.example:{port}"},
                        {"Origin": "http://evil.example"}):
            self.assertEqual(self.post(body, headers)[0], 403, headers)
        self.assertEqual(len(self.get("/api/cycle?folder=docs/rite/cycles/alpha")["decisions"]), 1)

    def asked_in_run(self):
        """A decision the run queued in its own checkout, blocking a fix: nothing of it here."""
        from fixtures import rite
        from rite_lib import run as runmod
        cache = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root.parent / f"{self.root.name}-cache")})
        cache.start()
        self.addCleanup(cache.stop)
        self.addCleanup(lambda: shutil.rmtree(os.environ["XDG_CACHE_HOME"], ignore_errors=True))
        fix = json.loads(self.fx.rite("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "t",
                                      "--severity", "low", "--json")[1])["id"]
        self.fx.git("add", "-A")
        self.fx.git("commit", "-q", "-m", "chore: fix item")
        home = self.board.project()
        cycle = home.resolve_cycle("alpha")
        inside, _ = runmod.prepare_worktree(home, cycle)
        runmod._log(home, cycle, "r1", "start", root=str(inside.root),
                    worktree={"path": str(inside.root), "branch": runmod.branch_name(cycle)})
        code, out, err = rite(inside.root, "decision", "new", "--cycle", "alpha", "--item", fix, "--block",
                              "--question", "Defer it?", "--option", "defer", "--option", "fix now", "--json")
        self.assertEqual(code, 0, err + out)
        self.fix, self.inside = fix, inside
        return home, cycle, json.loads(out)["id"]

    def test_a_decision_in_the_runs_checkout_is_answered_there(self):
        from rite_lib import decisions
        home, cycle, dec = self.asked_in_run()
        head = self.fx.git("rev-parse", "HEAD").strip()
        folder = "docs/rite/cycles/alpha"
        shown = self.get(f"/api/cycle?folder={folder}")["decisions"]
        self.assertEqual([(d["id"], d["in_run"], d["queued"]) for d in shown], [(dec, True, None)])
        code, done = self.post({"folder": folder, "id": dec, "answer": "fix now"})
        self.assertEqual(code, 200, done)
        self.assertEqual((done["where"], done["queued"], done["unblocked"], done["land"]),
                         ("run", False, self.fix, "rite run alpha --land"))
        there = self.inside.resolve_cycle("alpha")
        self.assertEqual(decisions.find(there, dec)["answer"], "fix now")
        self.assertEqual(there.by_id()[self.fix].status, "pending")
        log = subprocess.run(["git", "-C", str(self.inside.root), "log", "-1", "--format=%s"],
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(log, f"chore(rite): decide {dec}")
        self.assertEqual(self.fx.git("rev-parse", "HEAD").strip(), head)  # nothing moved here
        self.assertEqual(self.get(f"/api/cycle?folder={folder}")["decisions"], [])
        self.assertEqual(self.post({"folder": folder, "id": dec, "answer": "defer"})[0], 409)

    def test_an_answer_given_while_a_step_runs_waits_for_it(self):
        from rite_lib import decisions, run as runmod
        home, cycle, dec = self.asked_in_run()
        lock = runmod.run_dir(home) / "run-alpha.lock"
        lock.write_text(str(os.getpid()), encoding="ascii")
        self.addCleanup(lambda: lock.unlink(missing_ok=True))
        folder = "docs/rite/cycles/alpha"
        code, done = self.post({"folder": folder, "id": dec, "answer": "defer", "note": "later"})
        self.assertEqual((code, done["queued"], done["commit"]), (200, True, None), done)
        there = self.inside.resolve_cycle("alpha")
        self.assertEqual(decisions.find(there, dec)["status"], "open")  # not under the step's feet
        shown = self.get(f"/api/cycle?folder={folder}")["decisions"]
        self.assertEqual((shown[0]["queued"]["answer"], shown[0]["queued"]["note"]), ("defer", "later"))
        code, err = self.post({"folder": folder, "id": dec, "answer": "fix now"})
        self.assertEqual(code, 409, err)
        self.assertIn("queued", err["error"])
        # the driver, between two steps
        applied = runmod.apply_queued(self.inside, there, "r1")
        self.assertEqual([(a["id"], a["answer"], a["unblocked"]) for a in applied], [(dec, "defer", self.fix)])
        self.assertEqual(runmod.queued(home, cycle), {})
        there = self.inside.resolve_cycle("alpha")
        self.assertEqual((decisions.find(there, dec)["note"], there.by_id()[self.fix].status), ("later", "pending"))
        events = [e for e in runmod.read_journal(home, cycle) if e.get("event") == "answered"]
        self.assertEqual([(e["id"], e["answer"]) for e in events], [(dec, "defer")])
        self.assertEqual(self.get(f"/api/cycle?folder={folder}")["decisions"], [])

    def test_the_cli_lists_and_answers_a_decision_of_the_runs_checkout(self):
        home, cycle, dec = self.asked_in_run()
        code, out, err = self.fx.rite("decision", "list", "--cycle", "alpha", "--json")
        self.assertEqual(code, 0, err)
        listed = json.loads(out)
        self.assertEqual((listed["open"], [(d["id"], d["in_run"]) for d in listed["decisions"]]), (1, [(dec, True)]))
        code, out, err = self.fx.rite("decision", "answer", dec, "--cycle", "alpha", "--answer", "fix now")
        self.assertEqual(code, 0, err)
        self.assertIn("in the run's checkout", out)
        self.assertIn("rite run alpha --land", out)
        code, out, err = self.fx.rite("decision", "check", dec, "--cycle", "alpha")
        self.assertEqual(code, 0, err + out)
        self.assertEqual(json.loads(self.fx.rite("decision", "list", "--cycle", "alpha", "--json")[1])["open"], 0)

    def test_a_bad_answer_is_refused(self):
        dec = self.asked()
        folder = "docs/rite/cycles/alpha"
        self.assertEqual(self.post({"folder": folder, "id": "DEC-ALP-099", "answer": "x"})[0], 404)
        self.assertEqual(self.post({"folder": "nowhere", "id": dec, "answer": "x"})[0], 404)
        self.assertEqual(self.post({"folder": folder, "id": dec, "answer": "  "})[0], 400)

    def test_every_view_mounts_in_a_browser(self):
        """The page itself, in a real browser: needs Chrome and the CDN, so it runs only when asked."""
        chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        if os.environ.get("RITE_BROWSER_TESTS") != "1" or not chrome:
            self.skipTest("set RITE_BROWSER_TESTS=1 with Chrome on PATH")
        folder = "docs%2Frite%2Fcycles%2Falpha"
        with tempfile.TemporaryDirectory() as profile:
            for view in ("#/", f"#/cycle/{folder}?tab=fixes", f"#/item/{folder}/ALP-TASK-01"):
                run = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                                      f"--user-data-dir={profile}", "--enable-logging=stderr", "--timeout=5000",
                                      "--dump-dom", self.url + view], capture_output=True, text=True, timeout=60)
                self.assertNotIn("Uncaught", run.stderr, view)
                self.assertIn('<div id="app"', run.stdout, view)
                self.assertNotIn('<div id="app" v-cloak', run.stdout, view)


def _free_port() -> int:
    s = _listening()
    port = s.getsockname()[1]
    s.close()
    return port


if __name__ == "__main__":
    unittest.main()
