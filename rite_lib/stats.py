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
    from . import risk  # risk reads selection, which reads this module's callers
    measured = [t for t in tasks if t.fields.get("reviewed_at")]
    escapes = [f.id for f in fixes if (root := root_task(f, index)) is not None and risk.escaped(f, root)]
    return {
        # fixes opened after the review of the task they go back to: what reviews let through
        "escapes": {"fixes": escapes, "reviews_measured": len(measured),
                    "rate": round(len(escapes) / len(measured), 2) if measured else None},
        "runs": _runs(project, cycle),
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


def _runs(project: Project, cycle: Cycle) -> dict | None:
    """What `rite run` spent on the cycle, and what of it bought nothing: steps that changed nothing,
    rounds of fixes past a phase's first, steps that ended in a failure."""
    from . import run as runmod  # run reads this module
    try:
        entries = runmod.read_journal(project, cycle)
    except Exception:  # noqa: BLE001 — a journal that cannot be read is no reason to refuse the numbers
        return None
    steps = [e for e in entries if e.get("event") == "step"]
    if not steps:
        return None
    cost = lambda es: round(sum(float(e.get("cost_usd") or 0) for e in es), 2)  # noqa: E731
    unchanged = [e for e in steps if not e.get("changed")]
    failed = [e for e in steps if e.get("is_error") or e.get("timed_out")]
    seen, extra = set(), []
    for e in steps:
        if e.get("command") != "fix-all":
            continue
        (extra.append(e) if e.get("phase") in seen else seen.add(e.get("phase")))
    closed = sum(i.status in CLOSED_FIX_STATUSES for i in cycle.items)
    wasted = {id(e): e for e in (*unchanged, *failed, *extra)}.values()
    return {"runs": len({e.get("run") for e in entries}), "steps": len(steps), "cost_usd": cost(steps),
            "seconds": round(sum(float(e.get("seconds") or 0) for e in steps)),
            "unchanged_steps": len(unchanged), "failed_steps": len(failed), "extra_fix_rounds": len(extra),
            "wasted_usd": cost(list(wasted)),
            "usd_per_closed_item": round(cost(steps) / closed, 2) if closed else None,
            "decisions_asked": sum(e.get("event") == "decision" for e in entries)}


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
    e = s["escapes"]
    if e["reviews_measured"]:
        lines.append(f"  escapes: {len(e['fixes'])} fix(es) found after the review of their task, over "
                     f"{e['reviews_measured']} reviews (rate {e['rate']})"
                     + (f": {', '.join(e['fixes'])}" if e["fixes"] else ""))
    r = s["runs"]
    if r:
        lines.append(f"  rite run: {r['steps']} step(s) in {r['runs']} run(s), ${r['cost_usd']:.2f}, "
                     f"${r['usd_per_closed_item']} per closed item; bought nothing: ${r['wasted_usd']:.2f} "
                     f"({r['unchanged_steps']} unchanged, {r['failed_steps']} failed, "
                     f"{r['extra_fix_rounds']} extra round(s) of fixes)")
    if s["items_without_log"]:
        lines.append("  closed without execution log: " + ", ".join(s["items_without_log"]))
    return "\n".join(lines)
