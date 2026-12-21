"""Command-line interface. Every subcommand prints text, or JSON with --json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, check as checkmod, compose, config, decisions, ops, selection, views
from .gitutil import GitError
from .model import Project, RiteError, display, make_link

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_NO_CONFIG = 0, 1, 2, 3


def _ids(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        out += [x.strip() for x in v.split(",") if x.strip()]
    return out


def _emit(args, data, text: str) -> None:
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    else:
        print(text)


def _pick_text(root: Path, label: str, pick: selection.Pick) -> str:
    if not pick.item:
        return f"{label}: none — {pick.reason}"
    text = (f"{label}: {pick.item.id} — {pick.item.title}\n"
            f"  file: {display(root, pick.item.path)}\n  why: {pick.reason}")
    return text + (f"\n  blocked: {selection.until(pick.unblocked_by)}" if pick.unblocked_by else "")


def _project(args) -> Project:
    root = Path(args.root).resolve() if args.root else None
    return Project(config.load(root) if root else config.load(start=Path.cwd()))


def _item(project: Project, args, item_id: str):
    cycle = project.resolve_cycle(args.cycle) if args.cycle else None
    return project.find_item(item_id, cycle)


# --- subcommands ---------------------------------------------------------------
def cmd_resolve_cycle(project: Project, args) -> int:
    c = project.resolve_cycle(args.name)
    data = {
        "cycle": c.name, "path": display(project.root, c.path), "prefix": c.prefix,
        "progress": display(project.root, c.progress_path), "fixes": display(project.root, c.fixes_path),
        "progress_state": display(project.root, c.progress_state_path),
        "fixes_state": display(project.root, c.fixes_state_path),
        "profile": display(project.root, c.profile_path), "profile_exists": c.profile_path.is_file(),
        "pitfalls": display(project.root, c.pitfalls_path), "pitfalls_exists": c.pitfalls_path.is_file(),
        "plan": c.meta.get("plan"), "archived": c.archived, "ticket": c.ticket, "local": c.local, "seq": c.seq,
        "commit": ops.commit_refs(project, c), **project.layout(),
        "session_language": project.cfg["project"]["session_language"],
        "decisions": compose.decisions(project),
    }
    _emit(args, data, "\n".join(f"{k}: {v}" for k, v in data.items()))
    return EXIT_OK


def cmd_commit_refs(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    data = {"id": item.id, "cycle": cycle.name, **ops.commit_refs(project, cycle, item)}
    lines = [f"repo: {data['repo']}"] if data["repo"] else []
    lines += [f"subject: {data['subject_template']}"] + [f"trailer: {t}" for t in data["trailers"]]
    if data["local"]:
        lines.append(f"local cycle {cycle.name}: no Refs to the item; never stage its documents")
    elif data.get("external"):
        lines.append(f"{data['repo']} is outside rite.toml's repository: no Refs to the item; "
                     "never stage Rite's documents there")
    if data.get("repo_dir"):
        lines.append(f"git -C {data['repo_dir']}")
    _emit(args, data, "\n".join(lines))
    return EXIT_OK


def cmd_begin(project: Project, args) -> int:
    data = compose.begin(project, kind=args.kind, cycle_name=args.cycle, item_id=args.id,
                         claim=not args.no_claim)
    item = data.get("item")
    if not item:
        _emit(args, data, f"no {args.kind} selectable in {data['cycle']}: {data['reason']}")
        return EXIT_FAIL
    lines = [f"{item['id']} — {item['title']} ({data['cycle']}; {data['reason']})",
             f"  file: {item['path']}" + (f"  repo: {item['repo']}" if item["repo"] else ""),
             f"  source_of_truth: {item['source_of_truth']}",
             f"  profile: {data['paths']['profile']}   pitfalls: {data['paths']['pitfalls']}",
             f"  commit: {data['commit']['subject_template']}"
             + ("".join(f" | {x}" for x in data["commit"]["trailers"])),
             f"  next: {data['next_step']}"]
    _emit(args, data, "\n".join(lines))
    return EXIT_OK


def cmd_context(project: Project, args) -> int:
    data = compose.context(project, item_id=args.id, cycle_name=args.cycle)
    _emit(args, data, compose.render_context(data))
    return EXIT_OK


def cmd_gates(project: Project, args) -> int:
    data = compose.gates(project, cycle_name=args.cycle, item_id=args.id, tail=args.tail)
    lines = [f"gates in {data['where']} ({data['count']}):"]
    for g in data["gates"]:
        lines.append(f"  {'pass' if g['passed'] else 'FAIL'}  {g['command']}")
        if g["output"].strip():
            lines += [f"    {line}" for line in g["output"].splitlines()[-args.tail:]]
    _emit(args, data, "\n".join(lines) if data["count"] else "no gate declared")
    return EXIT_OK if data["passed"] else EXIT_FAIL


def _reproduce_progress(done: int, total: int, fix: dict) -> None:
    """One line per fix on stderr as soon as it is measured: stdout stays the JSON a caller parses."""
    runs = [*fix["commands"], *([fix["unblock"]] if fix.get("unblock") else [])]
    late = next((r for r in runs if r["timed_out"]), None)
    if late:
        status = f"TIMEOUT after {late['seconds']:g}s: {late['command'].splitlines()[0]}"
    else:
        status = ("exit " + ",".join(str(r["exit_code"]) for r in runs)) if runs else "nothing to run"
    seconds = sum(r["seconds"] for r in runs)
    print(f"[{done}/{total}] {fix['id']}  {len(runs)} cmd  {status}  {seconds:.1f}s", file=sys.stderr, flush=True)


def cmd_reproduce(project: Project, args) -> int:
    data = compose.reproduce(project, fix_id=args.id, cycle_name=args.cycle, all_open=args.all,
                             tail=args.tail, scratch=args.scratch, timeout=args.timeout,
                             progress=_reproduce_progress)
    lines = []
    for fix in data["fixes"]:
        if fix["runnable"]:
            flag = ""
        elif fix["why"] == "no_section":
            near = "".join(f'; near: "{h}"' for h in fix.get("near", []))
            flag = (" (no section: looked for " + ", ".join(f'"{t}"' for t in fix["looked_for"])
                    + f" in {fix['path']}{near}; runnable false)")
        elif fix["blocked"]:
            unblock = fix["unblock"]
            flag = (f" (blocked; unblocked by `{fix['unblocked_by']}` -> exit {unblock['exit_code']})"
                    if unblock else " (blocked, with no unblocked_by: nothing re-checks it)")
        elif fix["why"] == "unterminated":
            flag = " (a heredoc is never closed, so nothing ran: runnable false)"
        elif fix["why"] == "unprompted":
            flag = (" (a command goes on over lines without `$ `, so nothing ran: runnable false; "
                    "start it with `$ `)")
        else:
            flag = " (its section has no command: runnable false)"
        flag += f" (over {data['limit_kb']} KB: hand it to an agent)" if fix["over_limit"] else ""
        lines.append(f"{fix['id']}{flag}")
        if fix["blocked"] and fix["unblock"]:
            lines += [f"    {line}" for line in fix["unblock"]["output"].splitlines()]
        for run in fix["commands"]:
            gone = (f" (missing path: {', '.join(run['missing_path'])}; cannot decide)"
                    if run["missing_path"] else "")
            ended = (f"TIMEOUT after {run['seconds']:g}s (killed; cannot decide)" if run["timed_out"]
                     else f"exit {run['exit_code']}")
            lines += [f"  (rewritten: {r})" for r in run.get("rewritten", [])]
            lines.append(f"  $ {run['command']}  -> {ended}{gone}")
            lines += [f"    {line}" for line in run["output"].splitlines()]
        if fix["recorded"]:
            lines.append("  recorded:")
            lines += [f"    {line}" for line in fix["recorded"]]
    _emit(args, data, "\n".join(lines) or "no open fix")
    return EXIT_OK if data["count"] else EXIT_FAIL


def cmd_verify(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    index = cycle.by_id()
    fixes = [f for f in cycle.fixes if f.status == "done"]
    if args.ids:
        wanted = _ids(args.ids)
        for item_id in wanted:
            item = index.get(item_id)
            if item is None or item.kind != "fix":
                raise RiteError(f"{item_id} is not a fix of cycle {cycle.name}")
            if item.status != "done":
                raise RiteError(f"{item_id} has status {item.status!r}: verify is for fixes closed as done "
                                "(an open one is measured by `rite reproduce`)")
        fixes = [index[i] for i in wanted]
    if args.task:
        if args.task not in index:
            raise RiteError(f"{args.task} is not an item of cycle {cycle.name}")
        fixes = [f for f in fixes if (selection.root_of(f, index)[0] or f).id == args.task]
    results = compose.verify(project, fixes, tail=args.tail, timeout=args.timeout)
    red = [r["id"] for r in results if r["verdict"] == "red"]
    lines = []
    for r in results:
        lines.append(f"{r['id']}: {r['verdict']}" + ("" if r["why"] == "ok" else f" ({r['why']})"))
        for run in r["commands"]:
            lines.append(f"  $ {run['command']}  -> " + ("TIMEOUT" if run["timed_out"] else f"exit {run['exit_code']}"))
            if run["exit_code"] != 0:
                lines += [f"    {line}" for line in run["output"].splitlines()]
    _emit(args, {"cycle": cycle.name, "count": len(results), "red": red, "fixes": results},
          "\n".join(lines) or "no fix closed as done")
    return EXIT_FAIL if red else EXIT_OK


def cmd_control(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    data = compose.control(project, item, tail=args.tail, timeout=args.timeout)
    lines = [f"{data['id']}: criteria at {data['base'][:7]} (before the work) and at {data['commit'][:7]}"]
    for c in data["criteria"]:
        lines.append(f"  {c['verdict']}: {c['text']} — {c['why']}")
    if not data["has_section"]:
        lines.append("  no done criteria section")
    _emit(args, {"cycle": cycle.name, **data}, "\n".join(lines))
    return EXIT_FAIL if data["weak"] else EXIT_OK


def cmd_sweep(project: Project, args) -> int:
    data = compose.sweep(project, terms=_ids(args.terms), cycle_name=args.cycle, item_id=args.id)
    lines = []
    for term, found in data["results"].items():
        lines.append(f"{term}: {len(found['hits'])} hit(s)" + (" (capped)" if found["capped"] else ""))
        lines += [f"  {h['file']}:{h['line']}: {h['text']}" for h in found["hits"]]
    _emit(args, data, "\n".join(lines) or "no mention found")
    return EXIT_OK


def cmd_finish(project: Project, args) -> int:
    data = compose.finish(project, item_id=args.id, cycle_name=args.cycle, sha=args.sha,
                          commit=not args.no_commit, no_repo=args.no_repo, reason=args.reason,
                          amend_files=args.amend_files)
    closed = data["closed"]
    lines = [_result_text("closed", closed)]
    lines.append("  check: " + ("clean" if not data["check"]["errors"]
                                else f"{len(data['check']['errors'])} error(s)"))
    lines += [f"    {e}" for e in data["check"]["errors"]]
    nxt = data["next"]
    lines.append(f"  next {nxt['kind']}: {nxt['id'] or '— ' + nxt['reason']}")
    lines += _pushed_lines(data["pushed"])
    _emit(args, data, "\n".join(lines))
    return EXIT_FAIL if data["check"]["errors"] else EXIT_OK


def _pushed_lines(pushed: list[dict]) -> list[str]:
    return [f"  push skipped: {p['repo']}: {p['skipped']}" if p.get("skipped")
            else f"  pushed: {p['repo']}" if p["ok"] else f"  push failed: {p['repo']}: {p['error']}" for p in pushed]


def cmd_next(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    fn = {"task": selection.next_task, "review": selection.next_review, "fix": selection.next_fix}[args.what]
    pick = fn(cycle)
    data = {"cycle": cycle.name, "kind": args.what, **pick.as_dict(project.root)}
    _emit(args, data, _pick_text(project.root, f"next {args.what} ({cycle.name})", pick))
    return EXIT_OK if pick.item else EXIT_FAIL


def cmd_new_task(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    phase = int(args.phase) if str(args.phase).isdigit() else args.phase
    item = ops.new_task(project, cycle, title=args.title, type_=args.type, phase=phase,
                        depends_on=_ids(args.depends_on), source_of_truth=args.source_of_truth, slug=args.slug,
                        repo=args.repo)
    data = {"id": item.id, "path": display(project.root, item.path)}
    _emit(args, data, f"created {item.id}: {data['path']}")
    return EXIT_OK


def cmd_new_fix(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    item = ops.new_fix(project, cycle, origin=args.origin, title=args.title, severity=args.severity,
                       depends_on=_ids(args.depends_on), slug=args.slug, repo=args.repo)
    data = {"id": item.id, "path": display(project.root, item.path)}
    _emit(args, data, f"created {item.id}: {data['path']}")
    return EXIT_OK


def cmd_set(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    updates = {}
    if args.files is not None:
        updates["files"] = _paths(args.files)
    if args.resources is not None:
        updates["resources"] = _paths(args.resources)
    if args.depends_on is not None:
        updates["depends_on"] = _ids(args.depends_on)
    if not updates:
        raise RiteError("rite set needs --files, --resources and/or --depends-on")
    res = ops.set_fields(project, cycle, item, updates)
    _emit(args, res, f"set {', '.join(updates)} of {item.id} in {res['file']}")
    return EXIT_OK


def cmd_retitle(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.retitle(project, cycle, item, title=args.title, reason=args.reason or "", commit=not args.no_commit)
    text = _result_text("retitled", res) + '\n  title: "%s" -> "%s"' % (res["old_title"], res["title"])
    if not res["heading"]:
        text += f"\n  no '# {item.id} — …' heading in {res['file']}: its body was left as it is"
    _emit(args, res, text)
    return EXIT_OK


def cmd_set_cycle(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    updates: dict = {}
    if args.order is not None:
        updates["order"] = _ids(args.order)
    if args.ticket is not None:
        updates["ticket"] = args.ticket.strip() or None
    if args.plan is not None:
        updates["plan"] = args.plan.strip() or None
    if args.pitfalls is not None:
        updates["pitfalls"] = args.pitfalls.strip() or None
    if args.seq is not None:
        updates["seq"] = int(args.seq) if args.seq.strip().isdigit() else args.seq
    if not updates:
        raise RiteError("rite set-cycle needs --order, --ticket, --plan, --pitfalls and/or --seq")
    res = ops.set_cycle(project, cycle, updates)
    _emit(args, res, f"set {', '.join(updates)} of cycle {cycle.name} in {res['file']}")
    return EXIT_OK


def _paths(values: list[str]) -> list[str]:
    """`--files a b --files c,d` and `--files ""` (an empty list)."""
    out: list[str] = []
    for v in values:
        out += [x.strip() for x in v.split(",") if x.strip()]
    return out


def cmd_commit_new(project: Project, args) -> int:
    res = compose.commit_new(project, item_id=args.id, cycle_name=args.cycle)
    _emit(args, res, "\n".join([_result_text("opened", res), *_pushed_lines(res["pushed"])]))
    return EXIT_OK


def _result_text(verb: str, res: dict) -> str:
    lines = [f"{verb} {res['id']}"]
    for key in ("done_on", "done_commit", "reviewed_on", "status", "tracked_in"):
        if res.get(key):
            lines.append(f"  {key}: {res[key]}")
    if res.get("commit"):
        lines.append(f"  committed {res['commit']}: {res['message']}")
    elif res.get("local"):
        lines.append("  local cycle, files written (no bookkeeping commit): " + ", ".join(res["files"]))
    else:
        lines.append("  files written, not committed: " + ", ".join(res["files"]))
    if res.get("outside_files"):
        lines.append("  warning: the work commit touched files outside the declared `files`: "
                     + ", ".join(res["outside_files"]))
    if res.get("amended_files"):
        lines.append("  amended `files` with: " + ", ".join(res["amended_files"]))
    if res.get("old_repo") and res.get("repo") != res.get("old_repo"):
        lines.append(f"  repository: {res['old_repo']} -> {res['repo']}")
    lines += [f"  warning: {w}" for w in res.get("warnings") or [] if isinstance(w, str)]
    if res.get("unpinned"):
        lines.append('  CLI path of an installed version rewritten to "$RITE_HOME/bin/rite" in: '
                     + ", ".join(res["unpinned"]))
    return "\n".join(lines)


def cmd_close(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.close(project, cycle, item, sha=args.sha, commit=not args.no_commit, force=args.force,
                    no_repo=args.no_repo, reason=args.reason, amend_files=args.amend_files)
    _emit(args, res, _result_text("closed", res))
    return EXIT_OK


def cmd_rebind(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.rebind(project, cycle, item, sha=args.sha, commit=not args.no_commit, repo=args.repo,
                     relog=args.relog)
    text = _result_text(f"rebound {res['old_commit']} ->" if res["old_commit"] != res["done_commit"]
                        or res["old_repo"] != res["repo"] else "relogged", res)
    if res["relogged"] is not None:
        r = res["relogged"]
        text += (f"\n  earlier commits: {len(r['earlier_commits'])}, shared: {len(r['shared_commits'])}"
                 + ("" if r["changed"] else " (the log already said so: nothing written)"))
    _emit(args, res, text)
    return EXIT_OK


def cmd_mark(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.mark(project, cycle, item, args.status, reason=args.reason or "",
                   unblocked_by=args.unblocked_by or "", commit=args.commit)
    _emit(args, res, _result_text(f"marked {args.status}", res))
    return EXIT_OK


def cmd_mark_reviewed(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.mark_reviewed(project, cycle, item, fixes=_ids(args.fixes), commit=not args.no_commit,
                            force=args.force)
    _emit(args, res, _result_text("reviewed", res))
    return EXIT_OK


def cmd_mark_stale(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.mark_stale(project, cycle, item, reason=args.reason, commit=not args.no_commit)
    _emit(args, res, _result_text("stale", res))
    return EXIT_OK


def cmd_defer(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.defer(project, cycle, item, reason=args.reason, tracked_in=args.tracked_in or "",
                    commit=not args.no_commit)
    _emit(args, res, _result_text("deferred", res))
    return EXIT_OK


def cmd_delete(project: Project, args) -> int:
    cycle, item = _item(project, args, args.id)
    res = ops.delete_item(project, cycle, item, reason=args.reason or "", detach=args.detach,
                          dry_run=args.dry_run, commit=not args.no_commit)
    if args.dry_run:
        text = [f"{res['id']} ({res['status']}): " + ("can be deleted" if res["eligible"] else "cannot be deleted")]
        text += [f"  blocker: {b}" for b in res["blockers"]]
        text += [f"  detach from: {d}" for d in res["detach"]] if args.detach else []
        _emit(args, res, "\n".join(text))
    else:
        _emit(args, res, _result_text("deleted", res))
    return EXIT_OK


def _target_cycles(project: Project, args) -> list:
    if getattr(args, "all", False) or (not args.cycle and len(project.live_cycles()) != 1
                                       and not project.cfg["paths"]["default_cycle"]):
        cycles = project.live_cycles()
    else:
        cycles = [project.resolve_cycle(args.cycle)]
    if getattr(args, "include_archived", False):
        cycles += [c for c in project.archived_cycles() if c.path not in {x.path for x in cycles}]
    return cycles


def cmd_sync(project: Project, args) -> int:
    changed = []
    for c in _target_cycles(project, args):
        changed += views.sync(project, c)
    data = {"changed": [display(project.root, p) for p in changed]}
    _emit(args, data, "\n".join(f"synced {p}" for p in data["changed"]) or "views already in sync")
    return EXIT_OK


def cmd_check(project: Project, args) -> int:
    cycles = _target_cycles(project, args)
    findings = checkmod.run(project, cycles, quick=args.quick)
    errors = [f for f in findings if f.level == "error"]
    data = {"cycles": [c.name for c in cycles], "errors": len(errors),
            "warnings": len(findings) - len(errors), "findings": [f.__dict__ for f in findings]}
    tail = f"check: {len(errors)} error(s), {len(findings) - len(errors)} warning(s) in {len(cycles)} cycle(s)"
    _emit(args, data, "\n".join([*(str(f) for f in findings), tail]))
    return EXIT_FAIL if errors else EXIT_OK


def cmd_status(project: Project, args) -> int:
    cycles = _target_cycles(project, args)
    age = int(project.cfg["status"]["review_age_days"])
    out, texts = [], []
    for c in cycles:
        s = {"seq": c.seq, **selection.summary(c, review_age_days=age)}
        for key in ("next_task", "next_review", "next_fix"):
            s[key] = s[key].as_dict(project.root)
        out.append(s)
        t = s["tasks"]
        fx = s["open_fixes"]
        texts.append("\n".join([
            f"cycle {c.name}{f' #{c.seq}' if c.seq else ''} [{c.prefix or 'no prefix'}] — {display(project.root, c.path)}",
            f"  tasks: {t['done']} done, {t['in-progress']} in-progress, {t['pending']} pending, "
            f"{t['blocked']} blocked, {t['skipped']} skipped ({t['total']} total)",
            f"  review queue: {len(s['review_queue'])}"
            + (f" ({', '.join(s['review_queue'])})" if s["review_queue"] else "")
            + (f"; aged: {', '.join(s['review_aged'])}" if s["review_aged"] else ""),
            "  open fixes: " + ", ".join(f"{k} {v}" for k, v in fx.items())
            + (f"; blocked: {s['open_fixes_blocked']} — {selection.until(s['blocked_fixes'])}"
               if s["blocked_fixes"] else "")
            + (f"; deferred: {', '.join(f'{k} ({v or chr(8212)})' for k, v in s['deferred_fixes'].items())}"
               if s["deferred_fixes"] else ""),
            *([f"  decisions waiting: {', '.join(s['open_decisions'])}"] if s["open_decisions"] else []),
            f"  next task: {s['next_task']['id'] or '— ' + s['next_task']['reason']}",
            f"  next review: {s['next_review']['id'] or '—'}",
            f"  next fix: {s['next_fix']['id'] or '—'}",
            f"  suggested: /rite:{s['suggestion']['command']} — {s['suggestion']['reason']}",
        ]))
    if not cycles:
        texts.append(f"no live cycle under {display(project.root, project.cycles_root)} (run /rite:new-cycle)")
    _emit(args, {"cycles": out, "session_language": project.cfg["project"]["session_language"]},
          "\n\n".join(texts))
    return EXIT_OK


def cmd_decision(project: Project, args) -> int:
    cycle = project.resolve_cycle(args.cycle)
    if args.action == "new":
        res = decisions.new(project, cycle, question=args.question, options=args.option or [],
                            recommended=args.recommended, item_id=args.item, kind=args.kind or "",
                            source=args.source or "", context=args.context or "", block=args.block,
                            commit=not args.no_commit)
        _emit(args, res, f"asked {res['id']}" + (f" (blocks {res['item']})" if res["blocks"] else "")
              + (f"; commit {res['commit']}" if res["commit"] else ""))
        return EXIT_OK
    from . import run as runmod
    if args.action == "answer":
        res = runmod.answer_decision(project, cycle, args.id, answer=args.answer, note=args.note or "",
                                     commit=not args.no_commit)
        if res.get("queued"):
            _emit(args, res, f"queued {res['id']}: {res['answer']} — a step is running in the run's checkout; "
                             "the run applies it when that step ends")
            return EXIT_OK
        _emit(args, res, f"decided {res['id']}: {res['answer']}"
              + (" in the run's checkout" if res["where"] == "run" else "")
              + (f"; {res['unblocked']} back to pending" if res["unblocked"] else "")
              + (f"; commit {res['commit']}" if res["commit"] else "")
              + (f"; `{res['land']}` brings it here" if res["where"] == "run" else ""))
        return EXIT_OK
    asked = runmod.decisions_view(project, cycle, include_answered=True)
    if args.action == "check":
        d = next((x for x in asked if x.get("id") == args.id), None) or decisions.find(cycle, args.id)
        _emit(args, d, decisions.render(d))
        return EXIT_OK if d.get("status") == "answered" else EXIT_FAIL
    shown = asked if args.include_answered else [d for d in asked if d.get("status") == "open"]
    data = {"cycle": cycle.name, "open": sum(1 for d in asked if d.get("status") == "open"),
            "total": len(asked), "decisions": shown}
    _emit(args, data, "\n".join(decisions.render(d) for d in shown) or f"no decision waits in {cycle.name}")
    return EXIT_OK


def cmd_run(project: Project, args) -> int:
    from . import run as runmod
    cycle = project.resolve_cycle(args.name or args.cycle)
    if args.log:
        entries = runmod.read_journal(project, cycle)[-args.tail:]
        _emit(args, {"cycle": cycle.name, "journal": str(runmod.journal_path(project, cycle)), "entries": entries},
              "\n".join(f"{e.get('at')} {e.get('run')} {e.get('event')}: "
                        + str(e.get("prompt") or e.get("detail") or e.get("id") or "") for e in entries)
              or f"no run of {cycle.name} is recorded")
        return EXIT_OK
    if args.stop or args.safe:
        if not args.stop:
            raise RiteError("--safe goes with --stop")
        res = runmod.stop_run(project, cycle, safe=args.safe, wait=args.wait,
                              say=None if args.json else (lambda line: print(line, file=sys.stderr, flush=True)))
        how = {"flag": "stopped between two steps", "term": "stopped (the step under way was killed)",
               "kill": "killed, with its step", "already": "no run was going"}[res["stopped"]]
        lines = [f"{cycle.name}: {how}"]
        for k in res.get("kept", []):
            lines.append(f"kept {k['item']}'s work in progress: {k['sha']} ({', '.join(k['paths'])})")
        if res.get("state_commit"):
            lines.append(f"committed the cycle's state the step left: {res['state_commit']}")
        for p in res.get("unknown", []) + res.get("left", []):
            lines.append(f"left uncommitted: {p}")
        if res.get("in_progress"):
            lines.append(f"in progress (resume first): {', '.join(res['in_progress'])}")
        if res.get("land"):
            lines.append(f"on the run's branch: `{res['land']}` brings it here")
        lines.append(f"next: {res['next']}")
        _emit(args, res, "\n".join(lines))
        return EXIT_OK if res.get("clean", not res.get("left")) else EXIT_FAIL
    if args.note:
        entry = runmod.note(project, cycle, args.note, kind=args.kind, item=args.item)
        _emit(args, entry, f"noted ({entry['kind']}): {entry['text']}")
        return EXIT_OK
    if args.land:
        data = runmod.land(project, cycle)
        _emit(args, data, f"landed {data['landed']} commit(s) of {data['branch']}" if data["landed"]
              else f"{data['branch']} has nothing this branch lacks")
        return EXIT_OK
    bash = args.bash
    if bash is None and not args.dry_run and _interactive():
        bash = _ask_bash(project, args)
    if args.remember:
        if not bash:
            raise RiteError("--remember writes the --bash given: name one")
        runmod.remember_bash(project, bash)
    result = runmod.run(project, cycle, only_phase=args.phase, dry_run=args.dry_run, max_steps=args.max_steps,
                        phase_gate=args.gate, budget_usd=args.budget, worktree=args.worktree, bash=bash)
    _emit(args, result, runmod.render(result))
    return EXIT_OK if result["stop"]["reason"] in runmod.CLEAN_STOPS else EXIT_FAIL


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def _ask_bash(project: Project, args) -> str | None:
    """Ask, once, what the steps may run, when rite.toml does not say and a person is at the terminal."""
    from . import run as runmod
    cfg = runmod.settings(project)
    if runmod.bash_mode(cfg, args.worktree)[1]:
        return None
    problem = runmod.sandbox_problem()
    say = lambda line: print(line, file=sys.stderr, flush=True)  # noqa: E731
    say("rite run: each step is a session nobody watches. What may it run?")
    say("  1) sandbox — any command, in a checkout of its own, confined by the OS sandbox: writes only there, "
        "no network" + (f"  [unavailable here: {problem}]" if problem else "  (recommended)"))
    say("  2) open    — any command, in a checkout of its own, without the sandbox; pushes, resets and "
        "deletions outside the checkout are still refused" + ("  (recommended here)" if problem else ""))
    say("  3) off     — only the commands the repository declares: safest, reviews see less")
    default = "2" if problem else "1"
    choice = input(f"choice [{default}]: ").strip() or default
    bash = {"1": "sandbox", "2": "open", "3": "off"}.get(choice, choice)
    if bash not in ("sandbox", "open", "off"):
        raise RiteError(f"{choice!r} is not one of 1, 2, 3")
    if input("remember it for this project (rite.toml)? [y/N]: ").strip().lower() in ("y", "yes", "s", "sim"):
        args.remember = True
    return bash


def cmd_risk(project: Project, args) -> int:
    from . import risk, run as runmod
    cycle = project.resolve_cycle(args.name or args.cycle)
    data = risk.cycle_risk(project, cycle, runmod.weak_criteria(project, cycle), _phases_arg(cycle, args))
    _emit(args, data, risk.render(data))
    return EXIT_OK


def cmd_permissions(project: Project, args) -> int:
    from . import run as runmod
    cycle = project.resolve_cycle(args.name or args.cycle)
    rules = runmod.allow_list(project, cycle)
    extra = [str(t) for t in project.cfg["run"]["allowed_tools"]]
    _emit(args, {"cycle": cycle.name, "generated": rules, "configured": extra,
                 "auto_allow": project.cfg["run"]["auto_allow"],
                 "permission_mode": project.cfg["run"]["permission_mode"]},
          "\n".join([*rules, *(f"{t}  ([run].allowed_tools)" for t in extra)]))
    return EXIT_OK


def cmd_serve(project: Project, args) -> int:
    from . import board
    return board.serve(project.root, host=args.host, port=args.port, tries=args.tries, poll=args.poll,
                       open_browser=not args.no_browser, as_json=args.json, restart=args.restart,
                       if_stale=args.if_stale, show_activity=args.show_activity)


def cmd_board_status(project: Project, args) -> int:
    from . import boardproc
    data = boardproc.status(project.root)
    _emit(args, data, boardproc.render_status(data))
    return EXIT_OK


def cmd_batch_plan(project: Project, args) -> int:
    from . import batch
    cycle = project.resolve_cycle(args.cycle)
    tokens = _ids(args.targets)
    if args.phase is not None:
        return _batch_plan_phase(project, cycle, args, tokens)
    if tokens == ["all"]:
        if args.kind == "task":
            raise RiteError("'all' is for fixes and reviews; a task batch takes a number (default 2)")
        open_now = (len(selection.review_queue(cycle)) if args.kind == "review"
                    else sum(f.status != "blocked" for f in selection.open_fixes(cycle)))
        tokens = [str(max(open_now, 1))]
    count = int(tokens[0]) if len(tokens) == 1 and tokens[0].isdigit() else None
    ids = [] if count is not None else tokens
    if count is not None and count < 1:
        raise RiteError("batch size must be >= 1")
    items = batch.select(cycle, args.kind, count, ids)
    if not items:
        raise RiteError(f"no selectable {args.kind} in cycle {cycle.name} (see: rite.py next {args.kind})")
    data = batch.plan(project, cycle, items, kind=args.kind)
    _emit(args, data, batch.render_text(data))
    return EXIT_OK


def _batch_plan_phase(project: Project, cycle, args, tokens: list[str]) -> int:
    from . import batch, phase
    if args.kind != "task":
        raise RiteError("--phase plans tasks; fixes and reviews take a count, IDs or 'all'")
    if tokens:
        raise RiteError("--phase and a count or IDs exclude each other")
    wanted = str(args.phase)
    phases = phase.phases(cycle)
    if wanted not in phases:
        raise RiteError(f"cycle {cycle.name} has no phase {wanted}; its phases: {', '.join(phases) or 'none'}")
    items = batch.select_phase(cycle, wanted)
    if not items:
        left = [f"{t.id} {t.status}" for t in cycle.tasks if str(t.fields.get("phase")) == wanted]
        raise RiteError(f"no selectable task in phase {wanted} of cycle {cycle.name}: {', '.join(left)}")
    data = {**batch.plan(project, cycle, items, kind="task"), "phase": wanted}
    _emit(args, data, batch.render_text(data))
    return EXIT_OK


def cmd_new_cycle(project: Project, args) -> int:
    from . import lifecycle
    res = lifecycle.new_cycle(project, args.name, args.prefix, plan=args.plan, ticket=args.ticket,
                              local=args.local, commit=args.commit, copy_plan=args.copy_plan,
                              pitfalls_from=args.pitfalls_from)
    lines = [f"created cycle {res['cycle']} [{res['prefix']}] at {res['path']}"
             + (f", ticket {res['ticket']}" if res["ticket"] else "") + (", local" if res["local"] else "")]
    if res["plan_copied_from"]:
        lines.append(f"  copied plan {res['plan_copied_from']} -> {res['plan']}")
    if res["pitfalls_copied_from"]:
        lines.append(f"  pitfalls copied from {res['pitfalls_copied_from']}")
    lines += [f"  {p}" for p in res["created"]]
    if res["commit"]:
        lines.append(f"  committed {res['commit']}")
    for path, ignored in (res["ignored"] or {}).items():
        if not ignored:
            lines.append(f"  warning: {path} is not ignored by git; add it to .gitignore to keep it local")
    text = "\n".join(lines)
    _emit(args, res, text)
    return EXIT_OK


def cmd_publish(project: Project, args) -> int:
    from . import lifecycle
    res = lifecycle.publish(project, project.resolve_cycle(args.name))
    _emit(args, res, f"published cycle {res['cycle']}: committed {res['commit']} ({', '.join(res['files'])})")
    return EXIT_OK


def cmd_archive(project: Project, args) -> int:
    from . import lifecycle
    cycle = project.resolve_cycle(args.name)
    res = lifecycle.archive(project, cycle, commit=not args.no_commit, dry_run=args.dry_run,
                            rewrite_bare=args.rewrite_bare)
    if res["blockers"]:
        lines = [f"cycle {res['cycle']} cannot close:"] + [f"  - {b}" for b in res["blockers"]]
    elif args.dry_run:
        lines = [f"cycle {res['cycle']} can close: {res['from']} -> {res['to']}"]
        if res["unrewritten"]:
            lines.append(f"  would stay naming the old folder ({len(res['unrewritten'])}; --rewrite-bare rewrites them):")
            lines += [f"    {h['path']}:{h['line']}: {h['text']}" for h in res["unrewritten"]]
    else:
        lines = [f"archived {res['cycle']}: {res['from']} -> {res['to']}"]
        if res["rewritten"]:
            lines.append(f"  links rewritten in: {', '.join(res['rewritten'])}")
        if res["bare_rewritten"]:
            lines.append("  bare paths rewritten in: " + ", ".join(f"{b['path']} ({b['lines']})"
                                                               for b in res["bare_rewritten"]))
        if res["unrewritten"]:
            lines.append(f"  not rewritten ({len(res['unrewritten'])}): still name the old folder")
            lines += [f"    {h['path']}:{h['line']}: {h['text']}" for h in res["unrewritten"]]
        if res["commit"]:
            lines.append(f"  committed {res['commit']}")
        elif res.get("local"):
            lines.append("  local cycle: moved on disk, nothing committed")
    text = "\n".join(lines)
    _emit(args, res, text)
    return EXIT_FAIL if res["blockers"] else EXIT_OK


def cmd_anchors(project: Project, args) -> int:
    from . import markdown
    path = Path(args.file)
    path = path if path.is_absolute() else project.root / path
    if not path.is_file():
        raise RiteError(f"{args.file} not found")
    # relative links are written from an item file, i.e. from the cycle folder
    base = project.resolve_cycle(args.cycle).path / "item.md" \
        if project.cfg.link_style == "relative" else project.root / "item.md"
    link = make_link(project.root, base, path, project.cfg.link_style)
    rows = []
    for level, title, slug, number in markdown.heading_anchors(path.read_text(encoding="utf-8")):
        anchor = number or slug
        rows.append({"level": level, "title": title, "anchor": anchor, "slug": slug,
                     "source_of_truth": f"{link}#{anchor}"})
    _emit(args, {"file": display(project.root, path), "headings": rows},
          "\n".join(f"{'  ' * (r['level'] - 1)}{r['title']}  ->  {r['source_of_truth']}" for r in rows))
    return EXIT_OK


def cmd_phase(project: Project, args) -> int:
    from . import phase
    cycle = project.resolve_cycle(args.name)
    data = phase.phase_report(project, cycle, args.phase,
                              review_age_days=int(project.cfg["status"]["review_age_days"]))
    _emit(args, data, phase.render_text(data))
    return EXIT_OK


def cmd_stats(project: Project, args) -> int:
    from . import stats
    cycle = project.resolve_cycle(args.name)
    data = stats.cycle_stats(project, cycle, _phases_arg(cycle, args))
    _emit(args, data, stats.render_text(data))
    return EXIT_OK


def _phases_arg(cycle, args) -> list[str] | None:
    """`--phase`, repeated or comma-separated, checked against the cycle's phases; None without it."""
    from . import phase
    return phase.check_phases(cycle, args.phase) if args.phase else None


def cmd_retro_suggest(project: Project, args) -> int:
    from . import retro
    cycle = project.resolve_cycle(args.name)
    data = retro.suggest(project, cycle, previous=args.previous, phases=_phases_arg(cycle, args))
    _emit(args, data, retro.render_text(data))
    return EXIT_OK


def cmd_retro_scope(project: Project, args) -> int:
    from . import retro
    if not args.phase and not args.since_last:
        raise RiteError("rite retro-scope needs --phase or --since-last")
    data = retro.scope(project, project.resolve_cycle(args.name), args.phase, since_last=args.since_last,
                       review_age_days=int(project.cfg["status"]["review_age_days"]))
    _emit(args, data, retro.render_scope(data))
    return EXIT_OK if data["ready"] else EXIT_FAIL


def cmd_relink(project: Project, args) -> int:
    from . import lifecycle
    cycles = _target_cycles(project, args)
    changes = lifecycle.relink(project, cycles, write=args.write)
    total = sum(c["links"] for c in changes)
    lines = [f"  {c['file']}: {c['links']} link(s)" for c in changes]
    head = f"{'rewrote' if args.write else 'would rewrite'} {total} link(s) in {len(changes)} file(s) " \
           f"to {project.cfg.link_style}"
    _emit(args, {"style": project.cfg.link_style, "changes": changes, "written": args.write},
          "\n".join([head, *lines] + ([] if args.write else ["dry run: pass --write"])))
    return EXIT_OK


def cmd_sections(project: Project, args) -> int:
    from . import sections
    cycles = project.all_cycles() if args.all else [project.resolve_cycle(args.cycle)]
    data = sections.detect(project, cycles)
    lines = [f"# proposed from {len(cycles)} cycle(s): {', '.join(data['cycles'])}", data["block"].rstrip()]
    if args.write:
        data["write"] = sections.write(project, data["keys"])
        written = data["write"]["written"]
        lines.append(f"wrote {', '.join(written)} to {data['write']['file']}" if written
                     else "nothing to write: every detected title is already configured")
    else:
        lines.append("dry run: nothing written (pass --write to merge the matched keys into rite.toml)")
    _emit(args, data, "\n".join(lines))
    return EXIT_OK


def cmd_migrate(args) -> int:
    from . import migrate
    if args.source not in ("we2002", "frontmatter", "graph", "cycle-order"):
        raise RiteError(f"unknown source {args.source!r}; supported: cycle-order, frontmatter, graph, we2002")
    if args.order and args.source != "cycle-order":
        raise RiteError("--order is for --from cycle-order")
    if args.source == "frontmatter":
        return _migrate_frontmatter(args)
    if args.source == "graph":
        return _migrate_graph(args)
    if args.source == "cycle-order":
        return _migrate_cycle_order(args)
    root = Path(args.root).resolve() if args.root else Path.cwd()
    report = migrate.migrate_we2002(root, write=args.write)
    r = report.as_dict()
    lines = [f"{'migrated' if args.write else 'would migrate'} {r['items']} items in {len(r['cycles'])} cycles:"]
    lines += [f"  {c}" for c in r["cycles"]]
    lines.append(f"files {'changed' if args.write else 'to change'}: {len(r['changed'])}")
    if r["approximated_commits"]:
        lines.append(f"done_commit approximated by the last commit touching the item file "
                     f"({len(r['approximated_commits'])}): " + ", ".join(r["approximated_commits"]))
    if r["unresolved_commits"]:
        lines.append(f"done items without a findable work commit ({len(r['unresolved_commits'])}): "
                     + ", ".join(r["unresolved_commits"]))
    lines += [f"warning: {w}" for w in r["warnings"]]
    if r["actions"]:
        lines.append(f"action required ({len(r['actions'])}):")
        lines += [f"  {a['item']} ({a['file']}): {a['action']}" for a in r["actions"]]
    if not args.write:
        lines.append("dry run: nothing written (pass --write, on a branch)")
    _emit(args, r, "\n".join(lines))
    return EXIT_OK


def _migrate_frontmatter(args) -> int:
    from . import migrate
    root = config.find_root(Path(args.root) if args.root else Path.cwd())
    report = migrate.to_json(root, write=args.write, commit=args.commit)
    r = report.as_dict()
    verb = "moved" if args.write else "would move"
    lines = [f"{verb} the state of {r['items']} items in {len(r['cycles'])} cycle(s) to JSON:"]
    lines += [f"  {c}" for c in r["cycles"]]
    if r["skipped"]:
        lines.append(f"already on JSON, left as is: {', '.join(r['skipped'])}")
    lines.append(f"files {'written' if args.write else 'to write'}: {len(r['changed'])}")
    if r["extra_keys"]:
        lines.append("fields outside Rite's vocabulary, kept in the JSON: "
                     + ", ".join(f"{k} ({n})" for k, n in sorted(r["extra_keys"].items())))
    if r["comments"]:
        lines.append(f"frontmatter comments dropped (JSON has none): {r['comments']} line(s)")
    lines += [f"warning: {w}" for w in r["warnings"]]
    if r["commit"]:
        lines.append(f"committed {r['commit']}")
    if not args.write:
        lines.append("dry run: nothing written (pass --write, optionally --commit)")
    elif r["cycles"]:
        lines.append("next: rite check --all --include-archived")
    _emit(args, r, "\n".join(lines))
    return EXIT_OK


def _migrate_graph(args) -> int:
    from . import migrate
    root = config.find_root(Path(args.root) if args.root else Path.cwd())
    report = migrate.graph_regions(root, write=args.write, commit=args.commit)
    r = report.as_dict()
    verb = "generated" if args.write else "would generate"
    lines = [f"{verb} the dependency graph of {len(r['cycles'])} cycle(s) from depends_on:"]
    lines += [f"  {c}" for c in r["cycles"]]
    if r["skipped"]:
        lines.append(f"already generated, left as is: {', '.join(r['skipped'])}")
    lines.append(f"files {'written' if args.write else 'to write'}: {len(r['changed'])}")
    lines += [f"warning: {w}" for w in r["warnings"]]
    if r["commit"]:
        lines.append(f"committed {r['commit']}")
    if not args.write:
        lines.append("dry run: nothing written (pass --write, optionally --commit)")
    elif r["cycles"]:
        lines.append("next: rite check --all --include-archived")
    _emit(args, r, "\n".join(lines))
    return EXIT_OK


def _migrate_cycle_order(args) -> int:
    from . import migrate
    root = config.find_root(Path(args.root) if args.root else Path.cwd())
    report = migrate.cycle_order(root, write=args.write, commit=args.commit,
                                 order=_ids(args.order) if args.order else None)
    r = report.as_dict()
    lines = [f"{'numbered' if args.write else 'would number'} {len(r['cycles'])} cycle(s):"]
    lines += [f"  {c}" for c in r["cycles"]]
    if r["skipped"]:
        lines.append(f"already numbered, kept: {', '.join(r['skipped'])}")
    lines.append(f"files {'written' if args.write else 'to write'}: {len(r['changed'])}")
    if r["commit"]:
        lines.append(f"committed {r['commit']}")
    if not args.write:
        lines.append("dry run: nothing written (pass --write, optionally --commit; "
                     "--order a,b,c for the order the plan states)")
    _emit(args, r, "\n".join(lines))
    return EXIT_OK


def cmd_plugin_info(args) -> int:
    from . import plugin
    data = plugin.info(args.plugins_dir and Path(args.plugins_dir))
    _emit(args, data, plugin.render_info(data))
    return EXIT_OK


def cmd_clear_cache(args) -> int:
    from . import plugin
    data = plugin.clear(args.plugins_dir and Path(args.plugins_dir), dry_run=args.dry_run)
    _emit(args, data, plugin.render_clear(data))
    return EXIT_OK


def cmd_tokens(args) -> int:
    """Thin on purpose: the measurement is tools/token_report.py, so the two cannot disagree."""
    tools = Path(__file__).resolve().parent.parent / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import token_report
    argv = ["--dir", args.dir, "--top", str(args.top), "--tolerance", str(args.tolerance),
            "--cache-weight", str(args.cache_weight)]
    argv += ["--by", args.by]
    for flag in ("project", "since", "until", "markdown", "check"):
        value = getattr(args, flag)
        argv += [f"--{flag}", value] if value else []
    argv += [x for c in args.command or [] for x in ("--command", c)]
    argv += ["--latest"] if args.latest else []
    argv += ["--json"] if args.json else []
    argv += ["--suggest-limits"] if args.suggest_limits else []
    return token_report.main(argv)


def cmd_guard(project: Project, args) -> int:
    from . import guard
    verdict = guard.classify(project.cfg, Path(args.path))
    _emit(args, verdict, verdict["message"] or "allowed")
    return EXIT_FAIL if verdict["blocked"] else EXIT_OK


# --- parser --------------------------------------------------------------------
def _work_commit_args(s: argparse.ArgumentParser) -> None:
    """close and finish: the work commit, or --no-repo when the only artifact lives outside git."""
    s.add_argument("--sha", help="the work commit (default HEAD)")
    s.add_argument("--no-repo", action="store_true",
                   help=f"finished without a work commit (a document outside git); records done_commit: "
                        f"{config.NO_COMMIT}, needs --reason")
    s.add_argument("--reason", default="", help="with --no-repo: what was done and where")
    s.add_argument("--amend-files", action="store_true",
                   help="add the work commit's paths outside the declared files to them (logged as Files amended)")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", help="repository root (default: nearest folder with rite.toml)")
    common.add_argument("--json", action="store_true", help="machine-readable output")
    common.add_argument("--cycle", help="cycle name or folder (default: resolve-cycle rules)")

    p = argparse.ArgumentParser(prog="rite.py", description="Deterministic bookkeeping for the Rite workflow.")
    p.add_argument("--version", action="version", version=f"rite {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    s = sub.add_parser("resolve-cycle", parents=[common], help="print the cycle the rules select")
    s.add_argument("name", nargs="?")
    s.set_defaults(fn=cmd_resolve_cycle)

    s = sub.add_parser("begin", parents=[common],
                       help="resolve cycle and item, take it, and return everything the work needs")
    s.add_argument("kind", choices=["task", "fix", "review"])
    s.add_argument("--id", help="work on this item instead of the selected one")
    s.add_argument("--no-claim", action="store_true",
                   help="resolve without taking the item: for a run that only plans")
    s.set_defaults(fn=cmd_begin)

    s = sub.add_parser("context", parents=[common],
                       help="the item, its plan section, the profile's rules and matching pitfalls")
    s.add_argument("id")
    s.set_defaults(fn=cmd_context)

    s = sub.add_parser("gates", parents=[common], help="run the global and profile gates")
    s.add_argument("--id", help="run them in this item's repository")
    s.add_argument("--tail", type=int, default=20, help="lines kept from a passing gate")
    s.set_defaults(fn=cmd_gates)

    s = sub.add_parser("reproduce", parents=[common],
                       help="run a fix's Evidence commands and report their output (never a verdict)")
    s.add_argument("id", nargs="?", help="the fix (or --all)")
    s.add_argument("--all", action="store_true", help="every open or blocked fix of the cycle, one after the other")
    s.add_argument("--kind", choices=("fix",), default="fix", help="only fixes carry evidence to reproduce")
    s.add_argument("--tail", type=int, default=20, help="lines kept from a command that exits 0")
    s.add_argument("--scratch", action="store_true", help="run in an exported copy of HEAD")
    s.add_argument("--timeout", type=float, metavar="SECONDS",
                   help="kill a command (and its children) running longer; default [limits].reproduce_timeout_s")
    s.set_defaults(fn=cmd_reproduce)

    s = sub.add_parser("control", parents=[common],
                       help="run a done task's criteria before its work commit; exit 1 when one passed already")
    s.add_argument("id", help="the task")
    s.add_argument("--tail", type=int, default=20, help="lines kept from a command that exits 0")
    s.add_argument("--timeout", type=float, metavar="SECONDS",
                   help="kill a command running longer; default [limits].reproduce_timeout_s")
    s.set_defaults(fn=cmd_control)

    s = sub.add_parser("verify", parents=[common],
                       help="run the Verification of fixes closed as done; exit 1 when one is red again")
    s.add_argument("ids", nargs="*", help="the fixes (default: every fix of the cycle closed as done)")
    s.add_argument("--task", metavar="TASK", help="only the fixes that go back to this task")
    s.add_argument("--tail", type=int, default=20, help="lines kept from a command that exits 0")
    s.add_argument("--timeout", type=float, metavar="SECONDS",
                   help="kill a command (and its children) running longer; default [limits].reproduce_timeout_s")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("sweep", parents=[common], help="find stale mentions of what an item changed")
    s.add_argument("--terms", action="append", required=True, help="comma-separated or repeated")
    s.add_argument("--id", help="skip this item's own file")
    s.set_defaults(fn=cmd_sweep)

    s = sub.add_parser("finish", parents=[common], help="close the item, check the cycle, pick the next")
    s.add_argument("id")
    _work_commit_args(s)
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_finish)

    s = sub.add_parser("next", parents=[common], help="select the next task, review or fix")
    s.add_argument("what", choices=["task", "review", "fix"])
    s.set_defaults(fn=cmd_next)

    s = sub.add_parser("new-task", parents=[common], help="create a task with an atomically allocated ID")
    s.add_argument("--title", required=True)
    s.add_argument("--type", required=True)
    s.add_argument("--phase", required=True)
    s.add_argument("--depends-on", action="append", help="IDs, comma-separated or repeated")
    s.add_argument("--source-of-truth", required=True, help="link to the plan section, e.g. /docs/plans/P.md#4.2")
    s.add_argument("--slug")
    s.add_argument("--repo", help="workspace: folder of the git repository the work lands in")
    s.set_defaults(fn=cmd_new_task)

    s = sub.add_parser("new-fix", parents=[common], help="create a fix with an atomically allocated ID")
    s.add_argument("--origin", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--severity", required=True, choices=list(config.SEVERITIES))
    s.add_argument("--depends-on", action="append")
    s.add_argument("--slug")
    s.add_argument("--repo", help="workspace: repository of the fix (default: its origin's)")
    s.set_defaults(fn=cmd_new_fix)

    s = sub.add_parser("commit-new", parents=[common], help="commit a new, filled-in item with the views")
    s.add_argument("id")
    s.set_defaults(fn=cmd_commit_new)

    s = sub.add_parser("close", parents=[common], help="record a finished item from its work commit")
    s.add_argument("id")
    _work_commit_args(s)
    s.add_argument("--no-commit", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_close)

    s = sub.add_parser("rebind", parents=[common],
                       help="point a closed item at its rewritten work commit (after squash/rebase)")
    s.add_argument("id")
    s.add_argument("--sha", required=True, help="the work commit as it is now")
    s.add_argument("--relog", action="store_true",
                   help="recompute the earlier and shared commits of the last Closed entry (with --sha the "
                        "recorded commit, only that)")
    s.add_argument("--repo", help="the repository the commit is in (`.` Rite's own); default: the item's, "
                   "then Rite's")
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_rebind)

    s = sub.add_parser("commit-refs", parents=[common],
                       help="subject template and trailers for an item's work commit")
    s.add_argument("id")
    s.set_defaults(fn=cmd_commit_refs)

    s = sub.add_parser("mark", parents=[common], help="set pending/in-progress/blocked/skipped")
    s.add_argument("id")
    s.add_argument("status")
    s.add_argument("--reason")
    s.add_argument("--unblocked-by", help="a blocked fix: the command that passes once it can go on")
    s.add_argument("--commit", action="store_true")
    s.set_defaults(fn=cmd_mark)

    s = sub.add_parser("mark-reviewed", parents=[common], help="record a review (and the fixes it opened)")
    s.add_argument("id")
    s.add_argument("--fixes", action="append", help="fix IDs opened by this review")
    s.add_argument("--no-commit", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_mark_reviewed)

    s = sub.add_parser("mark-stale", parents=[common], help="close a fix whose symptom no longer reproduces")
    s.add_argument("id")
    s.add_argument("--reason", required=True)
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_mark_stale)

    s = sub.add_parser("defer", parents=[common],
                       help="close a fix that is real but left out of the cycle by decision (tracked elsewhere)")
    s.add_argument("id")
    s.add_argument("--reason", required=True, help="who decided, and why the problem is out of this cycle")
    s.add_argument("--tracked-in", help="where the problem lives on: an issue URL, a ticket, another item")
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_defer)

    s = sub.add_parser("delete", parents=[common],
                       help="delete an item never worked on (created by mistake); its ID is never reused")
    s.add_argument("id")
    s.add_argument("--reason", help="why the item should not exist (required unless --dry-run)")
    s.add_argument("--detach", action="store_true", help="drop the item from other items' depends_on")
    s.add_argument("--dry-run", action="store_true", help="report eligibility and blockers; write nothing")
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_delete)

    s = sub.add_parser("set", parents=[common],
                       help="set an item's planning fields (files, resources, depends_on)")
    s.add_argument("id")
    s.add_argument("--files", action="append", help="predicted paths/globs (repeat or comma-separate; '' empties)")
    s.add_argument("--resources", action="append", help="serialized resources the item needs")
    s.add_argument("--depends-on", action="append",
                   help="item IDs of the cycle, replacing the list (repeat or comma-separate; '' empties)")
    s.set_defaults(fn=cmd_set)

    s = sub.add_parser("retitle", parents=[common],
                       help="give a task or fix a new title: its state, its heading and the views")
    s.add_argument("id")
    s.add_argument("--title", required=True)
    s.add_argument("--reason", help="why, recorded in the Execution Log (the decision that moved the scope)")
    s.add_argument("--no-commit", action="store_true")
    s.set_defaults(fn=cmd_retitle)

    s = sub.add_parser("set-cycle", parents=[common], help="set a cycle's order, ticket, plan, pitfalls file or seq")
    s.add_argument("--order", action="append", help="task IDs in execution order (repeat or comma-separate)")
    s.add_argument("--ticket", help="external tracker key ('' clears it)")
    s.add_argument("--plan", help="plan link, in [paths].link_style ('' clears it)")
    s.add_argument("--pitfalls", help="an existing pitfalls file, repo-relative ('' back to [naming])")
    s.add_argument("--seq", help="the cycle's place among all cycles (1 runs first)")
    s.set_defaults(fn=cmd_set_cycle)

    s = sub.add_parser("sync", parents=[common], help="regenerate progress/fixes tables from the JSON state")
    s.add_argument("--all", action="store_true")
    s.add_argument("--include-archived", action="store_true", help="also archived cycles")
    s.set_defaults(fn=cmd_sync)

    s = sub.add_parser("check", parents=[common], help="validate items, links, views and profile")
    s.add_argument("--all", action="store_true")
    s.add_argument("--include-archived", action="store_true", help="also archived cycles")
    s.add_argument("--quick", action="store_true", help="skip git, link and profile checks")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("status", parents=[common], help="summarise cycles and suggest the next command")
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("decision", parents=[common],
                       help="the cycle's decision queue: questions only the user answers")
    ds = s.add_subparsers(dest="action", required=True, metavar="ACTION")
    d = ds.add_parser("new", parents=[common], help="queue a question (a run with nobody to ask)")
    d.add_argument("--question", required=True)
    d.add_argument("--option", action="append", help="one option; repeat (at least two)")
    d.add_argument("--recommended", help="the option the asker would take")
    d.add_argument("--item", help="the task or fix the question is about")
    d.add_argument("--block", action="store_true", help="mark --item blocked until the answer")
    d.add_argument("--kind", help="what is being decided: defer, gap, guarded-path, scope, ...")
    d.add_argument("--context", help="one line the user needs to decide")
    d.add_argument("--source", help="the command that asks")
    d.add_argument("--no-commit", action="store_true")
    d = ds.add_parser("answer", parents=[common], help="record the user's answer; unblocks the item")
    d.add_argument("id")
    d.add_argument("--answer", required=True, help="one of the options, or the user's own words")
    d.add_argument("--note")
    d.add_argument("--no-commit", action="store_true")
    d = ds.add_parser("list", parents=[common], help="the decisions that wait (or all of them)")
    d.add_argument("--include-answered", action="store_true")
    d = ds.add_parser("check", parents=[common], help="exit 0 once the decision is answered")
    d.add_argument("id")
    s.set_defaults(fn=cmd_decision)

    s = sub.add_parser("run", parents=[common],
                       help="drive a cycle: execute, review and fix, phase by phase, a headless session per step")
    s.add_argument("name", nargs="?", help="the cycle (or --cycle)")
    s.add_argument("--phase", help="only this phase, then stop")
    s.add_argument("--dry-run", action="store_true", help="say the first step and its command line, run nothing")
    s.add_argument("--max-steps", type=int, help="override [run].max_steps")
    s.add_argument("--gate", choices=("human", "auto"), help="override [run].phase_gate")
    s.add_argument("--budget", type=float, help="override [run].budget_usd")
    s.add_argument("--worktree", action=argparse.BooleanOptionalAction, default=None,
                   help="run in a checkout of its own on the branch rite/run-<cycle> (override [run].worktree)")
    s.add_argument("--bash", choices=("sandbox", "open", "off"),
                   help="what a step may run (override [run].bash): sandbox — every command, in a checkout of its "
                        "own, confined by the OS sandbox; open — the same without the sandbox; off — the rules "
                        "`rite permissions` lists")
    s.add_argument("--remember", action="store_true", help="with --bash: write it to rite.toml and commit it")
    s.add_argument("--note", metavar="TEXT", help="record a line in the run's journal instead of running")
    s.add_argument("--kind", default="note", help="with --note: its kind (`dropped` for a finding left out)")
    s.add_argument("--item", help="with --note: the item it is about")
    s.add_argument("--land", action="store_true",
                   help="fast-forward this branch to the run's branch instead of running")
    s.add_argument("--stop", action="store_true",
                   help="stop the run going on this cycle now (the step under way is killed)")
    s.add_argument("--safe", action="store_true",
                   help="with --stop: stop between two steps, then keep what the run left for the next one")
    s.add_argument("--wait", type=float, default=600,
                   help="with --stop --safe: seconds to let the step under way end before it is killed")
    s.add_argument("--log", action="store_true", help="print the journal of past runs instead of running")
    s.add_argument("--tail", type=int, default=30, help="with --log: the last N entries")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("risk", parents=[common],
                       help="the done tasks of a cycle ordered by what makes a review miss (read-only)")
    s.add_argument("name", nargs="?", help="the cycle")
    s.add_argument("--phase", action="append", help="only this phase (repeatable)")
    s.set_defaults(fn=cmd_risk)

    s = sub.add_parser("permissions", parents=[common],
                       help="the tool rules a step of `rite run` is given, generated from the repository")
    s.add_argument("name", nargs="?", help="the cycle")
    s.set_defaults(fn=cmd_permissions)

    s = sub.add_parser("serve", parents=[common],
                       help="read-only board of the cycles in the browser, live (Ctrl+C stops)")
    s.add_argument("--port", type=int, default=None,
                   help="first port to try; taken → the next (default 3000, or the port of the board --restart stops)")
    s.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    s.add_argument("--tries", type=int, default=100, help="how many ports to try from --port (default 100)")
    s.add_argument("--poll", type=float, default=1.0, help="seconds between looks for changes (default 1)")
    s.add_argument("--no-browser", action="store_true", help="only print the URL")
    s.add_argument("--restart", action="store_true", help="stop the boards serving this repository first")
    s.add_argument("--show-activity", action="store_true",
                   help="with a --host others can reach: also serve what a running step runs and says "
                        "(commands and text that may quote the project); always served on this machine")
    s.add_argument("--if-stale", action="store_true",
                   help="a board of this rite already serves this repository: report it and exit; "
                        "one of another (older) rite: restart it")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("board-status", parents=[common],
                       help="the boards serving this repository: pid, URL, rite version, current or stale")
    s.set_defaults(fn=cmd_board_status)

    s = sub.add_parser("batch-plan", parents=[common], help="inventory, conflict matrix and waves for a batch")
    s.add_argument("targets", nargs="*", help="a count (default 2), item IDs, or 'all' (fixes and reviews)")
    s.add_argument("--kind", choices=["task", "fix", "review"], default="task")
    s.add_argument("--phase", help="every remaining task of this phase whose dependencies can be met")
    s.set_defaults(fn=cmd_batch_plan)

    s = sub.add_parser("new-cycle", parents=[common], help="create a cycle folder, views, profile and pitfalls")
    s.add_argument("name")
    s.add_argument("--prefix", required=True)
    s.add_argument("--plan", help="plan file (repo-relative, root-absolute or absolute)")
    s.add_argument("--copy-plan", action="store_true", help="copy an outside plan into [paths].plans_dir")
    s.add_argument("--pitfalls-from", help="start the pitfalls file as a copy of this cycle's (or this file)")
    s.add_argument("--ticket", help="external tracker key the cycle's commits carry, e.g. PROJ-123")
    s.add_argument("--local", action="store_true", help="documents stay out of git: no bookkeeping commits")
    s.add_argument("--commit", action="store_true")
    s.set_defaults(fn=cmd_new_cycle)

    s = sub.add_parser("publish", parents=[common], help="make a local cycle tracked and commit its documents")
    s.add_argument("name")
    s.set_defaults(fn=cmd_publish)

    s = sub.add_parser("archive", parents=[common], help="check a cycle can close; move it to archive_dir")
    s.add_argument("name")
    s.add_argument("--dry-run", action="store_true", help="only report blockers and the bare paths left")
    s.add_argument("--no-commit", action="store_true")
    s.add_argument("--rewrite-bare", action="store_true",
                   help="also rewrite the bare paths, comments and code lines naming the old folder")
    s.set_defaults(fn=cmd_archive)

    s = sub.add_parser("anchors", parents=[common], help="list a document's headings as source_of_truth links")
    s.add_argument("file")
    s.set_defaults(fn=cmd_anchors)

    s = sub.add_parser("phase", parents=[common], help="one phase of a cycle: tasks, commits, fixes, logs")
    s.add_argument("name", nargs="?")
    s.add_argument("--phase", help="the phase to report (default: the last one with a task done)")
    s.set_defaults(fn=cmd_phase)

    s = sub.add_parser("stats", parents=[common], help="numbers for a retro: tasks, fixes, review latency")
    s.add_argument("name")
    s.add_argument("--phase", action="append", help="only these phases (repeat or comma-separate)")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("retro-suggest", parents=[common],
                       help="Keep / Promote / Prune candidates for a retro, with their evidence")
    s.add_argument("name")
    s.add_argument("--previous", help="the cycle before this one (default: the one that finished last before it)")
    s.add_argument("--phase", action="append", help="only the fixes of these phases (repeat or comma-separate)")
    s.set_defaults(fn=cmd_retro_suggest)

    s = sub.add_parser("retro-scope", parents=[common],
                       help="the phases a partial retro covers, whether they are ready, and its file")
    s.add_argument("name")
    s.add_argument("--phase", action="append", help="these phases (repeat or comma-separate)")
    s.add_argument("--since-last", action="store_true",
                   help="every reviewable phase no partial retro covered yet")
    s.set_defaults(fn=cmd_retro_scope)

    s = sub.add_parser("relink", parents=[common], help="rewrite links in cycle files to [paths].link_style")
    s.add_argument("--all", action="store_true")
    s.add_argument("--include-archived", action="store_true", help="also archived cycles")
    s.add_argument("--write", action="store_true", help="write changes (default: dry run)")
    s.set_defaults(fn=cmd_relink)

    s = sub.add_parser("sections", parents=[common],
                       help="propose [sections] from the titles items and profiles already use")
    s.add_argument("--all", action="store_true", help="read every cycle, live and archived")
    s.add_argument("--write", action="store_true", help="merge the keys that matched into rite.toml")
    s.set_defaults(fn=cmd_sections)

    s = sub.add_parser("migrate", parents=[common], help="adopt a legacy backlog in place (run on a branch)")
    s.add_argument("--from", dest="source", required=True,
                   help="frontmatter (Rite <= 0.13: state in frontmatter, moved to JSON), graph "
                        "(hand-drawn dependency graph replaced by the generated one), cycle-order "
                        "(Rite <= 0.26: cycles numbered in seq) or we2002")
    s.add_argument("--write", action="store_true", help="write changes (default: dry run)")
    s.add_argument("--commit", action="store_true", help="--from frontmatter|graph|cycle-order: commit the result")
    s.add_argument("--order", action="append", help="--from cycle-order: every cycle's name, first to last")
    s.set_defaults(fn=cmd_migrate, needs_project=False)

    s = sub.add_parser("tokens", parents=[common],
                       help="where the tokens went: per command, session, day, project or agent, from transcripts")
    s.add_argument("--dir", default=str(Path.home() / ".claude" / "projects"),
                   help="folder of Claude Code transcripts (default: ~/.claude/projects)")
    s.add_argument("--project", "--glob", dest="project",
                   help="only transcripts whose path matches this pattern")
    s.add_argument("--latest", action="store_true",
                   help="only the project folder written last among those matched: one run, not all")
    s.add_argument("--by", choices=("command", "session", "day", "project", "agent"), default="command",
                   help="what a row is (default: command)")
    s.add_argument("--since", help="only invocations from this day on (UTC, YYYY-MM-DD)")
    s.add_argument("--until", help="only invocations up to this day (UTC, inclusive)")
    s.add_argument("--command", action="append", help="only these commands (repeatable)")
    s.add_argument("--top", type=int, default=0, help="also list the N largest tool results")
    s.add_argument("--markdown", help="also write the report to this markdown file")
    s.add_argument("--check", help="baseline JSON to compare against (needs --by command)")
    s.add_argument("--tolerance", type=float, default=15.0, help="percent a metric may grow")
    s.add_argument("--cache-weight", type=float, default=0.1,
                   help="weight of a cache read in effective tokens (a ratio of rates, not a price)")
    s.add_argument("--suggest-limits", action="store_true",
                   help="suggest [limits].inline_triage_max_output_kb from this window's /rite:fix-all runs")
    s.set_defaults(fn=cmd_tokens, needs_project=False)

    s = sub.add_parser("plugin-info", parents=[common],
                       help="the rite running, installed and latest, and its cached versions (no rite.toml)")
    s.add_argument("--plugins-dir", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_plugin_info, needs_project=False)

    s = sub.add_parser("clear-cache", parents=[common],
                       help="delete cached rite versions neither running nor installed (no rite.toml)")
    s.add_argument("--dry-run", action="store_true", help="list what would be deleted, delete nothing")
    s.add_argument("--plugins-dir", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_clear_cache, needs_project=False)

    s = sub.add_parser("guard", parents=[common], help="is this path read-only or generated?")
    s.add_argument("path")
    s.set_defaults(fn=cmd_guard)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        if getattr(args, "needs_project", True) is False:
            return args.fn(args)
        project = _project(args)
        return args.fn(project, args)
    except config.NoConfig as exc:
        print(f"rite: {exc}", file=sys.stderr)
        return EXIT_NO_CONFIG
    except (config.ConfigError, RiteError, GitError, ValueError) as exc:
        print(f"rite: {exc}", file=sys.stderr)
        return EXIT_FAIL
