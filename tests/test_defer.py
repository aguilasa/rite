"""`rite defer`: a fix that is real and still there, left out of the cycle by the user's decision (#31).

Neither done (nothing was fixed) nor stale (the symptom was just measured): it closes with its reason
and where the problem is tracked, so the cycle can close without lying about it."""

import json
import unittest

from fixtures import set_fields
from test_cli import FixtureCase, fields

URL = "https://example.invalid/issues/1"


class DeferTest(FixtureCase):
    def setUp(self):
        super().setUp()
        self.fix = self.js("new-fix", "--cycle", "alpha", "--origin", "ALP-TASK-01", "--title", "Driver-only glitch",
                           "--severity", "high")["id"]
        self.path = self.root / "docs/rite/cycles/alpha" / f"{self.fix}.md"

    def defer(self, *extra: str) -> dict:
        return self.js("defer", self.fix, "--reason", "out of scope: one software driver only", *extra)

    def warnings(self) -> list[str]:
        _, out, _ = self.fx.rite("check", "--json", "--all")
        return [f["message"] for f in json.loads(out)["findings"] if f["level"] == "warn"]

    def test_defer_closes_with_reason_and_tracked_in_and_no_commit(self):
        res = self.defer("--tracked-in", URL)
        self.assertEqual((res["status"], res["tracked_in"]), ("deferred", URL))
        f = fields(self.path)
        self.assertEqual((f["status"], f["tracked_in"], f["done_commit"]), ("deferred", URL, None))
        self.assertRegex(str(f["done_on"]), r"^\d{4}-\d{2}-\d{2}$")
        text = self.path.read_text(encoding="utf-8")
        self.assertIn(f"**Deferred** (", text)
        self.assertIn(f"one software driver only — tracked in {URL}", text)
        self.assertEqual(self.check_errors("--all"), [])

    def test_a_blocked_fix_can_be_deferred_and_its_block_goes(self):
        self.ok("mark", self.fix, "blocked", "--reason", "needs the driver", "--unblocked-by", "false")
        self.defer("--tracked-in", URL)
        f = fields(self.path)
        self.assertEqual((f["status"], f.get("unblocked_by")), ("deferred", None))
        self.assertEqual(self.check_errors("--all"), [])

    def test_refused_without_reason_or_when_not_an_open_fix(self):
        code, out, err = self.fx.rite("defer", self.fix, "--reason", "  ")
        self.assertNotEqual(code, 0)
        self.assertIn("defer needs --reason", err + out)
        code, out, err = self.fx.rite("defer", "ALP-TASK-01", "--reason", "x")
        self.assertNotEqual(code, 0)
        self.assertIn("skipped", err + out)
        self.defer()
        code, out, err = self.fx.rite("defer", self.fix, "--reason", "again")
        self.assertNotEqual(code, 0)
        self.assertIn("defer closes an open fix", err + out)

    def test_mark_does_not_defer(self):
        code, out, err = self.fx.rite("mark", self.fix, "deferred", "--reason", "x")
        self.assertNotEqual(code, 0)
        self.assertIn("'defer' for deferred", err + out)

    def test_it_no_longer_blocks_the_cycle_nor_is_picked_or_reproduced(self):
        _, out, _ = self.fx.rite("archive", "alpha", "--dry-run", "--json")
        self.assertTrue(any(b.startswith(f"{self.fix} is open") for b in json.loads(out)["blockers"]), out)
        self.defer("--tracked-in", URL)
        _, out, _ = self.fx.rite("archive", "alpha", "--dry-run", "--json")
        self.assertFalse(any(b.startswith(self.fix) for b in json.loads(out)["blockers"]), out)
        _, out, _ = self.fx.rite("next", "fix", "--cycle", "alpha", "--json")
        self.assertNotEqual(json.loads(out)["id"], self.fix)
        _, out, _ = self.fx.rite("reproduce", "--all", "--cycle", "alpha", "--json")
        self.assertNotIn(self.fix, [f["id"] for f in json.loads(out)["fixes"]])

    def test_stats_and_retro_count_it_apart(self):
        self.defer("--tracked-in", URL)
        fixes = self.js("stats", "alpha")["fixes"]
        self.assertEqual((fixes["deferred"], fixes["done"], fixes["stale"]), (1, 0, 0))
        retro = self.js("retro-suggest", "alpha")
        self.assertEqual(retro["deferred"], [{"fix": self.fix, "title": "Driver-only glitch", "severity": "high",
                                              "tracked_in": URL}])
        self.assertNotIn(self.fix, [k["fix"] for k in retro["keep"]])

    def test_status_lists_it_apart_with_where_it_is_tracked(self):
        self.defer("--tracked-in", URL)
        cyc = self.js("status", "--cycle", "alpha")["cycles"][0]
        self.assertEqual(cyc["deferred_fixes"], {self.fix: URL})
        self.assertEqual(cyc["open_fixes"]["high"], 0)
        self.assertIn(f"deferred: {self.fix} ({URL})", self.ok("status", "--cycle", "alpha"))

    def test_a_high_fix_deferred_without_tracked_in_warns(self):
        self.defer()
        self.assertTrue(any("without tracked_in" in w for w in self.warnings()), self.warnings())

    def test_mark_pending_reopens_it(self):
        self.defer("--tracked-in", URL)
        self.ok("mark", self.fix, "pending", "--reason", "back in scope")
        f = fields(self.path)
        self.assertEqual((f["status"], f.get("done_on")), ("pending", None))
        self.assertIn("**Deferred** (", self.path.read_text(encoding="utf-8"))
        self.assertTrue(any("tracked_in is set but status is pending" in w for w in self.warnings()))

    def test_check_refuses_a_deferred_fix_with_a_commit(self):
        self.defer("--tracked-in", URL)
        set_fields(self.path, {"done_commit": "abc1234"})
        self.assertTrue(any("no commit is borrowed" in e for e in self.check_errors("--all")))


if __name__ == "__main__":
    unittest.main()
