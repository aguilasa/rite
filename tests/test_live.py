"""What `rite run` keeps of a step while it runs (rite_lib/live.py)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rite_lib import live  # noqa: E402


def say(kind, parent=None, **message):
    return json.dumps({"type": kind, "parent_tool_use_id": parent, "message": message})


def tool(tool_id, name, **given):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": given}


class LiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.live = live.Live(self.dir, "alpha", "r1", 2, every=0)
        self.addCleanup(self.live.close)

    def now(self):
        return live.read(self.dir, "alpha")

    def test_the_file_is_there_before_the_session_says_anything(self):
        self.assertEqual((self.now()["n"], self.now()["turns"], self.now()["activity"]), (2, 0, []))

    def test_actions_agents_turns_and_tokens(self):
        feed = self.live.feed
        feed(json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": "m"}))
        feed(say("assistant", content=[{"type": "text", "text": "Starting   the\nwave."},
                                       tool("a1", "Agent", description="ALP-TASK-01 worker", subagent_type="rite:rite-worker"),
                                       tool("a2", "Agent", description="ALP-TASK-02 worker")],
                 usage={"input_tokens": 10, "cache_read_input_tokens": 990, "output_tokens": 40}))
        feed(say("assistant", parent="a1", content=[tool("b1", "Bash", command="make   check\n" + "x" * 400)],
                 usage={"output_tokens": 7}))
        feed("not json at all")
        got = self.now()
        self.assertEqual((got["session_id"], got["turns"], got["output_tokens"], got["context_tokens"], got["tools"]),
                         ("s-1", 1, 47, 1000, 3))
        self.assertEqual(got["text"], "Starting the wave.")
        self.assertEqual([a["description"] for a in got["agents"]], ["ALP-TASK-01 worker", "ALP-TASK-02 worker"])
        last = got["activity"][-1]
        self.assertEqual((last["tool"], last["by"], len(last["text"])), ("Bash", "ALP-TASK-01 worker", live.CUT))
        self.assertTrue(last["text"].startswith("make check x"))
        self.assertTrue(got["last_output_at"])
        feed(say("user", content=[{"type": "tool_result", "tool_use_id": "a1"}]))  # one worker is back
        self.assertEqual([a["description"] for a in self.now()["agents"]], ["ALP-TASK-02 worker"])
        feed(json.dumps({"type": "result", "result": "done", "total_cost_usd": 1.5}))
        self.assertEqual((self.now()["agents"], self.live.result["total_cost_usd"]), ([], 1.5))

    def test_only_the_last_actions_are_kept(self):
        for i in range(live.KEEP_ACTIVITY + 5):
            self.live.feed(say("assistant", content=[tool(f"t{i}", "Read", file_path=f"/src/{i}.py")]))
        got = self.now()["activity"]
        self.assertEqual((len(got), got[-1]["text"], self.now()["tools"]),
                         (live.KEEP_ACTIVITY, f"/src/{live.KEEP_ACTIVITY + 4}.py", live.KEEP_ACTIVITY + 5))

    def test_the_end_removes_the_file_and_keeps_the_stream(self):
        self.live.feed(say("assistant", content=[]))
        self.live.close()
        self.assertIsNone(self.now())
        self.assertEqual(len((self.dir / "run-alpha/r1-02.jsonl").read_text(encoding="utf-8").splitlines()), 1)

    def test_streams_of_old_runs_are_dropped(self):
        for i in range(live.KEEP_RUNS + 3):
            live.Live(self.dir, "alpha", f"old{i}", 1, every=0).close()
        runs = {p.name.rsplit("-", 1)[0] for p in (self.dir / "run-alpha").glob("*.jsonl")}
        self.assertEqual(len(runs), live.KEEP_RUNS)
        self.assertIn(f"old{live.KEEP_RUNS + 2}", runs)


if __name__ == "__main__":
    unittest.main()
