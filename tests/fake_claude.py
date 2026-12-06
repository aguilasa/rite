#!/usr/bin/env python3
"""A stand-in for `claude -p "/rite:<command> …"`: does to the cycle what the command would, through
the real CLI, so `rite run` is tested without a model. What it does wrong on purpose is read from the
JSON file named by FAKE_CLAUDE (see `Scenario` in test_run.py)."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = Path.cwd()


def rite(*args, check=True):
    proc = subprocess.run([sys.executable, str(ROOT / "bin/rite.py"), *args, "--json"], cwd=REPO,
                          capture_output=True, text=True)
    if check and proc.returncode != 0:
        sys.exit(f"fake claude: rite {' '.join(args)}: {proc.stderr or proc.stdout}")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def git(*args):
    subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True)


def work(name, message):
    path = REPO / "src" / f"{name}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(path.read_text() + "x\n" if path.exists() else "x\n")
    git("add", "--", str(path.relative_to(REPO)))
    git("commit", "-q", "-m", message)


def state(cycle, name):
    folder = Path(rite("resolve-cycle", cycle)["path"])
    path = REPO / folder / name
    return json.loads(path.read_text()) if path.is_file() else {}


def main():
    if sys.argv[1:] == ["--version"]:
        print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.336 (Claude Code)"))
        return
    scenario_file = os.environ.get("FAKE_CLAUDE")
    sc = json.loads(Path(scenario_file).read_text()) if scenario_file else {}
    prompt = sys.argv[sys.argv.index("-p") + 1].splitlines()[0]
    command, *args = prompt.removeprefix("/rite:").split()
    if command == "Second":  # "Second review <cycle> <task>": a prompt of the driver's own, not a command
        command, args = "second-review", args[1:]
    sc.setdefault("calls", []).append(prompt)
    cycle = args[0]
    done = lambda s: s in ("done", "skipped", "stale", "deferred")  # noqa: E731

    if "stream-json" in sys.argv:  # what a real session prints while it works
        for line in sc.get("stream", []):
            print(json.dumps(line), flush=True)
    if sc.get("slow"):
        import time
        Path(scenario_file).write_text(json.dumps(sc | {"pid": os.getpid()}))
        time.sleep(float(sc["slow"]))
    if os.environ.get("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS") != "1":
        sc["background"] = True  # the driver must start every session with subagents in the foreground
    if command in sc.get("fail", []):
        Path(scenario_file).write_text(json.dumps(sc))
        print(json.dumps({"is_error": True, "result": "the model gave up", "total_cost_usd": 0.1}))
        sys.exit(1)
    if command in sc.get("denied", []):
        Path(scenario_file).write_text(json.dumps(sc))
        print(json.dumps({"is_error": False, "result": "Bash asked for approval", "total_cost_usd": 0.5,
                          "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "make all"}}]}))
        return
    if command in sc.get("generated", []):  # a build that ran the generator, its output committed
        (REPO / "src/gen").mkdir(parents=True, exist_ok=True)
        (REPO / "src/gen/out.py").write_text("x\n")
        git("add", "src/gen/out.py")
        git("commit", "-q", "-m", "feat: regenerate")
    if command in sc.get("noop", []):
        pass
    elif command in sc.get("dirty", []):
        (REPO / "left-behind.txt").write_text("x\n")
    elif command in sc.get("guarded", []):
        (REPO / "vendor").mkdir(exist_ok=True)
        (REPO / "vendor/lib.py").write_text("x\n")
        git("add", "vendor/lib.py")
        git("commit", "-q", "-m", "feat: vendor")
    elif command == "execute-phase":
        while True:
            tasks = state(cycle, "progress.json")["tasks"]
            status = {t["id"]: t["status"] for t in tasks}
            ready = [t for t in tasks if str(t["phase"]) == args[1] and t["status"] in ("pending", "in-progress")
                     and all(done(status.get(d, "")) for d in t.get("depends_on") or [])]
            if not ready:
                break
            work(ready[0]["id"], f"feat: {ready[0]['id']}")
            rite("finish", ready[0]["id"])
    elif command == "execute":
        rite("mark", args[1], "pending", "--reason", "cause gone", "--commit")
    elif command == "review-all":
        for t in state(cycle, "progress.json")["tasks"]:
            if t["status"] != "done" or t.get("reviewed_on") != "pending":
                continue
            severity = sc.get("fix_on", {}).pop(t["id"], None)
            if severity:
                made = rite("new-fix", "--cycle", cycle, "--origin", t["id"], "--title", "found", "--severity",
                            severity)
                fix = made["id"]
                if sc.get("verification"):  # what must exit 0 once the fix is in
                    path = REPO / made["path"]
                    path.write_text(path.read_text().replace(
                        "<!-- Command(s) that turn red", f"```text\n$ {sc['verification']}\n```\n\n<!-- Command(s) that turn red"))
                rite("mark-reviewed", t["id"], "--fixes", fix)
            else:
                rite("mark-reviewed", t["id"])
    elif command == "fix-all":
        for f in state(cycle, "fixes.json").get("fixes", []):
            if f["status"] not in ("pending", "in-progress"):
                continue
            if f["id"] in sc.get("queue_on", []):
                rite("decision", "new", "--cycle", cycle, "--item", f["id"], "--block", "--kind", "defer",
                     "--question", "Out of scope: defer it?", "--option", "Fix now", "--option", "Defer")
                continue
            if f["id"] in sc.get("wait_on", []):  # blocked on a decision asked with no item of its own
                asked = rite("decision", "new", "--cycle", cycle, "--kind", "scope", "--question", "Widen it?",
                             "--option", "Yes", "--option", "No")["id"]
                rite("mark", f["id"], "blocked", "--reason", "waits on the user", "--unblocked-by",
                     f'sh "$RITE_HOME/bin/rite" decision check {asked} --cycle {cycle}', "--commit")
                continue
            sc["closures"] = sc.get("closures", 0) + 1
            if sc["closures"] == sc.get("green_at"):  # the repair that really repairs
                (REPO / "held.txt").write_text("x\n")
                git("add", "held.txt")
            work(f["id"], f"fix: {f['id']}")
            rite("finish", f["id"])
            if sc.get("refix", 0) > 0:  # the repair needs a repair
                sc["refix"] -= 1
                new = rite("new-fix", "--cycle", cycle, "--origin", f["id"], "--title", "again", "--severity",
                           "low")["id"]
                rite("commit-new", new)
    elif command == "second-review":
        if args[1] in sc.get("second_finds", []):
            new = rite("new-fix", "--cycle", cycle, "--origin", args[1], "--title", "missed", "--severity", "high")["id"]
            rite("commit-new", new)
    elif command == "review-phase":
        folder = REPO / rite("resolve-cycle", cycle)["path"]
        (folder / f"phase-{args[1]}-review.md").write_text(f"# Phase {args[1]} review\n\nNothing found.\n")
        git("add", "-A", str(folder.relative_to(REPO)))
        git("commit", "-q", "-m", f"chore(rite): review phase {args[1]}")
    else:
        sys.exit(f"fake claude: no stand-in for {prompt}")
    if scenario_file:
        Path(scenario_file).write_text(json.dumps(sc))
    print(json.dumps({"is_error": False, "result": "done", "total_cost_usd": 0.5, "num_turns": 3}))


if __name__ == "__main__":
    main()
