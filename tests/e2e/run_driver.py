"""`rite run` end to end with a real headless Claude Code (costs tokens; not in unittest).

    python tests/e2e/run_driver.py [--example python-minimal] [--model sonnet] [--keep] [--budget 3] [--bash sandbox|open|off]

The example ships a planned cycle. The driver runs it in a worktree, on its own branch:
  1. `rite run --max-steps 1`     -> the first phase's tasks done, on the run's branch only
  2. `rite run --land`            -> those commits here, by fast-forward
  3. the manifest's defect is planted here, as a commit of the user's
  4. `rite run`                   -> the run's branch catches up, the reviews find the defect, a fix
                                     is opened and repaired, its Verification is run again, the phase
                                     is reviewed, the run stops at `done`
  5. `rite run --land`            -> everything here; the cycle can close
and asserts on the stops, the journal, the state and the symptom after each.

Everything specific to the example comes from its e2e.json; this file names no project, path or tool.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _example import ROOT, Expect, finish, make_repo, plant_defect, rite, rite_json, sh, symptom  # noqa: E402


def run(repo: Path, cycle: str, *args: str) -> dict:
    code, out = rite(repo, "run", cycle, *args, "--json")
    print(f"$ rite run {cycle} {' '.join(args)} -> exit {code}", flush=True)
    try:  # stdout first (the JSON), then the progress lines of stderr
        return json.JSONDecoder().raw_decode(out[out.index("{"):])[0]
    except (ValueError, json.JSONDecodeError):
        return {"stop": {"reason": "no-json", "detail": out[-400:]}, "steps": [], "cost_usd": 0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--example", default="python-minimal")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--bash", choices=("sandbox", "open", "off"), default="open",
                    help="[run].bash of the run: off gives steps only the rules generated from the repository")
    ap.add_argument("--no-bash", dest="bash", action="store_const", const="off", help="same as --bash off")
    ap.add_argument("--budget", type=float, default=3.0, help="what the whole test may spend, in USD")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    tmp, repo, manifest = make_repo(args.example)
    cycle = manifest["cycle"]
    os.environ["XDG_CACHE_HOME"] = str(tmp / "cache")  # the run's worktrees die with the test
    with (repo / "rite.toml").open("a", encoding="utf-8") as fh:
        fh.write(f'\n[run]\nmodel = "{args.model}"\nworktree = true\n'
                 + f'bash = "{args.bash}"\n' +
                 f'claude_args = ["--strict-mcp-config", "--plugin-dir", {json.dumps(str(ROOT))}]\n')
    sh(repo, "git", "commit", "-q", "-am", "chore: run config")
    print(f"example: {args.example}\nrepo: {repo}")
    expect, spent = Expect(), 0.0
    head = sh(repo, "git", "rev-parse", "HEAD").strip()

    # 1. the first step, on the run's branch
    first = run(repo, cycle, "--max-steps", "1", "--budget", str(args.budget))
    spent += first.get("cost_usd") or 0
    expect(first["stop"]["reason"] == "max-steps", f"step 1: stopped at max-steps ({first['stop']})")
    expect(len(first["steps"]) == 1 and first["steps"][0]["command"] == "execute-phase", "step 1: execute-phase ran")
    expect(not first["steps"] or not first["steps"][0]["denied"], "step 1: no call was denied")
    expect(sh(repo, "git", "rev-parse", "HEAD").strip() == head, "step 1: this branch did not move")
    expect((first.get("worktree") or {}).get("ahead", 0) > 0, "step 1: the run's branch is ahead")

    # 2. land
    code, _ = rite(repo, "run", cycle, "--land")
    expect(code == 0, "land: fast-forwarded")
    done = rite_json(repo, "status", "--cycle", cycle)["cycles"][0]["tasks"]["done"]
    expect(done >= 1, f"land: {done} task(s) done here")
    expect.check_green(repo, "land")

    # 3. the defect, as a commit of the user's
    expect(plant_defect(repo, manifest) is not None, "defect planted from the manifest")
    expect(symptom(repo, manifest) == manifest["defect"]["bad_output"], "defect: the symptom shows")

    # 4. the run finds it, repairs it and verifies the repair
    rest = run(repo, cycle, "--max-steps", "8", "--budget", str(max(args.budget - spent, 0.5)))
    spent += rest.get("cost_usd") or 0
    commands = [s["command"] for s in rest["steps"]]
    expect(rest["stop"]["reason"] in ("done", "gate"), f"run: stopped clean ({rest['stop']})")
    expect("review-all" in commands and "fix-all" in commands and "review-phase" in commands,
           f"run: review, fix and phase review ran ({' -> '.join(commands)})")
    expect(not any(s["denied"] for s in rest["steps"]), "run: no call was denied")
    expect(not any(s["audit"] or s["check_errors"] for s in rest["steps"]), "run: every step left a clean state")
    verified = [r for s in rest["steps"] for r in (s.get("verify") or {}).get("ran", [])]
    expect(verified and all(r["verdict"] == "green" for r in verified),
           f"run: the closed fix's verification ran green ({verified})")

    # 5. land, and the cycle can close
    code, _ = rite(repo, "run", cycle, "--land")
    expect(code == 0, "land: fast-forwarded again")
    expect(symptom(repo, manifest) == manifest["defect"]["good_output"],
           f"planted defect repaired ({symptom(repo, manifest)!r})")
    summary = rite_json(repo, "status", "--cycle", cycle)["cycles"][0]
    expect(summary.get("suggestion", {}).get("command") == "close-cycle",
           f"the cycle is ready to close ({summary.get('suggestion')})")
    expect.check_green(repo, "end")
    expect.clean_tree(repo, "end")
    stats = rite_json(repo, "stats", cycle).get("runs") or {}
    print(f"spent: ${spent:.2f} in {stats.get('steps')} step(s); bought nothing: ${stats.get('wasted_usd')}")
    return finish(expect, tmp, repo, [json.dumps(first, indent=1), json.dumps(rest, indent=1)], args.keep)


if __name__ == "__main__":
    raise SystemExit(main())
