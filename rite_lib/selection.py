"""Deterministic selection: next task / review / fix, and the cycle status summary."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import decisions
from .config import OPEN_FIX_STATUSES, SEVERITIES
from .model import Cycle, Item

SATISFIED = {"done", "skipped", "stale", "deferred"}


@dataclass
class Pick:
    item: Item | None
    reason: str
    blocked_by: dict[str, list[str]] | None = None
    unblocked_by: dict[str, str] | None = None  # blocked fixes, each with the command that unblocks it

    def as_dict(self, root) -> dict:
        from .model import display
        return {
            "id": self.item.id if self.item else None,
            "title": self.item.title if self.item else None,
            "path": display(root, self.item.path) if self.item else None,
            "reason": self.reason,
            "blocked_by": self.blocked_by or {},
            "unblocked_by": self.unblocked_by or {},
        }


def unmet_deps(item: Item, index: dict[str, Item]) -> list[str]:
    return [d for d in item.depends_on if d not in index or index[d].status not in SATISFIED]


def next_task(cycle: Cycle) -> Pick:
    index = cycle.by_id()
    tasks = cycle.tasks
    for t in tasks:
        if t.status == "in-progress":
            return Pick(t, "in-progress task resumes first")
    blocked: dict[str, list[str]] = {}
    for t in tasks:
        if t.status != "pending":
            continue
        missing = unmet_deps(t, index)
        if not missing:
            return Pick(t, "first pending task (in execution order) whose depends_on are satisfied")
        blocked[t.id] = missing
    if blocked:
        first = next(iter(blocked))
        return Pick(None, f"all pending tasks are blocked; {first} waits for {', '.join(blocked[first])}", blocked)
    explicit = [t.id for t in tasks if t.status == "blocked"]
    if explicit:
        return Pick(None, f"no pending task; status=blocked: {', '.join(explicit)}", {i: [] for i in explicit})
    return Pick(None, "no pending task")


def review_queue(cycle: Cycle) -> list[Item]:
    return [t for t in cycle.tasks if t.status == "done" and t.fields.get("reviewed_on") == "pending"]


def next_review(cycle: Cycle) -> Pick:
    queue = review_queue(cycle)
    if queue:
        return Pick(queue[0], "lowest-ID task done and awaiting review")
    return Pick(None, "review queue is empty")


def open_fixes(cycle: Cycle) -> list[Item]:
    return [f for f in cycle.fixes if f.status in OPEN_FIX_STATUSES]


def blocked_fixes(cycle: Cycle) -> dict[str, str]:
    """{fix ID: the command that unblocks it}, in ID order."""
    return {f.id: str(f.fields.get("unblocked_by") or "") for f in sorted(cycle.fixes, key=lambda f: f.n)
            if f.status == "blocked"}


def until(waiting: dict[str, str]) -> str:
    return ", ".join(f"{fid} until `{cmd}` passes" if cmd else f"{fid} (no unblocked_by)"
                     for fid, cmd in waiting.items())


def next_fix(cycle: Cycle) -> Pick:
    index = cycle.by_id()
    fixes = sorted((f for f in open_fixes(cycle) if f.status != "blocked"),
                   key=lambda f: (f.status != "in-progress", f.severity_rank, f.n))
    waiting = blocked_fixes(cycle)
    blocked: dict[str, list[str]] = {}
    for f in fixes:
        missing = unmet_deps(f, index)
        if f.status == "in-progress":
            return Pick(f, "in-progress fix resumes first", unblocked_by=waiting)
        if not missing:
            return Pick(f, "most severe open fix (then lowest ID) whose depends_on are satisfied",
                        unblocked_by=waiting)
        blocked[f.id] = missing
    if blocked:
        first = next(iter(blocked))
        return Pick(None, f"all open fixes are blocked; {first} waits for {', '.join(blocked[first])}", blocked,
                    waiting)
    if waiting:
        return Pick(None, f"nothing to pick; status=blocked: {until(waiting)}", unblocked_by=waiting)
    return Pick(None, "no open fix")


def root_of(item: Item, index: dict[str, Item]) -> tuple[Item | None, int]:
    """(the task an item goes back to, how many fixes deep it is): a task is its own root at depth 0, a
    fix on a task is 1 deep, a fix on that fix 2. No root: an origin that is missing or loops."""
    depth, seen = 0, set()
    while item is not None and item.kind == "fix":
        if item.id in seen:
            return None, depth
        seen.add(item.id)
        depth += 1
        item = index.get(str(item.fields.get("origin")))
    return (item, depth) if item is not None and item.kind == "task" else (None, depth)


def phase_of(item: Item, index: dict[str, Item]) -> str | None:
    """The phase an item belongs to: a task's own, a fix's through its origin chain (None: no root task)."""
    root, _ = root_of(item, index)
    if root is None or root.fields.get("phase") is None:
        return None
    return str(root.fields.get("phase"))


def fix_load(cycle: Cycle) -> dict[str, dict]:
    """Per task that has fixes still open: how many fixes went back to it (`total`), how many are open,
    and how deep the chain of fixes on fixes got (`depth`). A task whose repairs keep needing repair
    shows here before anyone counts by hand."""
    index = cycle.by_id()
    load: dict[str, dict] = {}
    for f in cycle.fixes:
        root, depth = root_of(f, index)
        if root is None:
            continue
        entry = load.setdefault(root.id, {"total": 0, "open": 0, "depth": 0})
        entry["total"] += 1
        entry["open"] += f.status in OPEN_FIX_STATUSES
        entry["depth"] = max(entry["depth"], depth)
    return {task: entry for task, entry in load.items() if entry["open"]}


def _age(date_value, today: dt.date) -> int | None:
    try:
        return (today - dt.date.fromisoformat(str(date_value))).days
    except ValueError:
        return None


def summary(cycle: Cycle, *, review_age_days: int, today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    counts = {s: 0 for s in ("pending", "in-progress", "done", "blocked", "skipped")}
    for t in cycle.tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    queue = review_queue(cycle)
    aged = [t for t in queue if (_age(t.fields.get("done_on"), today) or 0) > review_age_days]
    fixes = open_fixes(cycle)
    waiting = blocked_fixes(cycle)
    by_sev = {s: sum(1 for f in fixes if f.fields.get("severity") == s) for s in SEVERITIES}
    urgent = any(f.status != "blocked" and f.fields.get("severity") in ("critical", "high") for f in fixes)
    task_pick, fix_pick, review_pick = next_task(cycle), next_fix(cycle), next_review(cycle)
    asked = [d["id"] for d in decisions.open_of(cycle)]

    # (command, reason, the item the command acts on — None when it works a queue or the cycle)
    if urgent:
        suggestion = ("fix", "critical/high fixes are open — fix before building on top of them", fix_pick.item)
    elif aged or len(queue) >= 3:
        suggestion = ("review", f"review queue has {len(queue)} item(s)"
                      + (f", {len(aged)} older than {review_age_days} days" if aged else ""), review_pick.item)
    elif task_pick.item:
        suggestion = ("execute", f"next task {task_pick.item.id} is ready", task_pick.item)
    elif queue:
        suggestion = ("review", "no task ready; review queue not empty", review_pick.item)
    elif fix_pick.item:
        suggestion = ("fix", "no task ready; open fixes remain", fix_pick.item)
    elif asked:
        # nothing left that a command can pick: what remains waits on the user
        suggestion = ("decide", f"{len(asked)} decision(s) wait for the user ({', '.join(asked)})", None)
    elif not cycle.tasks:
        suggestion = ("plan-to-tasks", "cycle has no tasks", None)
    elif all(t.status in ("done", "skipped") for t in cycle.tasks) and not fixes and not waiting:
        suggestion = ("close-cycle", "every task done/skipped and reviewed, no open fix", None)
    elif (blocked := [t for t in cycle.tasks if t.status == "blocked"]):
        ids = [t.id for t in blocked]
        suggestion = ("execute", f"only blocked tasks remain ({', '.join(ids)}); /rite:execute {ids[0]} "
                                 "re-checks the recorded cause and unblocks it if the cause is gone", blocked[0])
    elif waiting and all(t.status in ("done", "skipped") for t in cycle.tasks):
        suggestion = ("fix-all", f"only blocked fixes remain ({', '.join(waiting)}); /rite:fix-all re-runs "
                                 "their unblocked_by and returns the ones that pass to the queue", None)
    else:
        suggestion = ("unblock", task_pick.reason, None)
    command, reason, target = suggestion
    # a blocked task is re-checked by naming it; every other command selects its own item in the cycle
    named = command == "execute" and target is not None and target.status == "blocked"

    return {
        "cycle": cycle.name,
        "prefix": cycle.prefix,
        "archived": cycle.archived,
        "tasks": {**counts, "total": len(cycle.tasks)},
        "review_queue": [t.id for t in queue],
        "review_aged": [t.id for t in aged],
        "open_fixes": by_sev,  # blocked included: waiting is still debt
        "open_fixes_blocked": len(waiting),
        "blocked_fixes": waiting,
        # closed, but a problem still there: where each one is tracked
        "deferred_fixes": {f.id: f.fields.get("tracked_in") for f in cycle.fixes if f.status == "deferred"},
        "fix_load": fix_load(cycle),  # tasks with open fixes: total, open, depth of fixes on fixes
        "open_decisions": asked,  # questions queued for the user (`rite decision list`)
        "next_task": task_pick,
        "next_review": review_pick,
        "next_fix": fix_pick,
        # `id`, `phase` and `args` say the same as `reason` without prose: what a driver reads
        "suggestion": {"command": command, "reason": reason,
                       "id": target.id if target else None,
                       "phase": phase_of(target, cycle.by_id()) if target else None,
                       "args": [target.id] if named else [cycle.name]},
    }
