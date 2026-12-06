"""The Bash guard: protected paths for every session, the run's own checkouts for a step of `rite run`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fixtures import ROOT, Fixture

from rite_lib import config, guard

HOOK = ROOT / "hooks" / "guard_bash.py"


class GuardBashTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="rite-guard-")
        self.home = Path(self._tmp.name).resolve()
        (self.home / "rite").mkdir()
        self.roms = self.home / "ROMs"
        (self.home / "rite/guards.toml").write_text(f'protected = ["{self.roms}"]\n', encoding="utf-8")
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture("subfolder")
        self.addCleanup(self.fx.cleanup)
        self.cfg = config.load(start=self.fx.root)

    def why(self, command: str, *, in_run: bool = False, cwd: Path | None = None) -> str | None:
        return guard.check_command(self.cfg, command, cwd or self.fx.root, in_run=in_run, roots=[self.fx.root])

    def test_a_protected_path_is_refused_in_any_session(self):
        for command in (f"rm -rf {self.roms}/ps2", f"mv {self.roms}/a.iso /tmp/", f"cd {self.roms} && rm *",
                        f"find {self.roms} -name '*.iso' -delete", f"echo x > {self.roms}/gamelist.xml"):
            self.assertIn("protected", self.why(command) or "", command)
        self.assertIsNone(self.why(f"ls {self.roms}; cat {self.roms}/gamelist.xml 2>/dev/null"))

    def test_the_project_may_add_its_own(self):
        cfg = config.parse(self.fx.root, '[guards]\nprotected = ["~/Saves"]\n')
        self.assertIn(Path.home() / "Saves", guard.protected_paths(cfg))
        self.assertTrue(guard.classify(cfg, Path.home() / "Saves/slot1")["blocked"])  # Edit and Write too

    def test_a_step_of_a_run_changes_nothing_outside_its_checkouts(self):
        outside = Path.home() / "rite-guard-test-nothing-here"  # never created: only read as text
        self.assertIsNone(self.why(f"rm -rf {outside}"))  # a session of yours may
        self.assertIn("outside the checkouts", self.why(f"rm -rf {outside}", in_run=True))
        self.assertIsNone(self.why("rm -rf build && echo ok > out.txt 2>&1", in_run=True))
        self.assertIsNone(self.why("rm -rf /tmp/rite-scratch", in_run=True))
        self.assertIn("pkill", self.why("pkill gt3pc", in_run=True))
        self.assertIn("not started by this step", self.why("kill 1", in_run=True))

    def test_the_hook_reads_the_event_and_blocks_with_exit_2(self):
        event = {"tool_name": "Bash", "cwd": str(self.fx.root), "tool_input": {"command": f"rm -r {self.roms}"}}
        proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True,
                              text=True, env={**os.environ, "XDG_CONFIG_HOME": str(self.home)})
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("protected", proc.stderr)
        event["tool_input"]["command"] = "npm test"
        proc = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True,
                              text=True, env={**os.environ, "XDG_CONFIG_HOME": str(self.home)})
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
