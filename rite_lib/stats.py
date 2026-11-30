"""`rite.py stats` — the numbers a retro starts from. Counted, never estimated."""

from __future__ import annotations

import datetime as dt
import statistics

from . import markdown
from .config import CLOSED_FIX_STATUSES, FIX_STATUSES, SEVERITIES, TASK_STATUSES
from .model import Cycle, Item, Project, display


def _days(a, b) -> int | None:
    try:
        return (dt.date.fromisoformat(str(b)) - dt.date.fromisoformat(str(a))).days
    except ValueError:
        return None


def _spread(values: list[int]) -> dict:
    return {"measured": len(values), "median": statistics.median(values) if values else None,
            "max": max(values) if values else None, "total": sum(values)}


def _active(items: list[Item]) -> list[int]:
    """Active seconds of the closed items that measured them: one closed with a period still open, or
    older than the time fields, is left out rather than guessed."""
    return [int(i.fields["active_s"]) for i in items
            if i.status in CLOSED_FIX_STATUSES and i.fields.get("finished_at")
            and not i.fields.get("active_since") and isinstance(i.fields.get("active_s"), int)]


def _clock(seconds) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02}m" if h else (f"{m}m {s:02}s" if m else f"{s}s")


def root_task(fix: Item, index: dict[str, Item]) -> Item | None:
    """The task a fix goes back to: fixes of fixes count against the root task."""
    origin = index.get(str(fix.fields.get("origin")))
    while origin is not None and origin.kind == "fix":
        origin = index.get(str(origin.fields.get("origin")))
    return origin


def items_in(cycle: Cycle, phases) -> tuple[list[Item], list[Item]]:
    """The tasks of these phases and the fixes whose root task is one of them. A fix with no root task
    belongs to no phase."""
    wanted = {str(p) for p in phases}
    index = cycle.by_id()
    tasks = [t for t in cycle.tasks if str(t.fields.get("phase")) in wanted]
    ids = {t.id for t in tasks}
    fixes = [f for f in cycle.fixes if (root := root_task(f, index)) is not None and root.id in ids]
    return tasks, fixes


def cycle_stats(project: Project, cycle: Cycle, phases: list[str] | None = None) -> dict:
    """The cycle's numbers — or, with ``phases``, those of these phases only (`items_in`)."""
    tasks, fixes = items_in(cycle, phases) if phases else (cycle.tasks, cycle.fixes)
    scoped = {i.id for i in (*tasks, *fixes)}
    by_status = dict.fromkeys(TASK_STATUSES, 0)  # every status, zero included: a retro reads "stale 0"
    for t in tasks:
        by_status[t.status] = by_status.get(t.status, 0) + 1
    fix_status = dict.fromkeys(FIX_STATUSES, 0)
    for f in fixes:
        fix_status[f.status] = fix_status.get(f.status, 0) + 1
    sev = {s: sum(1 for f in fixes if f.fields.get("severity") == s) for s in SEVERITIES}
    per_origin: dict[str, int] = {}
    for f in fixes:
        origin = str(f.fields.get("origin") or "?")
        per_origin[origin] = per_origin.get(origin, 0) + 1
    latency = [d for t in tasks if (d := _days(t.fields.get("done_on"), t.fields.get("reviewed_on"))) is not None]
    by_phase: dict[str, dict] = {}
    index = cycle.by_id()
    for t in tasks:
        ph = str(t.fields.get("phase"))
        by_phase.setdefault(ph, {"tasks": 0, "fixes": 0})["tasks"] += 1
    for f in fixes:
        origin = root_task(f, index)
        if origin is not None:
            by_phase.setdefault(str(origin.fields.get("phase")), {"tasks": 0, "fixes": 0})["fixes"] += 1
    log_titles = project.section_titles("execution_log")
    return {
        "cycle": cycle.name,
        "path": display(project.root, cycle.path),
        "archived": cycle.archived,
        "scope": {"phases": list(phases)} if phases else None,
        "tasks":{"total": len(tasks), **by_status},
        "fixes": {"total": len(fixes), **fix_status, "by_severity": sev},
        "fixes_per_task": round(len(fixes) / len(tasks), 2) if tasks else None,
        "fixes_by_origin": dict(sorted(per_origin.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_phase": by_phase,
        "review_latency_days": {
            "median": statistics.median(latency) if latency else None,
            "max": max(latency) if latency else None,
            "reviewed": len(latency),
        },
        "durations": {
            "task_active_s": _spread(_active(tasks)),
            "fix_active_s": _spread(_active(fixes)),
            "task_review_s": _spread([int(t.fields["review_s"]) for t in tasks
                                      if isinstance(t.fields.get("review_s"), int)]),
        },
        "fix_files": [display(project.root, f.path) for f in fixes],
        "items_without_log": [i.id for i in cycle.items
                              if i.id in scoped and i.status in CLOSED_FIX_STATUSES
                              and not (markdown.first_section(i.body, log_titles) or ("", ""))[1].strip()],
    }


def render_text(s: dict) -> str:
    t, f = s["tasks"], s["fixes"]
    lines = [
        f"cycle {s['cycle']} ({s['path']}){' [archived]' if s['archived'] else ''}"
        + (f", phases {', '.join(s['scope']['phases'])}" if s.get("scope") else ""),
        "  tasks: " + ", ".join(f"{k} {v}" for k, v in t.items()),
        "  fixes: " + ", ".join(f"{k} {v}" for k, v in f.items() if k != "by_severity"),
        "  by severity: " + ", ".join(f"{k} {v}" for k, v in f["by_severity"].items()),
        f"  fixes per task: {s['fixes_per_task']}",
        "  most fixes from: " + (", ".join(f"{k} ({v})" for k, v in list(s["fixes_by_origin"].items())[:5]) or "—"),
        "  by phase: " + ", ".join(f"{p}: {v['tasks']}t/{v['fixes']}f" for p, v in s["by_phase"].items()),
        f"  review latency (days): median {s['review_latency_days']['median']}, "
        f"max {s['review_latency_days']['max']} over {s['review_latency_days']['reviewed']} reviews",
    ]
    for key, label in (("task_active_s", "task execution"), ("fix_active_s", "fix execution"),
                       ("task_review_s", "task review")):
        d = s["durations"][key]
        lines.append(f"  {label} time: median {_clock(d['median'])}, max {_clock(d['max'])}, "
                     f"total {_clock(d['total'])} over {d['measured']} measured")
    if s["items_without_log"]:
        lines.append("  closed without execution log: " + ", ".join(s["items_without_log"]))
    return "\n".join(lines)
