"""Where to look first: the done tasks of a cycle, scored by what makes a review miss.

A review reruns criteria; it does not weigh how much changed, where, or how often the task came back.
These are counted here, from git and the state, with no model: the score orders the tasks a person
reads at the gate of a phase. It ranks, it does not judge — a high score is a reason to look."""

from __future__ import annotations

import fnmatch

from . import gitutil, selection
from .config import NO_COMMIT
from .model import Cycle, Project

BIG, LARGE = 150, 400  # changed lines
LOOK = 3               # the score from which a task is worth a person's look


def _numstat(root, sha: str) -> list[tuple[int, str]]:
    out = []
    for line in gitutil.run(root, "show", "--numstat", "--format=", sha, check=False).splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            added, deleted = (int(p) if p.isdigit() else 0 for p in parts[:2])
            out.append((added + deleted, parts[2]))
    return out


def _declared(path: str, patterns: list[str]) -> bool:
    return any(path == p or fnmatch.fnmatch(path, p) or path.startswith(p.rstrip("/*") + "/") for p in patterns)


def task_risk(project: Project, cycle: Cycle, task, weak: list[str] | None = None) -> dict:
    index = cycle.by_id()
    sha = str(task.fields.get("done_commit") or "")
    stat = _numstat(project.work_dir(task), sha) if sha and sha != NO_COMMIT else []
    cycle_folder = cycle.path.name
    code = [(n, p) for n, p in stat if f"/{cycle_folder}/" not in f"/{p}"]  # the item's own documents aside
    lines = sum(n for n, _ in code)
    declared = [str(f) for f in task.fields.get("files") or []]
    outside = [p for _, p in code if declared and not _declared(p, declared)]
    fixes = [f for f in cycle.fixes if (selection.root_of(f, index)[0] or f).id == task.id]
    depth = max((selection.root_of(f, index)[1] for f in fixes), default=0)
    late = [f.id for f in fixes if escaped(f, task)]
    reasons = []
    if lines >= LARGE:
        reasons.append((2, f"{lines} lines changed"))
    elif lines >= BIG:
        reasons.append((1, f"{lines} lines changed"))
    if outside:
        reasons.append((2, f"{len(outside)} file(s) outside its declared list ({outside[0]})"))
    if depth >= 2:
        reasons.append((depth - 1, f"repairs {depth} deep"))
    if late:
        reasons.append((2, f"{len(late)} fix(es) found after its review ({', '.join(late)})"))
    if weak:
        reasons.append((2, f"{len(weak)} criterion(s) that passed before the work"))
    if lines >= BIG and not fixes and task.fields.get("reviewed_on") not in (None, "pending"):
        reasons.append((1, "a large change its review found nothing in"))
    if not declared and code:
        reasons.append((1, "no declared files to compare the change with"))
    return {"id": task.id, "phase": str(task.fields.get("phase")), "score": sum(s for s, _ in reasons),
            "reasons": [r for _, r in reasons], "lines": lines, "files": len(code), "outside": outside,
            "fixes": len(fixes), "depth": depth, "commit": sha or None}


def escaped(fix, task) -> bool:
    """Opened after the review of the task it goes back to: that review let it through."""
    if str(fix.fields.get("origin")) != task.id:
        return False  # a fix on a fix came from the repair, not from what the review read
    opened, reviewed = fix.fields.get("opened_at"), task.fields.get("reviewed_at")
    return bool(opened and reviewed and str(opened) > str(reviewed))


def cycle_risk(project: Project, cycle: Cycle, weak: dict[str, list[str]] | None = None,
               phases: list[str] | None = None) -> dict:
    tasks = [t for t in cycle.tasks if t.status == "done" and (not phases or str(t.fields.get("phase")) in phases)]
    scored = sorted((task_risk(project, cycle, t, (weak or {}).get(t.id)) for t in tasks),
                    key=lambda r: (-r["score"], r["id"]))
    return {"cycle": cycle.name, "threshold": LOOK, "tasks": scored,
            "look_at": [r["id"] for r in scored if r["score"] >= LOOK]}


def render(data: dict) -> str:
    lines = [f"risk of cycle {data['cycle']} (worth a look from {data['threshold']})"]
    for r in data["tasks"]:
        lines.append(f"  {r['score']:>2}  {r['id']} — " + ("; ".join(r["reasons"]) or "nothing stands out"))
    return "\n".join(lines) if data["tasks"] else lines[0] + "\n  no task done yet"
