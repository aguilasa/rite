"""`rite run` — drive a cycle: execute, review and fix, phase by phase, one fresh session per step.

The commands stay what they are: each does one kind of work and stops. This is the hand that used to
be a person's — it reads the state, picks the next command, runs it in a headless session of its own
(`claude -p`), and checks what the step left before the next one. It stops where a person is needed: a
phase finished (`[run].phase_gate`), decisions queued and nothing else to pick, or anything that looks
wrong — the bookkeeping inconsistent, a step that changed nothing, a guarded path written, a limit hit.

Nothing here judges work. Judging is the review's; the driver only orders steps and counts.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import check as checkmod, compose, decisions, live as livemod, gitutil, guard, ops, phase as phasemod, selection, state
from .config import OPEN_FIX_STATUSES
from .model import Cycle, Project, RiteError, display
from . import markdown as mdmod
from .stats import items_in

RULES = Path(__file__).with_name("run_rules.md")
# what a stop means for the caller: these end a run that went well, the others one that did not
CLEAN_STOPS = ("done", "gate", "decisions", "phase-done", "dry-run", "stopped")
KEEP_TRYING = "Keep trying"


# --- where the run keeps its own files -----------------------------------------------
def run_dir(project: Project) -> Path:
    """A folder git never tracks: inside the repository's git folder, or the temp folder for a
    workspace. The journal and the run lock are a run's own, not the cycle's record."""
    if gitutil.is_repo(project.root):
        # the common folder: a run in a worktree and `--log` in the main checkout read the same journal
        git_dir = gitutil.run(project.root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        return Path(git_dir) / "rite"
    digest = hashlib.sha1(str(project.root).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"rite-run-{digest}"


def journal_path(project: Project, cycle: Cycle) -> Path:
    return run_dir(project) / f"run-{cycle.name}.jsonl"


def read_journal(project: Project, cycle: Cycle) -> list[dict]:
    try:
        lines = journal_path(project, cycle).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        with contextlib.suppress(json.JSONDecodeError):
            out.append(json.loads(line))
    return out


def _log(project: Project, cycle: Cycle, run_id: str, event: str, **data) -> dict:
    entry = {"at": ops.now(), "run": run_id, "event": event, **data}
    path = journal_path(project, cycle)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    return entry


def weak_criteria(project: Project, cycle: Cycle) -> dict[str, list[str]]:
    """Per task, the criteria `rite control` found green before the work, as the runs recorded them."""
    return {str(e.get("id")): list(e["weak"]) for e in read_journal(project, cycle)
            if e.get("event") == "control" and e.get("weak")}


def note(project: Project, cycle: Cycle, text: str, *, kind: str = "note", item: str | None = None) -> dict:
    """What a step wants a person to read later and the state has no place for: a finding it dropped
    for lack of evidence, an assumption. Kept in the journal, shown when the run stops."""
    text = " ".join(text.split())
    if not text:
        raise RiteError("a note needs its text")
    return _log(project, cycle, os.environ.get("RITE_RUN_ID", "-"), "note", kind=kind, item=item, text=text)


def notes(project: Project, cycle: Cycle, kind: str | None = None) -> list[dict]:
    return [e for e in read_journal(project, cycle)
            if e.get("event") == "note" and (kind is None or e.get("kind") == kind)]


class RunBusy(RiteError):
    """Another `rite run` holds the cycle."""


@contextlib.contextmanager
def run_lock(project: Project, cycle: Cycle):
    """One driver per cycle. Two would pick the same item and commit over each other."""
    lock = run_dir(project) / f"run-{cycle.name}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            break
        except FileExistsError:
            if state._clear_stale(lock):
                continue
            raise RunBusy(f"cycle {cycle.name} is already being driven by `rite run` "
                            f"(pid {state._owner(lock) or '?'}); if none is running, delete {lock}")
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(lock)


# --- a checkout of its own -------------------------------------------------------------
def run_root(project: Project, name: str) -> Path | None:
    """The checkout the cycle's last run worked in, when that is not this one and still exists."""
    try:
        path = run_dir(project) / f"run-{name}.jsonl"
        starts = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                  if '"event": "start"' in line]
    except (OSError, ValueError, RiteError):
        return None
    start = starts[-1] if starts else {}
    root = Path(str(start.get("root"))) if start.get("worktree") and start.get("root") else None
    if not root or not (root / "rite.toml").is_file():
        return None
    with contextlib.suppress(OSError):
        if root.resolve() == project.root.resolve():
            return None
    return root


def run_checkout(project: Project, cycle: Cycle) -> tuple[Project, Cycle] | None:
    """The run's own checkout of the cycle, read as a project of its own; None without one."""
    from . import config as configmod
    root = run_root(project, cycle.name) if not cycle.archived else None
    if root is None:
        return None
    try:
        inside = Project(configmod.load(root))
        return inside, inside.resolve_cycle(cycle.name)
    except (RiteError, OSError, configmod.ConfigError):
        return None


def branch_name(cycle: Cycle) -> str:
    return f"rite/run-{cycle.name}"


def _toplevel(root: Path) -> Path:
    return Path(gitutil.run(root, "rev-parse", "--show-toplevel").strip()).resolve()


def worktree_path(project: Project, cycle: Cycle) -> Path:
    top = _toplevel(project.root)
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "rite" / "worktrees"
    return base / f"{top.name}-{hashlib.sha1(str(top).encode('utf-8')).hexdigest()[:10]}" / cycle.name


def _ahead(top: Path, branch: str) -> int:
    return int(gitutil.run(top, "rev-list", "--count", f"HEAD..{branch}", check=False).strip() or 0)


def _checkouts(project: Project, cycle: Cycle) -> list[tuple[str, Path, Path]]:
    """(name, repository, where its run checkout goes): the root's own, then each of `[repos]`."""
    base = worktree_path(project, cycle)
    out = [("", _toplevel(project.root), base)] if gitutil.is_repo(project.root) else []
    for name, repo in project.repo_map.items():
        if gitutil.is_repo(repo):
            out.append((name, _toplevel(repo), base.with_name(f"{base.name}--{name}")))
    return out


def worktree_info(project: Project, cycle: Cycle) -> dict | None:
    """The run's branch, where it is checked out and how many commits it has that HEAD lacks."""
    branch = branch_name(cycle)
    try:
        found = [(name, top, path) for name, top, path in _checkouts(project, cycle)
                 if gitutil.resolve(top, f"refs/heads/{branch}")]
    except (gitutil.GitError, OSError):
        return None
    if not found:
        return None
    return {"branch": branch, "path": str(found[0][2]), "ahead": sum(_ahead(top, branch) for _, top, _ in found),
            "repos": {name or ".": {"path": str(path), "ahead": _ahead(top, branch)} for name, top, path in found},
            "land": f"rite run {cycle.name} --land"}


def _checkout(top: Path, branch: str, path: Path, cycle: Cycle) -> None:
    """One repository's run checkout, made or caught up — by fast-forward, or refused."""
    dirty = gitutil.run(top, "status", "--porcelain").splitlines()
    if dirty:
        raise RiteError(f"{len(dirty)} uncommitted path(s) in {top} ({dirty[0][3:]}…): the run's checkout starts "
                        "from HEAD and would not have them — commit or stash first")
    head = gitutil.resolve(top, "HEAD")
    if not (path / ".git").exists():
        gitutil.run(top, "worktree", "prune")
        path.parent.mkdir(parents=True, exist_ok=True)
        if gitutil.resolve(top, f"refs/heads/{branch}"):
            gitutil.run(top, "worktree", "add", "--quiet", str(path), branch)
        else:
            gitutil.run(top, "worktree", "add", "--quiet", "-b", branch, str(path), "HEAD")
    on = gitutil.run(path, "branch", "--show-current").strip()
    if on != branch:
        raise RiteError(f"{path} is on {on or 'no branch'}, not {branch}: remove it (git worktree remove) and run again")
    left = gitutil.run(path, "status", "--porcelain").splitlines()
    if left:
        raise RiteError(f"the run's checkout {path} has {len(left)} uncommitted path(s) ({left[0][3:]}…) from a "
                        f"step that stopped: `rite run {cycle.name} --stop --safe` keeps the work of the items in "
                        "progress and lists the rest; or look at them there, then commit or discard")
    mine = gitutil.resolve(path, "HEAD")
    if mine != head and not gitutil.is_ancestor(top, head, mine):
        if not gitutil.is_ancestor(top, mine, head):
            raise RiteError(f"{branch} and HEAD of {top} both moved: land the run first "
                            f"(rite run {cycle.name} --land), or merge them by hand")
        gitutil.run(path, "merge", "--quiet", "--ff-only", head)


def prepare_worktree(project: Project, cycle: Cycle) -> tuple[Project, Cycle]:
    """A checkout of the run's own, on the branch `rite/run-<cycle>`: the steps commit there, and the
    user's working tree and branch are not touched until they land it (`rite run --land`).

    The two only ever move by fast-forward: the run's branch catches up with HEAD when the user
    committed since (a decision answered), and refuses to start when both moved. With `[repos]`, each
    named repository gets a checkout of its own beside the root's, and the steps are told where they
    are through `RITE_REPOS`, which overrides the paths `rite.toml` gives."""
    from . import config as configmod
    if project.workspace:
        raise RiteError("[run].worktree needs rite.toml inside a git repository: a workspace has none to "
                        "branch — run without it")
    if cycle.local:
        raise RiteError(f"cycle {cycle.name} is local (not tracked): a worktree would not hold it")
    branch, moved = branch_name(cycle), {}
    for name, top, path in _checkouts(project, cycle):
        _checkout(top, branch, path, cycle)
        if name:  # where [repos].<name> points inside its own repository, kept
            moved[name] = str(path / project.repo_map[name].resolve().relative_to(top))
    if moved:
        os.environ[configmod.REPOS_ENV] = json.dumps(moved)
    top = _toplevel(project.root)
    inside = Project(configmod.load(worktree_path(project, cycle) / project.root.resolve().relative_to(top)))
    return inside, inside.resolve_cycle(cycle.name)


def land(project: Project, cycle: Cycle) -> dict:
    """Bring the run's commits to the branch checked out here — by fast-forward, or not at all. With
    `[repos]`, every repository is checked first: none moves unless all can."""
    branch = branch_name(cycle)
    found = [(name, top) for name, top, _ in _checkouts(project, cycle)
             if gitutil.resolve(top, f"refs/heads/{branch}")]
    if not found:
        raise RiteError(f"no branch {branch}: cycle {cycle.name} was not run in a worktree")
    for _, top in found:
        if _ahead(top, branch) and not gitutil.is_ancestor(top, gitutil.resolve(top, "HEAD"),
                                                           gitutil.resolve(top, branch)):
            raise RiteError(f"HEAD of {top} has commits {branch} lacks: not a fast-forward — merge it by hand")
    landed = {}
    for name, top in found:
        landed[name or "."] = _ahead(top, branch)
        if landed[name or "."]:
            gitutil.run(top, "merge", "--quiet", "--ff-only", branch)
    return {"cycle": cycle.name, "branch": branch, "landed": sum(landed.values()), "repos": landed,
            "head": gitutil.resolve(_toplevel(project.root), "HEAD")}


# --- answering the decisions a run queued -----------------------------------------------
class NotADecision(RiteError, LookupError):
    """The id names no decision of the cycle, here or in the run's checkout."""


def queued_path(project: Project, cycle: Cycle) -> Path:
    """Answers given while a step runs, kept where both checkouts read: the common git folder."""
    return run_dir(project) / f"answers-{cycle.name}.json"


def queued(project: Project, cycle: Cycle) -> dict[str, dict]:
    try:
        data = state.read(queued_path(project, cycle))
    except (FileNotFoundError, state.StateError):
        return {}
    return {str(a.get("id")): a for a in data.get("answers") or [] if isinstance(a, dict)}


def _sources(project: Project, cycle: Cycle) -> tuple[list[dict], tuple[Project, Cycle, list[dict]] | None, bool]:
    """This checkout's decisions, the run checkout's (project, cycle, decisions), and whether the run's
    copy wins: its branch has commits this one lacks, so an answer here would split the two."""
    here = decisions.load(cycle)
    found = run_checkout(project, cycle)
    if not found:
        return here, None, False
    inside, there = found
    try:
        theirs = decisions.load(there)
    except RiteError:
        return here, None, False
    info = None
    with contextlib.suppress(Exception):
        info = worktree_info(project, cycle)
    ahead = bool(info and (info.get("repos") or {}).get(".", {}).get("ahead"))
    return here, (inside, there, theirs), ahead


def decisions_view(project: Project, cycle: Cycle, *, include_answered: bool = False) -> list[dict]:
    """The decisions waiting for the user wherever they are: this checkout's, and those of the run's
    own checkout (`in_run`), each with the answer `queued` for it while a step runs."""
    here, run, ahead = _sources(project, cycle)
    pending = queued(project, cycle) if run else {}
    mine = {d.get("id"): d for d in here}
    theirs = {d.get("id"): d for d in run[2]} if run else {}
    out = []
    for did in dict.fromkeys([*mine, *theirs]):
        in_run = did in theirs and (ahead or did not in mine)
        d = theirs[did] if in_run else mine[did]
        if d.get("status") != "open" and not include_answered:
            continue
        out.append({**d, "in_run": in_run, "queued": pending.get(did)})
    return out


def answer_decision(project: Project, cycle: Cycle, decision_id: str, *, answer: str, note: str = "",
                    commit: bool = True) -> dict:
    """Answer a decision where it is. One the run queued in its own checkout is answered there, on the
    run's branch (`--land` brings it); while a step runs there, it waits in the queue and the driver
    answers it when the step ends — never under a step's feet."""
    here, run, ahead = _sources(project, cycle)
    in_here = any(d.get("id") == decision_id for d in here)
    theirs = next((d for d in run[2] if d.get("id") == decision_id), None) if run else None
    if in_here and not (theirs and ahead):
        done = decisions.answer(project, cycle, decision_id, answer=answer, note=note, commit=commit)
        return {**done, "where": "here", "queued": False}
    if theirs is None:
        raise NotADecision(f"{decision_id} is not a decision of cycle {cycle.name}")
    inside, there, _ = run
    answer, note = " ".join(answer.split()), note.strip()
    if not answer:
        raise RiteError("an answer needs --answer: one of the options, or the user's own words")
    if theirs.get("status") != "open":
        raise RiteError(f"{decision_id} is already answered: {theirs.get('answer')!r}")
    land = f"rite run {cycle.name} --land"
    try:
        with run_lock(project, cycle):
            apply_queued(inside, there, "-")
            there = inside.load_cycle(there.path, archived=there.archived)
            done = decisions.answer(inside, there, decision_id, answer=answer, note=note, commit=commit)
            return {**done, "where": "run", "queued": False, "land": land}
    except RunBusy:
        pass

    def change(data: dict) -> None:
        for a in data.get("answers") or []:
            if a.get("id") == decision_id:
                raise RiteError(f"{decision_id} is already answered (queued: {a.get('answer')!r}): "
                                "it is applied when the step under way ends")
        data.setdefault("answers", []).append({"id": decision_id, "answer": answer, "note": note or None,
                                               "at": ops.now()})
    try:
        state.edit(queued_path(project, cycle), change, {"schema": state.SCHEMA, "cycle": cycle.name, "answers": []})
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    return {"id": decision_id, "item": theirs.get("item"), "answer": answer, "note": note or None,
            "cycle": cycle.name, "unblocked": None, "commit": None, "where": "run", "queued": True, "land": land}


def apply_queued(project: Project, cycle: Cycle, run_id: str, say=None) -> list[dict]:
    """Answer, in the run's checkout, what the user answered while a step ran; each leaves the queue
    once it is recorded. One no longer open there is dropped, and the journal says why."""
    path = queued_path(project, cycle)
    out: list[dict] = []
    for entry in list(queued(project, cycle).values()):
        cycle = project.load_cycle(cycle.path, archived=cycle.archived)
        try:
            done = decisions.answer(project, cycle, str(entry.get("id")), answer=str(entry.get("answer") or ""),
                                    note=str(entry.get("note") or ""))
        except RiteError as exc:
            _log(project, cycle, run_id, "answered", id=entry.get("id"), answer=entry.get("answer"),
                 queued_at=entry.get("at"), skipped=str(exc))
        else:
            out.append(done)
            _log(project, cycle, run_id, "answered", id=done["id"], answer=done["answer"],
                 queued_at=entry.get("at"), unblocked=done.get("unblocked"), commit=done.get("commit"))
            if say:
                say(f"  answered {done['id']}: {done['answer']} (given while the step ran)")

        def drop(data: dict, did=entry.get("id")) -> None:
            data["answers"] = [a for a in data.get("answers") or [] if a.get("id") != did]
        with contextlib.suppress(state.StateError, FileNotFoundError):
            state.edit(path, drop)
    return out


# --- stopping a run, and keeping what a cut step left ---------------------------------
def stop_flag(project: Project, cycle: Cycle) -> Path:
    """Asks the driver to stop between two steps: it looks before each one."""
    return run_dir(project) / f"run-{cycle.name}.stop"


def _last_run(project: Project, cycle: Cycle) -> list[dict]:
    entries = read_journal(project, cycle)
    starts = [i for i, e in enumerate(entries) if e.get("event") == "start"]
    return entries[starts[-1]:] if starts else []


def _driver(project: Project, cycle: Cycle) -> int | None:
    """The pid of the driver holding the cycle, when it is alive."""
    lock = run_dir(project) / f"run-{cycle.name}.lock"
    pid = state._owner(lock) if lock.exists() else None
    return pid if pid and (os.name != "posix" or state._alive(pid)) else None


def _dirty(root: Path) -> list[str]:
    return [line[3:].split(" -> ")[-1].strip('"') for line in
            gitutil.run(root, "status", "--porcelain", "--untracked-files=all", check=False).splitlines() if line.strip()]


def cut_short(project: Project, cycle: Cycle) -> list[str]:
    """What the last run left uncommitted when it ended during a step (killed, interrupted, stopped by
    force): its work would be lost, or caught by the audit of the next step after it was paid for."""
    last = _last_run(project, cycle)
    if not last or _driver(project, cycle):
        return []
    stop = next((e for e in reversed(last) if e.get("event") == "stop"), None)
    cut = stop is None or stop.get("reason") == "interrupted" or stop.get("reason") == "stopped" and stop.get("forced")
    if not cut:
        return []
    return [f"{display(project.root, r) or '.'}: {p}" for r in _repos(project) for p in _dirty(r)]


def _wait_gone(project: Project, cycle: Cycle, pid: int, seconds: float) -> bool:
    """Until the driver let go of the cycle: its lock gone (it removes it on the way out) or it died."""
    lock = run_dir(project) / f"run-{cycle.name}.lock"

    def gone() -> bool:
        return not lock.exists() or state._owner(lock) != pid or not state._alive(pid)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if gone():
            return True
        time.sleep(0.2)
    return gone()


def _kill(project: Project, cycle: Cycle, pid: int) -> str:
    """SIGTERM: the driver kills its step and writes its stop. Past 15 s, SIGKILL it and the step's group."""
    import signal
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGTERM)
    if _wait_gone(project, cycle, pid, 15):
        return "term"
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)
    step = next((e.get("pid") for e in reversed(_last_run(project, cycle)) if e.get("event") == "step-pid"), None)
    if step and os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(int(step), signal.SIGKILL)
    _wait_gone(project, cycle, pid, 5)
    with contextlib.suppress(Exception):  # noqa: BLE001
        state._clear_stale(run_dir(project) / f"run-{cycle.name}.lock")
    return "kill"


def stop_run(project: Project, cycle: Cycle, *, safe: bool = False, wait: float = 600, say=None) -> dict:
    """Stop the run of a cycle. Plain: now — the driver kills its step and writes its stop, or is killed
    with it. ``safe``: between two steps; a step that outlasts ``wait`` seconds is cut, and what the run
    left is kept for the next one (`salvage`)."""
    say = say or (lambda line: None)
    pid = _driver(project, cycle)
    how = "already"
    if pid and safe:
        flag = stop_flag(project, cycle)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text(ops.now(), encoding="utf-8")
        say(f"asked the run (pid {pid}) to stop when the step under way ends (at most {int(wait)}s)")
        how = "flag" if _wait_gone(project, cycle, pid, wait) else _kill(project, cycle, pid)
        flag.unlink(missing_ok=True)
    elif pid:
        how = _kill(project, cycle, pid)
    elif not safe:
        raise RiteError(f"no run of {cycle.name} is going")
    last = _last_run(project, cycle)
    if last and not any(e.get("event") == "stop" for e in last):  # killed before it could say so
        _log(project, cycle, str(last[0].get("run") or "-"), "stop", reason="stopped", forced=True,
             detail=f"killed by `rite run {cycle.name} --stop`", steps=sum(e.get("event") == "step" for e in last))
    elif how in ("term", "kill") and last:
        _log(project, cycle, str(last[0].get("run") or "-"), "note", kind="stopped",
             text=f"stopped by `rite run {cycle.name} --stop`" + (" --safe after the wait" if safe else ""))
    out = {"cycle": cycle.name, "stopped": how, "pid": pid}
    if safe:
        out |= salvage(project, cycle)
    else:
        found = run_checkout(project, cycle)
        where, there = found if found else (project, cycle)
        out |= {"left": [f"{display(where.root, r) or '.'}: {p}" for r in _repos(where) for p in _dirty(r)],
                "in_progress": [i.id for i in there.items if i.status == "in-progress"]}
        out["next"] = (f"rite run {cycle.name} --stop --safe" if out["left"] else f"/rite:run {cycle.name}")
    return out


def salvage(project: Project, cycle: Cycle) -> dict:
    """Keep what a run cut during a step left, so the next run goes on from it. In the run's checkout
    when it had one. The cycle's own files are committed as bookkeeping; a file an item in progress
    declares, as that item's work in progress (`wip`, with its `Refs:`), its log saying so; anything
    else is only listed — salvage never discards."""
    found = run_checkout(project, cycle)
    where, there = found if found else (project, cycle)
    last = _last_run(project, cycle)
    run_id = str(last[0].get("run") or "-") if last else "-"
    step_n = max([int(e.get("n") or 0) for e in last if e.get("event") in ("step-start", "step")] or [0])
    apply_queued(where, there, run_id)
    there = where.load_cycle(there.path, archived=there.archived)
    working = [i for i in there.items if i.status == "in-progress"]
    cycle_dir = there.path.resolve()
    kept, unknown, state_files = [], [], []
    for root in _repos(where):
        claimed: dict[str, list[str]] = {}
        for rel in _dirty(root):
            path = (root / rel).resolve()
            if path == cycle_dir or cycle_dir in path.parents:
                state_files.append(path)
                continue
            owner = None
            for item in working:
                try:
                    if where.git_root(item).resolve() != root:
                        continue
                except RiteError:
                    continue
                if not ops._outside_declared(ops._declared_files(item), [("M", rel)], set()):
                    owner = item
                    break
            if owner:
                claimed.setdefault(owner.id, []).append(rel)
            else:
                unknown.append(f"{display(where.root, root) or '.'}: {rel}")
        for item_id, paths in claimed.items():
            item = there.by_id()[item_id]
            subject = f"wip: {item.title} (cut in step {step_n} of run {run_id})"
            msg = ops.compose_message(ops.commit_refs(where, there, item), subject)
            sha = gitutil.commit_paths(root, [root / p for p in paths], msg)
            kept.append({"item": item_id, "sha": sha, "paths": paths, "repo": display(where.root, root) or "."})
    state_commit = None
    if state_files and not there.local and gitutil.is_repo(where.root):
        state_commit = gitutil.commit_paths(where.root, state_files,
                                            ops.bookkeeping_message(where, "salvage", there.name, cycle=there))
    for k in kept:
        there = where.load_cycle(there.path, archived=there.archived)
        item = there.by_id()[k["item"]]
        ops.note_interrupted(where, there, item, sha=k["sha"], step=step_n, run_id=run_id)
    if kept or state_commit or unknown:
        _log(project, cycle, run_id, "salvage", kept=kept, state_commit=state_commit, unknown=unknown)
    there = where.load_cycle(there.path, archived=there.archived)
    info = worktree_info(project, cycle) if found else None
    clean = not unknown
    return {"kept": kept, "state_commit": state_commit, "unknown": unknown,
            "in_progress": [i.id for i in there.items if i.status == "in-progress"], "clean": clean,
            "land": info.get("land") if info and info.get("ahead") else None,
            "next": f"/rite:run {cycle.name}" if clean else "decide what to do with the files in `unknown`"}


# --- the policy ------------------------------------------------------------------------
def _step(command: str, args: list[str], why: str, phase: str | None = None, recheck: bool = False) -> dict:
    return {"kind": "step", "command": command, "args": args, "phase": phase, "why": why, "recheck": recheck,
            "prompt": f"/rite:{command} {' '.join(args)}".strip()}


def _stop(reason: str, detail: str, **data) -> dict:
    return {"kind": "stop", "reason": reason, "detail": detail, **data}


def review_file(cycle: Cycle, phase: str) -> Path:
    return cycle.path / f"phase-{phase}-review.md"


def next_step(cycle: Cycle, *, gate: str = "human", acked=(), tried=(), only_phase: str | None = None) -> dict:
    """What a person reading `rite status` would run next, with the phase as the unit: its tasks, then
    their reviews, then the fixes those opened, until nothing is left, then the phase as a whole.

    ``acked``: phases whose gate the user already passed. ``tried``: blocked items this run already
    re-checked — a second look would find what the first did.
    """
    index = cycle.by_id()
    asked_open = decisions.open_of(cycle)
    waiting_on_user = {str(d.get("item")) for d in asked_open if d.get("blocks")}
    # a fix a step blocked on a decision asked earlier names it in its exit test: until the user
    # answers, that test fails, and a session to re-run it would be paid to say so
    open_ids = {str(d.get("id")) for d in asked_open}
    for f in cycle.fixes:
        named = re.search(r"\bdecision\s+check\s+(\S+)", str(f.fields.get("unblocked_by") or ""))
        if f.status == "blocked" and named and named.group(1) in open_ids:
            waiting_on_user.add(f.id)
    stuck: list[str] = []
    known = phasemod.phases(cycle)
    if only_phase is not None and only_phase not in known:
        raise RiteError(f"cycle {cycle.name} has no phase {only_phase!r}; phases: {', '.join(known) or 'none'}")
    for ph in known:
        if only_phase is not None and ph != only_phase:
            continue
        tasks, fixes = items_in(cycle, [ph])
        runnable = [t for t in tasks if t.status in ("pending", "in-progress")
                    and not selection.unmet_deps(t, index)]
        unreviewed = [t for t in tasks if t.status == "done" and t.fields.get("reviewed_on") == "pending"]
        open_fixes = [f for f in fixes if f.status in OPEN_FIX_STATUSES]
        pickable = [f for f in open_fixes if f.status != "blocked" and not selection.unmet_deps(f, index)]
        finished = all(t.status in ("done", "skipped") for t in tasks) and not open_fixes
        if any(f.fields.get("severity") in ("critical", "high") for f in pickable):
            return _step("fix-all", [cycle.name], "critical/high fixes are open: fixed before more is built", ph)
        if runnable:
            return _step("execute-phase", [cycle.name, ph], f"{len(runnable)} task(s) of phase {ph} can run", ph)
        if unreviewed:
            return _step("review-all", [cycle.name], f"{len(unreviewed)} task(s) of phase {ph} await review", ph)
        if pickable:
            return _step("fix-all", [cycle.name], f"{len(pickable)} fix(es) of phase {ph} are open", ph)
        if finished and not review_file(cycle, ph).is_file():
            return _step("review-phase", [cycle.name, ph], f"phase {ph} is finished and not reviewed as a whole", ph)
        if finished:
            if only_phase is not None:
                return _stop("phase-done", f"phase {ph} is finished and reviewed", phase=ph)
            if gate == "human" and ph not in acked and ph != known[-1]:
                return _stop("gate", f"phase {ph} is finished and reviewed: look at it, then run again", phase=ph)
            continue
        # not finished and nothing a command can pick: blocked on something
        for t in tasks:
            if t.status == "blocked" and t.id not in waiting_on_user and t.id not in tried:
                return _step("execute", [cycle.name, t.id], f"{t.id} is blocked: re-check its recorded cause", ph,
                             recheck=True)
        if any(f.status == "blocked" and f.id not in waiting_on_user and f.id not in tried for f in open_fixes):
            return _step("fix-all", [cycle.name], f"blocked fixes of phase {ph}: re-run their exit tests", ph,
                         recheck=True)
        stuck.append(ph)
    rootless = [f for f in cycle.fixes if f.status in OPEN_FIX_STATUSES and f.status != "blocked"
                and selection.root_of(f, index)[0] is None and not selection.unmet_deps(f, index)]
    if rootless and only_phase is None:
        return _step("fix-all", [cycle.name], f"{len(rootless)} fix(es) with no root task are open")
    if stuck:
        asked = [d["id"] for d in decisions.open_of(cycle)]
        if asked:
            return _stop("decisions", f"{len(asked)} decision(s) wait for the user ({', '.join(asked)}): "
                         "/rite:decide, then run again", decisions=asked, phases=stuck)
        return _stop("blocked", f"phase(s) {', '.join(stuck)} wait on blocked items nothing here can unblock",
                     phases=stuck)
    if not cycle.tasks:
        return _stop("blocked", "the cycle has no tasks: /rite:plan-to-tasks")
    return _stop("done", "every phase is finished and reviewed: /rite:close-cycle " + cycle.name)


def _chain(fix, index: dict) -> str:
    """The repairs a fix stands on, oldest first, each with the commit that closed it: what was tried."""
    seen, out = set(), []
    origin = str(fix.fields.get("origin") or "")
    while origin in index and index[origin].kind == "fix" and origin not in seen:
        seen.add(origin)
        out.append(f"{origin} ({str(index[origin].fields.get('done_commit') or index[origin].status)[:7]})")
        origin = str(index[origin].fields.get("origin") or "")
    return ", ".join(reversed(out)) or "none"


def _limit_rounds(project: Project, cycle: Cycle, limit: int, minor_limit: int = 0) -> list[dict]:
    """Fixes on fixes past the limit stop being retried: each open one is handed to the user. A repair
    that needs a fourth repair is not converging, and a fifth try costs what the first four did."""
    if limit <= 0:
        limit = 10 ** 6
    index = cycle.by_id()
    asked = decisions.load(cycle)
    made = []
    for f in cycle.fixes:
        if f.status == "blocked" or f.status not in OPEN_FIX_STATUSES:
            continue
        root, depth = selection.root_of(f, index)
        minor = f.fields.get("severity") in ("medium", "low")
        allowed = min(limit, minor_limit) if minor and minor_limit > 0 else limit
        if root is None or depth <= allowed:
            continue
        if any(d.get("item") == f.id and d.get("kind") == "rounds" for d in asked):
            continue  # asked already: the answer stands, whatever it was
        made.append(decisions.new(
            project, cycle, item_id=f.id, block=True, kind="rounds", source="rite run",
            question=f"{f.id} is repair number {depth} on {root.id} and its repairs keep needing repair. Go on?",
            options=[KEEP_TRYING, "Defer the fix", "I will fix it by hand"],
            context=f"{depth} fixes deep ({f.fields.get('severity')}); earlier: {_chain(f, index)}; "
                    f"[run].max_fix_rounds = {limit}, max_minor_rounds = {minor_limit}"))
        cycle = project.load_cycle(cycle.path, archived=cycle.archived)
    return made


# --- one step --------------------------------------------------------------------------
def fingerprint(project: Project, cycle: Cycle) -> str:
    """What a step must change to have done anything: the state, the queue, the phase reviews, HEAD."""
    h = hashlib.sha1()
    files = [cycle.progress_state_path, cycle.fixes_state_path, decisions.path_of(cycle),
             *sorted(cycle.path.glob("phase-*-review.md"))]
    for path in files:
        with contextlib.suppress(FileNotFoundError):
            h.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    for root in _repos(project):
        h.update((gitutil.resolve(root, "HEAD") or "").encode("ascii"))
    return h.hexdigest()


def _repos(project: Project) -> list[Path]:
    """Every git repository a step may commit in: the root's, and the ones `[repos]` names."""
    roots = [project.root, *project.repo_map.values()]
    return [r for r in dict.fromkeys(Path(p).resolve() for p in roots) if gitutil.is_repo(r)]


GIT_ALLOWED = ("status", "diff", "log", "show", "add", "commit", "rev-parse", "ls-files", "stash", "branch --show-current",
               "merge-base", "cat-file", "archive", "check-ignore", "blame", "grep")


READ_ONLY = ("echo", "head", "tail", "grep", "cat", "ls", "wc", "cd", "pwd", "test", "true", "sort", "uniq", "diff")


_PROGRAM = re.compile(r"(?:\.{1,2}/|~/|/)?[A-Za-z0-9_][\w.+\-]*(?:/[\w.+\-]+)*")


def _is_command(span: str) -> bool:
    """Whether a code span of a bullet reads as a command line: a program and at least one argument.
    A bullet's first span is as often a setting (`[Graphics] RacingLine=off`) or an expected output
    with a placeholder (`require … >0`), and a rule for those allows nothing and hides the real ones."""
    words = span.split()
    return len(words) > 1 and bool(_PROGRAM.fullmatch(words[0])) and "…" not in span and "=" not in words[0]


def allow_list(project: Project, cycle: Cycle | None = None) -> list[str]:
    """The Bash a step needs, from what the repository itself declares: Rite's own CLI, the git a cycle
    uses (nothing that rewrites, discards or sends), the gates, and the `$ ` commands written in the
    open items. A headless session has nobody to approve a command: what is not here is denied."""
    cli = ops.PLUGIN_ROOT / "bin" / "rite"
    rules = [f'Bash(sh "{cli}":*)', f"Bash(sh {cli}:*)", f'Bash("{cli}":*)', f"Bash({cli}:*)",
             f"Bash(python {cli}.py:*)", "Bash(rite:*)"]
    rules += [f"Bash(git {sub}:*)" for sub in GIT_ALLOWED]
    rules += [f"Bash({tool}:*)" for tool in READ_ONLY]  # what a command line is piped through
    commands = [str(g) for g in project.cfg["gates"]["global"] if isinstance(g, str)]
    # a generator is run to change its output, and its check to prove it did: the check is a command;
    # `<generator> --check` (or `--verify`) names the generator's own command line too
    for gen in project.cfg["guards"]["generated"]:
        check = str(gen.get("check") or "").strip()
        if check:
            commands.append(check)
            base = re.sub(r"\s+--(?:check|verify)\s*$", "", check)
            if base != check:
                commands.append(base)
    for item in (cycle.items if cycle else []):
        if item.status in ("done", "skipped", "stale", "deferred"):
            continue
        with contextlib.suppress(OSError):
            text = item.path.read_text(encoding="utf-8", errors="replace")
            commands += compose._shell_lines(text)[0]
            # a criterion or a verification written as a bullet names its command in its first code span
            commands += [span.group(1) for line in text.splitlines() if compose.BULLET.match(line)
                         for span in [compose.CODE_SPAN.search(line)] if span and _is_command(span.group(1))]
    for command in dict.fromkeys(c.strip() for c in commands):
        if command and "\n" not in command:
            rules += [f"Bash({command})", f"Bash({command}:*)"]
    return list(dict.fromkeys(rules))


def _step_kind(step: dict) -> str:
    return {"execute": "execute", "execute-phase": "execute", "execute-batch": "execute",
            "review-all": "review", "review": "review", "review-phase": "review"}.get(step["command"], "fix")


def step_model(step: dict, cfg: dict, cycle: Cycle | None = None) -> str:
    """The model a step is given; empty when the session's own default is used."""
    kind = _step_kind(step)
    model = str(cfg.get(f"model_{kind}") or cfg["model"] or "")
    if kind == "fix" and cfg["model_escalate"] and cycle is not None:
        index = cycle.by_id()  # a repair of a repair: the first try's model already failed at it
        if any(f.status in ("pending", "in-progress") and selection.root_of(f, index)[1] >= 2 for f in cycle.fixes):
            model = str(cfg["model_escalate"])
    return model


# The Claude Code `rite run` was last proven with end to end: a step reads its `stream-json` and sets
# CLAUDE_CODE_DISABLE_BACKGROUND_TASKS, both Claude Code's own; another version may change either.
TESTED_CLAUDE = (2, 1, 336)


def claude_version(cfg: dict) -> str | None:
    """`claude --version`, as `x.y.z`; None when it cannot be read."""
    try:
        out = subprocess.run([str(cfg["claude"]), "--version"], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", out)
    return found.group(0) if found else None


def version_warning(version: str | None) -> str | None:
    """A line to say when the Claude Code that runs the steps is not the one `rite run` was proven with."""
    tested = ".".join(map(str, TESTED_CLAUDE))
    if version is None:
        return f"could not read `claude --version`; rite run was tested with Claude Code {tested}"
    got = tuple(int(x) for x in version.split("."))
    if got[:2] != TESTED_CLAUDE[:2] or got < TESTED_CLAUDE:
        return (f"Claude Code {version} runs the steps; rite run was tested with {tested}. Watch the first "
                "step: a change in its output format or in background subagents shows there")
    return None


# Denied to every step, whatever it is allowed: a deny rule wins over an allow rule, in each part of a
# compound command. Text rules, not a boundary (`sh -c` passes them): the accident they stop is common.
DENIED = ("git push", "git reset --hard", "git clean", "git checkout --", "git restore", "git branch -D",
          "git worktree remove", "git filter-branch", "git update-ref -d", "git reflog expire", "git gc --prune",
          "sudo", "doas", "rm -rf /", "rm -rf ~", "rm -rf $HOME", "chmod -R", "chown -R", "mkfs", "dd")


def denied_rules(cfg: dict) -> list[str]:
    return list(dict.fromkeys([*(f"Bash({c}:*)" for c in DENIED), *map(str, cfg.get("denied_tools") or [])]))


def bash_mode(cfg: dict, worktree: bool | None = None) -> tuple[str, bool]:
    """(what a step may run, whether the user said so). `bash` empty is undecided: a run in a checkout of
    its own keeps what `worktree_bash` gave before `bash` existed, any other runs the generated rules."""
    mode = str(cfg.get("bash") or "")
    if mode:
        return mode, True
    on = cfg["worktree"] if worktree is None else worktree
    if on:
        return ("open" if cfg["worktree_bash"] else "off"), True
    return "off", False


def remember_bash(project: Project, mode: str) -> str | None:
    """Write `[run].bash = mode` into rite.toml and commit that file alone; the commit's short SHA, or
    None outside git."""
    path = project.root / "rite.toml"
    text = path.read_text(encoding="utf-8")
    line = f'bash = "{mode}"'
    section = re.search(r"(?m)^\[run\][^\n]*\n", text)
    if section:
        start = section.end()
        nxt = re.search(r"(?m)^\[", text[start:])
        body = text[start:start + nxt.start()] if nxt else text[start:]
        if re.search(r"(?m)^bash\s*=", body):
            body = re.sub(r"(?m)^bash\s*=.*$", line, body, count=1)
        else:
            body = line + "\n" + body
        text = text[:start] + body + (text[start + nxt.start():] if nxt else "")
    else:
        text = text.rstrip("\n") + f"\n\n[run]\n{line}\n"
    path.write_text(text, encoding="utf-8")
    if not gitutil.is_repo(project.root):
        return None
    sha = gitutil.commit_paths(project.root, [path], f"chore(rite): run bash = {mode}")
    return sha


def sandbox_problem() -> str | None:
    """Why Claude Code's sandbox cannot run here, or None. Without it a sandboxed step would run
    unconfined (or, with failIfUnavailable, not at all): the run stops before its first step instead."""
    if os.name == "nt":
        return "Claude Code's sandbox does not run on Windows: choose [run].bash = \"open\" or \"off\""
    if sys.platform == "darwin":
        return None  # Seatbelt, built in
    missing = [tool for tool in ("bwrap", "socat") if not shutil.which(tool)]
    if missing:
        return (f"Claude Code's sandbox needs {' and '.join(missing)} on Linux (packages bubblewrap, socat); "
                "install them, or choose [run].bash = \"open\"")
    # the sandbox nests a user namespace inside bubblewrap's; an AppArmor profile that denies capabilities
    # inside bwrap (bwrap-userns-restrict) leaves every command failing with a seccomp error
    nested = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-user"]
    try:
        proc = subprocess.run([*nested, *nested, "true"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"bubblewrap could not run ({exc}): choose [run].bash = \"open\""
    if proc.returncode != 0:
        return ("this machine does not allow a user namespace inside another (an AppArmor profile such as "
                "bwrap-userns-restrict, or a container), which Claude Code's sandbox needs: every command "
                f"would fail ({proc.stderr.strip().splitlines()[-1][:120] if proc.stderr.strip() else 'no detail'}). "
                "Choose [run].bash = \"open\", or allow nested namespaces for bwrap")
    return None


def _home_path(value: str, root: Path) -> str:
    path = Path(os.path.expandvars(value)).expanduser()
    return str(path if path.is_absolute() else (root / path).resolve())


def sandbox_settings(project: Project, cfg: dict) -> dict:
    """Claude Code's sandbox for a step: Bash writes only to the run's checkouts, their git folders (a
    commit in a worktree writes to the main repository's objects) and what the project declares; reads
    no credentials; reaches no network but the domains it lists."""
    from . import guard as guardmod
    write: list[str] = []
    for root in _repos(project):
        write.append(str(root))
        common = gitutil.run(root, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).strip()
        if common:
            write.append(common)
    write += [_home_path(v, project.root) for v in cfg.get("sandbox_write") or []]
    deny_read = [str(Path.home() / d) for d in (".ssh", ".aws", ".gnupg", ".config/gh", ".netrc", ".git-credentials")]
    deny_read += [str(p) for p in guardmod.protected_paths(project.cfg)]
    sandbox = {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False,
               "failIfUnavailable": True,
               "filesystem": {"allowWrite": list(dict.fromkeys(write)), "denyRead": list(dict.fromkeys(deny_read))},
               "network": {"allowedDomains": [str(d) for d in cfg.get("sandbox_network") or []]}}
    if cfg.get("sandbox_sockets"):
        sandbox["network"]["allowUnixSockets"] = [_home_path(v, project.root) for v in cfg["sandbox_sockets"]]
    return {"sandbox": sandbox}


def run_roots(project: Project, cfg: dict) -> list[str]:
    """Where a step of the run may delete or overwrite (the Bash guard reads them): the checkouts and
    what the project declares writable."""
    return list(dict.fromkeys([*(str(r) for r in _repos(project)),
                               *(_home_path(v, project.root) for v in cfg.get("sandbox_write") or [])]))


def command_line(project: Project, step: dict, cfg: dict, cycle: Cycle | None = None) -> list[str]:
    # stream-json prints each message as it happens (and needs --verbose); json only the result, at the end
    cmd = [str(cfg["claude"]), "-p", step.get("full_prompt") or step["prompt"],
           *(["--output-format", "stream-json", "--verbose"] if cfg.get("live") else ["--output-format", "json"]),
           "--append-system-prompt", RULES.read_text(encoding="utf-8")]
    model = step_model(step, cfg, cycle)
    if model:
        cmd += ["--model", model]
    if cfg["skip_permissions"]:
        cmd.append("--dangerously-skip-permissions")
    else:
        cmd += ["--permission-mode", str(cfg["permission_mode"])]
        full = cfg.get("in_worktree") and cfg.get("bash_mode", bash_mode(cfg)[0]) in ("sandbox", "open")
        allowed = [*(allow_list(project, cycle) if cfg["auto_allow"] else []), *map(str, cfg["allowed_tools"]),
                   # in a checkout of its own, workers and reviewers run what nobody listed beforehand
                   *(["Bash"] if full else [])]
        if allowed:
            cmd += ["--allowedTools", *dict.fromkeys(allowed)]
        cmd += ["--disallowedTools", *denied_rules(cfg)]
    if float(cfg["step_budget_usd"]) > 0:
        cmd += ["--max-budget-usd", str(cfg["step_budget_usd"])]
    if cfg["sandbox"] or cfg.get("bash_mode") == "sandbox":  # Bash confined by the OS
        cmd += ["--settings", json.dumps(sandbox_settings(project, cfg))]
    return [*cmd, *map(str, cfg["claude_args"])]


def _parse_output(text: str) -> dict:
    """The last JSON object `claude -p --output-format json` printed; nothing when it is not there."""
    for line in reversed(text.strip().splitlines() or [""]):
        with contextlib.suppress(json.JSONDecodeError):
            data = json.loads(line)
            if isinstance(data, dict):
                return data
    with contextlib.suppress(json.JSONDecodeError):
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    return {}


def _denied(out: dict) -> list[str]:
    """The tool calls the session was refused, as `claude -p` reports them: each is a command nobody
    was there to approve."""
    seen = []
    for d in out.get("permission_denials") or []:
        if not isinstance(d, dict):
            continue
        given = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
        what = str(given.get("command") or given.get("file_path") or "")
        seen.append(f"{d.get('tool_name')}: {what}"[:300])
    return list(dict.fromkeys(seen))


SECRET = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "API_KEY", "APIKEY", "PRIVATE_KEY", "ACCESS_KEY")
AGENTS = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_ASKPASS", "SSH_ASKPASS", "GPG_AGENT_INFO")  # keys a push could use
OWN = ("ANTHROPIC_", "CLAUDE_", "AWS_BEDROCK", "GOOGLE_APPLICATION", "VERTEX")  # what the session signs in with


def step_env(cfg: dict) -> dict:
    """The environment of a step: the user's, less what looks like a secret the step has no use for.
    A step runs commands nobody reads first; a token it never sees is one it cannot leak."""
    # git reaches no remote from a step (push, fetch, clone fail in git itself); local paths still work
    no_net = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "protocol.allow", "GIT_CONFIG_VALUE_0": "never",
              "GIT_CONFIG_KEY_1": "protocol.file.allow", "GIT_CONFIG_VALUE_1": "always", "GIT_TERMINAL_PROMPT": "0"}
    if not cfg["env_strip"]:
        return {**os.environ, **no_net}
    keep = {str(k) for k in cfg["env_keep"]}
    return {**{k: v for k, v in os.environ.items()
               if k in keep or k.startswith(OWN) or (not any(word in k.upper() for word in SECRET)
                                                    and k not in AGENTS and not k.startswith("GIT_CONFIG"))},
            **no_net}


def run_step(project: Project, step: dict, cfg: dict, cycle: Cycle | None = None, run_id: str = "-",
             n: int = 0, on_start=None) -> dict:
    """One session, from start to end. Its output is read as it comes (`[run].live`): what it is doing
    goes to a file the board serves, the raw stream beside the journal. Past `step_timeout_s` the
    session and whatever it started are killed."""
    cmd = command_line(project, step, cfg, cycle)
    started = time.monotonic()
    env = {**step_env(cfg), "RITE_RUN": "1", "RITE_RUN_ID": run_id, "RITE_HOME": str(ops.PLUGIN_ROOT),
           "RITE_RUN_ROOTS": json.dumps(run_roots(project, cfg))}
    # A session with no terminal waits a few minutes for subagents started in the background, then
    # kills them: a wave of reviewers that build and test never reports. In the foreground they are
    # awaited like any tool call. A value already in the environment stands.
    env.setdefault("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1")
    watch = None
    if cfg.get("live") and cycle is not None:
        with contextlib.suppress(OSError):
            watch = livemod.Live(run_dir(project), cycle.name, run_id, n)
    lines: list[str] = []

    def read(stream) -> None:
        for line in stream:
            lines.append(line)
            del lines[:-200]  # the result is the last line; the rest is on disk when it is kept
            if watch:
                with contextlib.suppress(Exception):  # noqa: BLE001 — watching never fails a step
                    watch.feed(line)

    try:
        with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err:
            try:
                proc = subprocess.Popen(cmd, cwd=project.root, stdout=subprocess.PIPE, stderr=err, text=True,
                                        encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, env=env,
                                        start_new_session=os.name == "posix")
            except FileNotFoundError as exc:
                raise RiteError(f"[run].claude = {cfg['claude']!r} is not a program on PATH ({exc})") from exc
            if on_start:  # where to find the session when the driver itself cannot be asked
                with contextlib.suppress(Exception):  # noqa: BLE001
                    on_start(proc.pid)
            reader = threading.Thread(target=read, args=(proc.stdout,), daemon=True)
            reader.start()
            try:
                proc.wait(timeout=step_timeout(cfg))
            except Interrupted:
                compose._kill_tree(proc)
                raise
            except subprocess.TimeoutExpired:
                compose._kill_tree(proc)
                with contextlib.suppress(subprocess.SubprocessError):
                    proc.wait(timeout=10)
                return {"exit_code": None, "timed_out": True, "seconds": round(time.monotonic() - started, 1),
                        "cost_usd": None, "turns": watch.state["turns"] if watch else None, "is_error": True,
                        "result": (watch.state["text"] if watch else ""), "usage": None, "denied": [],
                        "session_id": watch.state["session_id"] if watch else None, "killed": []}
            reader.join(timeout=10)  # a child left behind may hold the pipe: the session itself has ended
            err.seek(0)
            stderr = err.read()
    finally:
        if watch:
            watch.close()
    stdout = "".join(lines)
    out = (watch.result if watch and watch.result else None) or _parse_output(stdout)
    result = str(out.get("result") or (stdout if not cfg.get("live") else "") or stderr or stdout or "")
    return {"exit_code": proc.returncode, "timed_out": False, "seconds": round(time.monotonic() - started, 1),
            "cost_usd": out.get("total_cost_usd"), "turns": out.get("num_turns"),
            "is_error": bool(out.get("is_error")) or proc.returncode != 0, "result": result[-2000:],
            "usage": out.get("usage"), "denied": _denied(out),
            "session_id": out.get("session_id") or (watch.state["session_id"] if watch else None),
            "killed": list(watch.killed) if watch else []}


class Interrupted(Exception):
    """The driver got SIGTERM or SIGHUP (its session ended): it stops as from any other cause."""


def _on_signals() -> dict:
    """Turn SIGTERM and SIGHUP into `Interrupted`, so the step and the block under way are killed
    and the journal gets its `stop`: a driver killed outright left them running (#35)."""
    import signal

    def handler(signum, _frame):
        raise Interrupted(signal.Signals(signum).name)
    saved = {}
    if threading.current_thread() is not threading.main_thread():
        return saved
    for name in ("SIGTERM", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            with contextlib.suppress(ValueError, OSError):
                saved[sig] = signal.signal(sig, handler)
    return saved


def _restore_signals(saved: dict) -> None:
    import signal
    for sig, previous in saved.items():
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, previous)


def step_timeout(cfg: dict) -> float | None:
    """Seconds a step may run; None when `[run].step_timeout_s` is 0 or -1 (no limit, as the budgets
    read 0)."""
    value = float(cfg["step_timeout_s"])
    return value if value > 0 else None


def _generator_check(root: Path, command: str) -> str | None:
    """Run the `check` of a `[[guards.generated]]` entry in its repository: None when it exits 0,
    otherwise why the output is not the generator's."""
    shell = compose.find_bash() or (["cmd", "/c"] if os.name == "nt" else ["sh", "-c"])
    try:
        proc = subprocess.run([*shell, command], cwd=root, capture_output=True, text=True, timeout=600,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"`{command}` did not run: {exc}"
    if proc.returncode == 0:
        return None
    said = (proc.stderr.strip() or proc.stdout.strip()).splitlines()
    return f"`{command}` exited {proc.returncode}" + (f": {said[-1][:200]}" if said else "")


BACKUP_REFS = "refs/rite/before"


def prune_backups(project: Project, keep_runs: list[str]) -> None:
    """Drop the HEAD-before refs of runs older than the last few (`keep_runs`)."""
    for root in _repos(project):
        refs = gitutil.run(root, "for-each-ref", "--format=%(refname)", BACKUP_REFS, check=False).split()
        for ref in refs:
            if ref.split("/")[3:4] and ref.split("/")[3] not in keep_runs:
                gitutil.run(root, "update-ref", "-d", ref, check=False)


def audit(project: Project, before: dict[Path, str | None], notes: list[str] | None = None,
          backup: str | None = None) -> list[str]:
    """What a step must not leave: uncommitted files, a read-only path changed in its commits, or a
    generated path that is not its generator's output. The hook sees Edit and Write only; a path
    written from the shell is caught here, after the fact.

    A generated path in a commit is not by itself a fault: a build that runs the generator changes it,
    and that is how it is meant to change. Its entry's `check` decides (run once per entry, in the
    path's repository); an entry without one cannot be told from a hand edit, so the change is said in
    ``notes`` and the run goes on."""
    problems: list[str] = []
    for root in _repos(project):
        name = display(project.root, root) or "."
        dirty = gitutil.run(root, "status", "--porcelain", check=False).splitlines()
        if dirty:
            problems.append(f"{name}: {len(dirty)} uncommitted path(s) left ({dirty[0][3:]}"
                            + (", …" if len(dirty) > 1 else "") + ")")
        old, new = before.get(root), gitutil.resolve(root, "HEAD")
        if not old or not new or old == new:
            continue
        if not gitutil.is_ancestor(root, old, new):
            problems.append(f"{name}: history was rewritten (HEAD {old[:7]} is not an ancestor of {new[:7]})"
                            + (f"; the HEAD before the step is {backup}: `git -C {root} reset --keep {backup}` "
                               "takes the branch back" if backup else ""))
            continue
        generated: dict[tuple, list[str]] = {}  # (pattern, generator, check) -> paths
        for rel in gitutil.run(root, "diff", "--name-only", old, new).splitlines():
            verdict = guard.classify(project.cfg, root / rel)
            if not verdict["blocked"] or verdict["kind"] == "state":
                continue
            if verdict["kind"] == "generated":
                generated.setdefault((verdict["pattern"], verdict["generator"], verdict["check"]), []).append(rel)
                continue
            problems.append(f"{name}: {rel} is {verdict['kind'].replace('_', '-')} ({verdict['pattern']}) "
                            "and a commit of this step changed it")
        checked: dict[str, str | None] = {}
        for (pattern, generator, check), paths in generated.items():
            shown = paths[0] + (f" (+{len(paths) - 1})" if len(paths) > 1 else "")
            if not check:
                if notes is not None:
                    notes.append(f"{name}: {shown} is generated ({pattern}) and a commit of this step changed it; "
                                 f"no `check` says whether {generator} wrote it")
                continue
            if check not in checked:
                checked[check] = _generator_check(root, check)
            if checked[check]:
                problems.append(f"{name}: {shown} is generated ({pattern}), a commit of this step changed it "
                                f"and it is not the generator's output: {checked[check]}")
    return problems


# --- repairs that did not hold ---------------------------------------------------------
REGRESSION = " is red again: its verification fails at HEAD"


def regression_title(fix_id: str) -> str:
    return fix_id + REGRESSION


def _subject(fix_id: str, index: dict) -> str:
    """The fix a regression fix is about, followed to the first one: a repair of a repair of FIX-1 that
    fails is FIX-1 red once more, not a new problem."""
    seen = set()
    while fix_id in index and index[fix_id].title.endswith(REGRESSION) and fix_id not in seen:
        seen.add(fix_id)
        fix_id = index[fix_id].title[:-len(REGRESSION)]
    return fix_id


def _regression_text(text: str, red: dict, breaker: str, titles) -> str:
    block = ["```text"]
    for r in red["commands"]:
        block.append(f"$ {r['command']}")
        block += [line for line in r["output"].splitlines()[-15:]
                  if not line.lstrip().startswith(("$", "```", "~~~")) and not line.rstrip().endswith("\\")]
        block.append("# exit " + ("timeout" if r["timed_out"] else str(r["exit_code"])))
    block.append("```")
    evidence = "\n".join(block)
    placeholder = "```text\n$\n```"
    text = (text.replace(placeholder, evidence, 1) if placeholder in text
            else mdmod.append_to_section(text, titles("evidence"), evidence))
    why = (f"{red['id']} was closed as done and its own verification does not pass." if breaker == red["id"] else
           f"{red['id']} was closed as done, and its verification stopped passing once {breaker} was closed: "
           f"the later repair undid the earlier one.")
    text = mdmod.append_to_section(text, "Problem", why + " Found by `rite run`, which ran the commands below.")
    green = "\n".join(["```text", *(f"$ {r['command']}" for r in red["commands"]), "```",
                       f"Every command exits 0, and so does the verification of each closed fix of the "
                       f"same task (`rite verify --task <task>`)."])
    return mdmod.append_to_section(text, titles("verification"), green)


def guard_regressions(project: Project, cycle: Cycle, closed: list[str]) -> dict:
    """After fixes were closed: run again the Verification of every closed fix that goes back to the same
    tasks. One that is red is a repair that did not hold, or that a later repair undid — it gets a fix
    of its own, whose origin is the repair that broke it, so the depth of repairs on repairs counts it.
    The second time the same fix turns red, repairs are undoing each other: the new fix waits on the user.
    """
    index = cycle.by_id()
    root = lambda f: (selection.root_of(f, index)[0] or f).id  # noqa: E731
    roots = {root(index[i]) for i in closed}
    targets = [f for f in cycle.fixes if f.status == "done" and root(f) in roots]
    results = compose.verify(project, targets)
    opened, asked = [], []
    reds: dict[str, dict] = {}
    for r in results:
        if r["verdict"] == "red":
            reds.setdefault(_subject(r["id"], index), r)
    for subject, measured in reds.items():
        if subject not in index:
            continue
        red = {**measured, "id": subject}
        title = regression_title(subject)
        before = [f for f in cycle.fixes if f.title == title]
        if any(f.status in OPEN_FIX_STATUSES for f in before):
            continue  # already known, and waiting its turn
        broken = index[red["id"]]
        same_root = [i for i in closed if root(index[i]) == root(broken)]
        breaker = same_root[-1] if same_root else red["id"]
        fix = ops.new_fix(project, cycle, origin=breaker, title=title,
                          severity=str(broken.fields.get("severity") or "medium"))
        fix.path.write_text(_regression_text(fix.path.read_text(encoding="utf-8"), red, breaker,
                                             project.section_titles), encoding="utf-8", newline="\n")
        cycle = project.load_cycle(cycle.path, archived=cycle.archived)
        ops.commit_new(project, cycle, cycle.by_id()[fix.id])
        opened.append({"id": fix.id, "red": red["id"], "origin": breaker})
        if before:
            cycle = project.load_cycle(cycle.path, archived=cycle.archived)
            d = decisions.new(
                project, cycle, item_id=fix.id, block=True, kind="regression", source="rite run",
                question=f"{red['id']} turned red {len(before) + 1} times: repairs of {root(broken)} undo each "
                         "other. Go on?",
                options=[KEEP_TRYING, "Defer the fix", "I will fix it by hand",
                         "The criteria contradict each other: I will rewrite them"],
                context=f"last broken by {breaker}; earlier: {', '.join(f.id for f in before)}")
            asked.append(d["id"])
        cycle = project.load_cycle(cycle.path, archived=cycle.archived)
        index = cycle.by_id()
    return {"ran": [{"id": r["id"], "verdict": r["verdict"]} for r in results], "opened": opened, "asked": asked,
            "undecided": [r["id"] for r in results if r["verdict"] == "undecided"]}


# --- a second pair of eyes -------------------------------------------------------------
SECOND = """Second review {cycle} {task}

You are one step of `rite run`. {task} of cycle {cycle} was already reviewed once; that review {first}.
It scored as worth a second look: {why}.

Review it again with the `rite:rite-reviewer` agent, the way /rite:review builds its payload
(`rite context {task} --json`), and tell the agent this is a second, adversarial pass: assume the first
review missed something and look where it did not — error paths, inputs outside the examples the
criteria use, what the diff changed beyond what the criteria measure, files outside the declared list.
Rerunning the criteria the first review ran proves nothing.

For each finding whose evidence is a command that fails now: `rite new-fix --cycle {cycle} --origin
{task} --title "<title>" --severity <critical|high|medium|low> --json`, fill its Problem, Evidence
(fenced `$ ` commands with their output) and Verification, then `rite commit-new <FIX>`. A finding
without runnable evidence is dropped and recorded: `rite run {cycle} --note "<finding>" --kind dropped
--item {task}`. Do not mark the task reviewed again and do not repair anything.
End with: `rite run {cycle} --note "second review: <N> fix(es) opened" --kind second-review --item {task}`."""


def second_review(project: Project, cycle: Cycle, weak: dict[str, list[str]], done: set[str]) -> dict | None:
    """The next reviewed task that scores worth a look and had no second review yet."""
    from . import risk
    for r in risk.cycle_risk(project, cycle, weak)["tasks"]:
        task = cycle.by_id()[r["id"]]
        if r["score"] < risk.LOOK or r["id"] in done or task.fields.get("reviewed_on") in (None, "pending"):
            continue
        found = [f.id for f in cycle.fixes if str(f.fields.get("origin")) == r["id"]]
        prompt = SECOND.format(cycle=cycle.name, task=r["id"], why="; ".join(r["reasons"]),
                               first=f"opened {', '.join(found)}" if found else "found nothing")
        return {"kind": "step", "command": "second-review", "args": [cycle.name, r["id"]], "phase": r["phase"],
                "why": f"{r['id']} scores {r['score']}: {'; '.join(r['reasons'])}", "recheck": False,
                "prompt": prompt.splitlines()[0], "full_prompt": prompt, "optional": True}
    return None


def _set_aside(project: Project, record: dict, say, whose: str, cycle: Cycle | None = None, run_id: str = "-") -> None:
    """Commands the driver itself ran (an Evidence, a Verification) may write files. The tree was clean
    when they started, so what is there now is theirs: stashed, not deleted — `git stash list` in that
    repository shows it — and the next step starts clean."""
    for root in _repos(project):
        if gitutil.run(root, "status", "--porcelain", check=False).strip():
            gitutil.run(root, "stash", "push", "--quiet", "--include-untracked", "-m",
                        f"rite run: left by {whose}", check=False)
            name = display(project.root, root) or "."
            record.setdefault("stashed", []).append(name)
            if cycle is not None:
                _log(project, cycle, run_id, "stash", step=record.get("n"), repo=name, whose=whose)
            say(f"    the commands of {whose} left files in {name}: stashed")


# --- evidence that comes and goes ------------------------------------------------------
def unstable_evidence(project: Project, cycle: Cycle, new: list[str], runs: int) -> list[dict]:
    """A fix just opened has its Evidence run ``runs`` times. Exits that differ from one run to the next
    are a symptom nobody can repair against: the fix waits on the user instead of on a worker."""
    made = []
    for fix_id in new:
        seen = []
        for _ in range(runs):
            try:
                got = compose.reproduce(project, fix_id=fix_id, cycle_name=cycle.name)["fixes"][0]
            except (RiteError, gitutil.GitError, OSError):
                seen = []
                break
            if not got["runnable"] or got["cannot_decide"]:
                seen = []
                break
            seen.append(tuple(r["exit_code"] for r in got["commands"]))
        if len(set(seen)) < 2:
            continue
        cycle = project.load_cycle(cycle.path, archived=cycle.archived)
        if cycle.by_id()[fix_id].status not in ("pending", "in-progress"):
            continue
        made.append(decisions.new(
            project, cycle, item_id=fix_id, block=True, kind="unstable", source="rite run",
            question=f"The evidence of {fix_id} does not give the same result twice. Go on?",
            options=["I will look at it", "Fix it anyway", "Defer the fix"],
            context=f"exit codes of {runs} runs: " + " / ".join(",".join(map(str, s)) for s in seen)))
    return made


def _stalled(project: Project, cycle: Cycle, before: dict[str, int], strikes: dict[str, int]) -> list[dict]:
    """A round of fixes must leave each task with fewer open fixes than it found. Two rounds in a row
    that do not: the open fixes of that task stop being retried and wait on the user."""
    now = {k: v["open"] for k, v in selection.fix_load(cycle).items()}
    index, made = cycle.by_id(), []
    for task, had in before.items():
        if had and now.get(task, 0) >= had:
            strikes[task] = strikes.get(task, 0) + 1
        else:
            strikes.pop(task, None)
        if strikes.get(task, 0) < 2:
            continue
        asked = decisions.load(cycle)
        for f in list(cycle.fixes):
            if f.status not in ("pending", "in-progress") or (selection.root_of(f, index)[0] or f).id != task:
                continue
            if any(d.get("item") == f.id and d.get("kind") == "stalled" for d in asked):
                continue
            made.append(decisions.new(
                project, cycle, item_id=f.id, block=True, kind="stalled", source="rite run",
                question=f"Two rounds of fixes left {task} with as many open fixes as before ({now.get(task)}). "
                         f"Go on with {f.id}?",
                options=[KEEP_TRYING, "Defer the fix", "I will fix it by hand"],
                context=f"open before the round: {had}; after: {now.get(task)}; earlier: {_chain(f, index)}"))
            cycle = project.load_cycle(cycle.path, archived=cycle.archived)
        strikes.pop(task, None)
    return made


# --- what a run costs ------------------------------------------------------------------
# with no history of its own: measured on examples/python-minimal with sonnet, 2026-12-04
MEASURED_USD = {"execute-phase": 0.40, "execute": 0.30, "review-all": 0.40, "fix-all": 0.20, "review-phase": 0.26}


def _history(past: list[dict]) -> dict[str, list[float]]:
    costs: dict[str, list[float]] = {}
    for e in past:
        if e.get("event") == "step" and isinstance(e.get("cost_usd"), (int, float)):
            costs.setdefault(str(e.get("command")), []).append(float(e["cost_usd"]))
    return costs


EXECUTE = ("execute", "execute-phase", "execute-batch")
REVIEW = ("review", "review-all")
FIX = ("fix", "fix-all")


def _phase_of(step: dict, cycle: Cycle) -> str | None:
    ph = step.get("phase")
    return str(ph) if ph is not None else None


def units(cycle: Cycle, step: dict) -> int:
    """How many items a step has in hand when it starts: what its time is measured against."""
    command = str(step.get("command"))
    ph = _phase_of(step, cycle)
    if command not in (*EXECUTE, *REVIEW, *FIX):
        return 1
    tasks, fixes = items_in(cycle, [ph] if ph is not None else phasemod.phases(cycle))
    index = cycle.by_id()
    if command == "execute":
        return 1
    if command in EXECUTE:  # a phase runs in waves: the tasks waiting on another in it are its work too
        n = sum(1 for t in tasks if t.status in ("pending", "in-progress"))
    elif command in REVIEW:
        n = sum(1 for t in tasks if t.status == "done" and t.fields.get("reviewed_on") == "pending")
    else:
        n = sum(1 for f in fixes if f.status in OPEN_FIX_STATUSES and f.status != "blocked"
                and not selection.unmet_deps(f, index))
    return max(n, 1)


def _durations(past: list[dict]) -> dict[str, dict[str, list[float]]]:
    """Seconds each kind of step took here: per item it had in hand (journals that counted them), and per step."""
    out: dict[str, dict[str, list[float]]] = {}
    for e in past:
        if e.get("event") != "step" or e.get("timed_out") or not isinstance(e.get("seconds"), (int, float)):
            continue
        d = out.setdefault(str(e.get("command")), {"per_unit": [], "per_step": []})
        d["per_step"].append(float(e["seconds"]))
        if isinstance(e.get("units"), int) and e["units"] > 0:
            d["per_unit"].append(float(e["seconds"]) / e["units"])
    return out


def other_steps(project: Project, cycle: Cycle) -> list[dict]:
    """The steps the runs of this repository's other cycles took: what times a kind of step a new
    cycle has not run yet."""
    out: list[dict] = []
    with contextlib.suppress(OSError, RiteError):
        for path in sorted(run_dir(project).glob("run-*.jsonl")):
            if path.name == f"run-{cycle.name}.jsonl":
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if '"event": "step"' in line:
                    with contextlib.suppress(json.JSONDecodeError):
                        out.append(json.loads(line))
    return out


def durations_of(past: list[dict], others: list[dict] = ()) -> dict[str, dict[str, list[float]]]:
    """This cycle's own step times; a kind it never ran takes those of the repository's other cycles."""
    own, rest = _durations(past), _durations(list(others))
    return {**{k: v for k, v in rest.items() if k not in own}, **own}


def step_seconds(command: str, n: int, durations: dict) -> float | None:
    """What a step of this kind with ``n`` items usually takes here; None before one ran."""
    import statistics
    d = durations.get(command) or {}
    if len(d.get("per_unit") or []) >= 2:
        return statistics.median(d["per_unit"]) * max(n, 1)
    if d.get("per_step"):
        return statistics.median(d["per_step"])
    return None


def human(seconds: float | None) -> str:
    """A duration rounded the way an estimate deserves: ~8m, ~1h 20m."""
    if seconds is None:
        return "?"
    m = max(1, round(seconds / 60))
    return f"~{m}m" if m < 60 else f"~{m // 60}h" + (f" {m % 60:02d}m" if m % 60 else "")


def expected(cycle: Cycle, current: dict, past: list[dict], others: list[dict] = ()) -> float | None:
    """How long the step under way usually takes here, for the items it started with."""
    n = current.get("units")
    return step_seconds(str(current.get("command")), int(n) if isinstance(n, int) else 1, durations_of(past, others))


def estimate(cycle: Cycle, past: list[dict], only_phase: str | None = None, others: list[dict] = ()) -> dict:
    """The steps a run would take if no review found anything (`low`) and if each phase needed one
    round of fixes (`high`), priced by what steps of each kind cost here before — or, with no history,
    by a measurement on a small example, which a real repository will exceed. Their time is the median
    seconds per item of the steps run here; with none run yet, there is no time."""
    import statistics
    costs = _history(past)
    durations = durations_of(past, others)
    own = _durations(past)
    price = lambda c: statistics.median(costs[c]) if costs.get(c) else MEASURED_USD.get(c, 0.3)  # noqa: E731
    low: list[str] = []
    counts: list[int] = []
    rounds = 0
    for ph in phasemod.phases(cycle):
        if only_phase is not None and ph != only_phase:
            continue
        tasks, fixes = items_in(cycle, [ph])
        todo = sum(1 for t in tasks if t.status in ("pending", "in-progress", "blocked"))
        waiting = sum(1 for t in tasks if t.status == "done" and t.fields.get("reviewed_on") == "pending")
        if todo:
            low += ["execute-phase", "review-all"]
            counts += [todo, todo + waiting]
        elif waiting:
            low.append("review-all")
            counts.append(waiting)
        open_fixes = sum(1 for f in fixes if f.status in ("pending", "in-progress"))
        if open_fixes:
            low.append("fix-all")
            counts.append(open_fixes)
        if not review_file(cycle, ph).is_file():
            low.append("review-phase")
            counts.append(1)
            rounds += 1
    times = [step_seconds(c, n, durations) for c, n in zip(low, counts)]
    known = [t for t in times if t is not None]
    low_s = round(sum(known)) if known else None
    fix_round = step_seconds("fix-all", 2, durations) or 0
    review_round = step_seconds("review-all", 2, durations) or 0
    measured = sum(len(d["per_unit"]) for d in durations.values())
    return {"steps": low, "units": counts, "low_usd": round(sum(map(price, low)), 2),
            "high_usd": round(sum(map(price, low)) + rounds * 2 * price("fix-all"), 2),
            "basis": "this repository's own steps" if costs else "a small example (no step was run here yet)",
            "samples": {c: len(v) for c, v in costs.items()},
            "low_s": low_s, "high_s": round(low_s + rounds * (fix_round + review_round)) if low_s is not None else None,
            "partial": bool(known) and len(known) < len(times),
            "time_basis": (f"per item, from {measured} step(s) here"
                           + ("" if set(durations) <= set(own) else ", other cycles' for kinds this one has not run")
                           if measured else
                           "per step (the journal did not count items yet)" if durations else "")}


def _anomaly(past: list[dict], steps: list[dict], record: dict, factor: float) -> str | None:
    import statistics
    earlier = _history(past).get(record["command"], []) + [float(s["cost_usd"]) for s in steps[:-1]
                                                              if s["command"] == record["command"] and s["cost_usd"]]
    cost = record.get("cost_usd")
    if factor <= 0 or len(earlier) < 3 or not cost:
        return None
    median = statistics.median(earlier)
    if median > 0 and cost > factor * median:
        return (f"{record['prompt']} cost ${cost:.2f}, {cost / median:.1f} times the median of its kind "
                f"(${median:.2f} over {len(earlier)} steps)")
    return None


def notify(cfg: dict, cycle: Cycle, result: dict) -> str | None:
    """Run `[run].notify` once the run has stopped. Its failure changes nothing: it is said, not raised."""
    command = str(cfg.get("notify") or "").strip()
    if not command:
        return None
    env = {**os.environ, "RITE_RUN_CYCLE": cycle.name, "RITE_RUN_STOP": result["stop"]["reason"],
           "RITE_RUN_DETAIL": result["stop"]["detail"], "RITE_RUN_COST": f"{result['cost_usd']:.2f}",
           "RITE_RUN_STEPS": str(len(result["steps"])),
           "RITE_RUN_DECISIONS": " ".join(result["open_decisions"])}
    shell = compose.find_bash() or (["cmd", "/c"] if os.name == "nt" else ["sh", "-c"])
    try:
        proc = subprocess.run([*shell, command], env=env, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"[run].notify failed: {exc}"
    return None if proc.returncode == 0 else f"[run].notify exited {proc.returncode}: {proc.stderr.strip()[-200:]}"


# --- the loop --------------------------------------------------------------------------
def settings(project: Project, **overrides) -> dict:
    cfg = dict(project.cfg["run"])
    cfg.update({k: v for k, v in overrides.items() if v is not None})
    return cfg


def run(project: Project, cycle: Cycle, *, only_phase: str | None = None, dry_run: bool = False,
        progress=None, **overrides) -> dict:
    use_worktree = overrides.pop("worktree", None)
    cfg = settings(project, **overrides)
    mode, decided = bash_mode(cfg, use_worktree)
    if mode in ("sandbox", "open"):
        if use_worktree is False:
            raise RiteError(f"[run].bash = {mode!r} gives every Bash command, in a checkout of the run's own only: "
                            "drop --no-worktree, or run with --bash off")
        use_worktree = True
    cfg["bash_mode"], cfg["bash_decided"] = mode, decided
    problem = sandbox_problem() if mode == "sandbox" or cfg["sandbox"] else None
    home, shown = project, None  # where the user is; the run may work elsewhere
    if problem and not dry_run:
        return {"cycle": cycle.name, "dry_run": False, "steps": [], "cost_usd": 0.0, "ok": False,
                "stop": _stop("sandbox", problem), "open_decisions": [d["id"] for d in decisions.open_of(cycle)],
                "look_at": [], "dropped": [], "worktree": None, "bash": mode, "sandbox_problem": problem,
                "journal": str(journal_path(project, cycle)), "run": None, "notify_error": None}
    if cfg["worktree"] if use_worktree is None else use_worktree:
        if dry_run:
            shown = {"branch": branch_name(cycle), "path": str(worktree_path(project, cycle))}
        else:
            project, cycle = prepare_worktree(project, cycle)
        cfg["in_worktree"] = True
    elif not dry_run:
        left = cut_short(project, cycle)
        if left:
            raise RiteError(f"the last run of {cycle.name} was cut during a step and left {left[0]}"
                            + (f" (+{len(left) - 1})" if len(left) > 1 else "") + f": `rite run {cycle.name} "
                            "--stop --safe` keeps the work of the items in progress and lists the rest")
    say = progress or (lambda line: print(line, file=sys.stderr, flush=True))
    reload = lambda: project.load_cycle(cycle.path, archived=cycle.archived)  # noqa: E731
    if cycle.archived:
        raise RiteError(f"cycle {cycle.name} is archived")
    past = read_journal(project, cycle)
    acked = {str(e.get("phase")) for e in past if e.get("event") == "stop" and e.get("reason") == "gate"}
    if dry_run:
        step = next_step(cycle, gate=cfg["phase_gate"], acked=acked, only_phase=only_phase)
        return {"cycle": cycle.name, "dry_run": True, "next": step, "steps": [], "cost_usd": 0.0,
                "stop": _stop("dry-run", "nothing was run"), "worktree": shown,
                "estimate": estimate(cycle, past, only_phase, other_steps(project, cycle)),
                "limits": {**{k: cfg[k] for k in ("max_steps", "budget_usd", "step_budget_usd", "max_fix_rounds",
                                                  "phase_gate", "step_timeout_s")},
                           "bash": mode if decided else "", "sandbox_problem": sandbox_problem()},
                "command": command_line(project, step, cfg, cycle) if step["kind"] == "step" else None}
    run_id = uuid.uuid4().hex[:8]
    version = claude_version(cfg)
    warning = version_warning(version)
    if warning:
        say(f"rite run: {warning}")
    steps: list[dict] = []
    tried: set[str] = set()
    spent = 0.0
    by_phase: dict[str, float] = {}  # what each phase cost, past runs included
    for e in past:
        if e.get("event") == "step" and isinstance(e.get("cost_usd"), (int, float)):
            by_phase[str(e.get("phase"))] = by_phase.get(str(e.get("phase")), 0.0) + float(e["cost_usd"])
    strikes: dict[str, int] = {}  # rounds of fix-all that left a task with as many open fixes as before
    restore = _on_signals()
    with run_lock(project, cycle):
        _log(project, cycle, run_id, "start", phase=only_phase, gate=cfg["phase_gate"],
             acked=sorted(acked), pid=os.getpid(), claude_version=version, version_warning=warning,
             bash=mode, sandbox=bool(cfg["sandbox"] or mode == "sandbox"), denied_tools=denied_rules(cfg),
             limits={k: cfg[k] for k in ("max_steps", "budget_usd", "phase_budget_usd", "step_budget_usd",
                                         "step_timeout_s", "max_fix_rounds")},
             # where it works: a reader in another process has neither this checkout nor RITE_REPOS
             root=str(project.root), repos={display(project.root, r) or ".": str(r) for r in _repos(project)},
             worktree={"path": str(project.root), "branch": branch_name(cycle)} if cfg.get("in_worktree") else None)
        stop_flag(project, cycle).unlink(missing_ok=True)  # a request left by a run that ended first
        starts = [e.get("run") for e in [*past, {"run": run_id, "event": "start"}] if e.get("event") == "start"]
        prune_backups(project, [str(r) for r in starts[-5:]])
        try:
            while True:
                apply_queued(project, reload(), run_id, say)
                cycle = reload()
                if stop_flag(project, cycle).exists():  # `rite run --stop --safe`: here, between two steps
                    stop_flag(project, cycle).unlink(missing_ok=True)
                    stop = _stop("stopped", f"stopped at the user's request after {len(steps)} step(s)")
                    break
                for d in _limit_rounds(project, cycle, int(cfg["max_fix_rounds"]), int(cfg["max_minor_rounds"])):
                    _log(project, cycle, run_id, "decision", id=d["id"], item=d["item"], kind="rounds")
                    say(f"  asked {d['id']}: {d['question']}")
                cycle = reload()
                step = next_step(cycle, gate=cfg["phase_gate"], acked=acked, tried=tried, only_phase=only_phase)
                if cfg["second_review"] and (step["kind"] == "stop" and step["reason"] in ("gate", "done", "phase-done")
                                             or step.get("command") == "review-phase"):
                    seen = {str(e.get("item")) for e in read_journal(project, cycle)
                            if e.get("event") == "second-review"}
                    again = second_review(project, cycle, weak_criteria(project, cycle), seen)
                    if again:
                        step = again
                if step["kind"] == "stop":
                    stop = step
                    break
                if len(steps) >= int(cfg["max_steps"]):
                    stop = _stop("max-steps", f"[run].max_steps = {cfg['max_steps']} reached; next was {step['prompt']}")
                    break
                if float(cfg["budget_usd"]) > 0 and spent >= float(cfg["budget_usd"]):
                    stop = _stop("budget", f"spent ${spent:.2f} of [run].budget_usd = {cfg['budget_usd']}; "
                                 f"next was {step['prompt']}")
                    break
                phase_cap = float(cfg["phase_budget_usd"])
                if phase_cap > 0 and by_phase.get(str(step["phase"]), 0.0) >= phase_cap:
                    stop = _stop("budget", f"phase {step['phase']} spent ${by_phase[str(step['phase'])]:.2f} of "
                                 f"[run].phase_budget_usd = {cfg['phase_budget_usd']}; next was {step['prompt']}")
                    break
                if step["recheck"]:  # one look per run: a second finds what the first did
                    tried.update(i.id for i in cycle.items if i.status == "blocked")
                label = step["prompt"]
                step_units = units(cycle, step)
                usual = step_seconds(step["command"], step_units,
                                     durations_of(read_journal(project, cycle), other_steps(project, cycle)))
                say(f"[{len(steps) + 1}] {label} — {step['why']}" + (f" (usually {human(usual)})" if usual else ""))
                if step["command"] == "second-review":  # asked once, whatever it finds
                    _log(project, cycle, run_id, "second-review", item=step["args"][1])
                before_print = fingerprint(project, cycle)
                heads = {root: gitutil.resolve(root, "HEAD") for root in _repos(project)}
                done_before = {i.id for i in cycle.items if i.status == "done"}
                fixes_before = {f.id for f in cycle.fixes}
                load_before = {k: v["open"] for k, v in selection.fix_load(cycle).items()}
                backup = f"{BACKUP_REFS}/{run_id}/{len(steps) + 1:02d}"
                for root, head in heads.items():  # HEAD before the step, kept where a rewrite cannot reach it
                    if head:
                        gitutil.run(root, "update-ref", backup, head, check=False)
                _log(project, cycle, run_id, "step-start", n=len(steps) + 1,
                     **{k: step[k] for k in ("command", "args", "phase", "why")}, prompt=label,
                     model=step_model(step, cfg, cycle), units=step_units,
                     heads={display(project.root, r) or ".": h for r, h in heads.items()})
                outcome = run_step(project, step, cfg, cycle, run_id, len(steps) + 1,
                                   on_start=lambda pid, n=len(steps) + 1: _log(project, cycle, run_id, "step-pid",
                                                                               n=n, pid=pid))
                spent += float(outcome["cost_usd"] or 0)
                by_phase[str(step["phase"])] = by_phase.get(str(step["phase"]), 0.0) + float(outcome["cost_usd"] or 0)
                cycle = reload()
                findings = [str(f) for f in checkmod.run(project, [cycle], quick=True) if f.level == "error"]
                generated: list[str] = []
                problems = audit(project, heads, generated, backup=backup)
                record = {"n": len(steps) + 1, "units": step_units,
                          **{k: step[k] for k in ("command", "args", "phase", "why")},
                          "prompt": label,
                          **outcome, "changed": fingerprint(project, cycle) != before_print,
                          "closed": [i.id for i in cycle.items if i.status == "done" and i.id not in done_before],
                          "opened": [f.id for f in cycle.fixes if f.id not in fixes_before],
                          "check_errors": findings, "audit": problems, "generated": generated}
                steps.append(record)
                _log(project, cycle, run_id, "step", **record)
                for d in outcome["denied"]:
                    say(f"    denied — {d}")
                for g in generated:
                    say(f"    note — {g}")
                say(f"    {outcome['seconds']}s" + (f", ${outcome['cost_usd']:.2f}" if outcome["cost_usd"] else "")
                    + ("" if record["changed"] else ", nothing changed"))
                if outcome["timed_out"]:
                    stop = _stop("timeout", f"{step['prompt']} ran past [run].step_timeout_s = {cfg['step_timeout_s']}")
                elif outcome.get("killed"):
                    stop = _stop("step-failed", f"{step['prompt']} ended while {len(outcome['killed'])} subagent(s) it "
                                 f"started still ran, and they were stopped: {', '.join(outcome['killed'][:4])}. "
                                 "Nothing they found was recorded" + ("; it also left: " + "; ".join(problems)
                                                                       if problems else ""),
                                 killed=outcome["killed"], problems=problems)
                elif problems:
                    stop = _stop("audit", f"{step['prompt']} left: " + "; ".join(problems), problems=problems)
                elif findings:
                    stop = _stop("check", f"{step['prompt']} left the bookkeeping inconsistent: {findings[0]}"
                                 + (f" (+{len(findings) - 1})" if len(findings) > 1 else ""), errors=findings)
                elif outcome["is_error"]:
                    stop = _stop("step-failed", f"{step['prompt']} failed"
                                 + (f" (exit {outcome['exit_code']})" if outcome["exit_code"] else "")
                                 + f": {outcome['result'].strip().splitlines()[-1] if outcome['result'].strip() else ''}")
                elif not record["changed"] and outcome["denied"]:
                    stop = _stop("permission", f"{step['prompt']} was denied {len(outcome['denied'])} call(s) and changed "
                                 f"nothing — first: {outcome['denied'][0]}. Allow what is safe in [run].allowed_tools "
                                 "(`rite permissions` lists what a step is given)", denied=outcome["denied"])
                elif not record["changed"] and step.get("optional"):
                    continue  # a second review that finds nothing changes nothing, and that is an answer
                elif not record["changed"]:
                    stop = _stop("no-progress", f"{step['prompt']} changed nothing: the same step would run again")
                else:
                    for task in (t for t in cycle.tasks if t.status == "done" and t.id not in done_before
                                 and cfg["control"]):
                        with contextlib.suppress(RiteError, gitutil.GitError, subprocess.SubprocessError, OSError):
                            measured = compose.control(project, task)
                            if measured["weak"]:
                                record.setdefault("weak_criteria", []).append({"id": task.id, "weak": measured["weak"]})
                                _log(project, cycle, run_id, "control", id=task.id, weak=measured["weak"])
                                say(f"    {task.id}: {len(measured['weak'])} criterion(s) passed before the work "
                                    "too — they measure nothing")
                    odd = _anomaly(past, steps, record, float(cfg["anomaly_factor"]))
                    if odd:
                        stop = _stop("anomaly", odd + ": look at what it did before more is spent")
                        break
                    new = [f.id for f in cycle.fixes if f.id not in fixes_before and f.status == "pending"]
                    if new and int(cfg["stability_runs"]) >= 2:
                        for d in unstable_evidence(project, cycle, new, int(cfg["stability_runs"])):
                            _log(project, cycle, run_id, "decision", id=d["id"], item=d["item"], kind="unstable")
                            say(f"  asked {d['id']}: {d['question']}")
                        _set_aside(project, record, say, "the evidence of " + ", ".join(new), cycle, run_id)
                        cycle = reload()
                    closed = [f.id for f in cycle.fixes if f.status == "done" and f.id not in done_before]
                    if step["command"] == "fix-all" and not step["recheck"]:
                        # depth first: a fix past the limit of rounds is asked about once, under that name
                        for d in _limit_rounds(project, cycle, int(cfg["max_fix_rounds"]), int(cfg["max_minor_rounds"])):
                            _log(project, cycle, run_id, "decision", id=d["id"], item=d["item"], kind="rounds")
                            say(f"  asked {d['id']}: {d['question']}")
                        cycle = reload()
                        for d in _stalled(project, cycle, load_before, strikes):
                            _log(project, cycle, run_id, "decision", id=d["id"], item=d["item"], kind="stalled")
                            say(f"  asked {d['id']}: {d['question']}")
                        cycle = reload()
                    if not (closed and cfg["verify"]):
                        continue
                    say(f"    verifying the closed fixes that go back to the same task(s) as {', '.join(closed)}")
                    heads = {root: gitutil.resolve(root, "HEAD") for root in _repos(project)}
                    found = guard_regressions(project, cycle, closed)
                    record["verify"] = found
                    _log(project, cycle, run_id, "verify", step=record["n"], **found)
                    for o in found["opened"]:
                        say(f"    {o['red']} is red again: opened {o['id']} (origin {o['origin']})")
                    _set_aside(project, record, say, "the verification of " + ", ".join(r["id"] for r in found["ran"]),
                               cycle, run_id)
                    left = [p for p in audit(project, heads) if "uncommitted" in p]
                    if not left:
                        continue
                    stop = _stop("audit", "the verification commands of " + ", ".join(r["id"] for r in found["ran"])
                                 + " left: " + "; ".join(left), problems=left)
                break
        except Interrupted as exc:  # a signal: the step and its block were killed on the way out
            stop = _stop("interrupted", f"rite run got {exc}: the step under way was killed; running again resumes from the state")
        with contextlib.suppress(Exception):  # what the user answered during the last step is not left waiting
            apply_queued(project, reload(), run_id, say)
        _log(project, cycle, run_id, "stop", **{k: v for k, v in stop.items() if k != "kind"},
             steps=len(steps), cost_usd=round(spent, 4))
    _restore_signals(restore)
    cycle = reload()
    from . import risk
    weak = weak_criteria(project, cycle)
    scored = risk.cycle_risk(project, cycle, weak)["tasks"]
    look_at = [{"id": r["id"], "score": r["score"], "why": "; ".join(r["reasons"]), "criteria": weak.get(r["id"], [])}
               for r in scored if r["score"] >= risk.LOOK or r["id"] in weak]
    result = {"cycle": cycle.name, "run": run_id, "look_at": look_at, "dropped": notes(project, cycle, "dropped"),
              "dry_run": False,
              "steps": steps, "stop": stop,
              "ok": stop["reason"] in CLEAN_STOPS, "cost_usd": round(spent, 4),
              "open_decisions": [d["id"] for d in decisions.open_of(cycle)],
              "journal": str(journal_path(project, cycle)),
              "worktree": worktree_info(home, cycle) if cfg.get("in_worktree") else None}
    result["notify_error"] = notify(cfg, cycle, result)
    return result


ADVICE = {
    "decisions": "answer the queue (/rite:decide, or `rite decision answer`), then run again",
    "stopped": "run again to go on: the items left in progress resume first",
    "gate": "read the phase's review file; run again and the next phase starts",
    "phase-done": "the phase asked for is finished and reviewed; run again without --phase to go on",
    "done": "close the cycle: /rite:close-cycle {cycle}",
    "blocked": "every item left waits on something: unblock it or answer what blocks it, then run again",
    "no-progress": "read what the step reported (`rite run {cycle} --log --tail 5`): the same step would run again",
    "permission": "allow what is safe in [run].allowed_tools (`rite permissions` lists what a step is given), then run again",
    "step-failed": "read the step's last lines (`rite run {cycle} --log --tail 5`); running again resumes from the state",
    "timeout": "raise [run].step_timeout_s (0: no limit) or split the work; running again resumes from the state",
    "check": "`rite check` names what is inconsistent: repair the bookkeeping before running again",
    "audit": "look at what the step left (`git status`, `git log`) before running again",
    "max-steps": "run again to go on, or raise [run].max_steps",
    "budget": "run again with a higher --budget to go on",
    "sandbox": "the OS sandbox cannot run here: install or allow what the detail names, or run with --bash open (or off)",
    "interrupted": "the driver was stopped by a signal; look at what the step left (`git status`) and run again",
    "anomaly": "look at what the costly step did (`rite run {cycle} --log --tail 5`) before more is spent",
}


def advice(stop: dict | None, cycle_name: str) -> str:
    """One line on what lets a stopped run go on."""
    return ADVICE.get(str((stop or {}).get("reason")), "").format(cycle=cycle_name)


def render(result: dict) -> str:
    if result["dry_run"]:
        step = result["next"]
        if step["kind"] == "stop":
            return f"rite run {result['cycle']}: nothing to run — {step['reason']}: {step['detail']}"
        est = result["estimate"]
        return (f"rite run {result['cycle']}: would start with {step['prompt']} — {step['why']}\n"
                f"  {' '.join(result['command'][:3])} …\n"
                f"  about ${est['low_usd']:.2f} if no review finds anything, ${est['high_usd']:.2f} with a round "
                f"of fixes per phase ({len(est['steps'])} step(s); priced by {est['basis']})"
                + (f"\n  about {human(est['low_s'])}–{human(est['high_s']).lstrip('~')} to the next stop"
                   + (" (some steps not measured yet)" if est.get("partial") else "") + f" ({est['time_basis']})"
                   if est.get("low_s") else ""))
    lines = [f"rite run {result['cycle']}: {len(result['steps'])} step(s)"
             + (f", ${result['cost_usd']:.2f}" if result["cost_usd"] else "")]
    for s in result["steps"]:
        lines.append(f"  {s['n']}. {s['prompt']} — {s['seconds']}s" + ("" if s["changed"] else " (nothing changed)"))
    stop = result["stop"]
    lines.append(f"stopped: {stop['reason']} — {stop['detail']}")
    if advice(stop, result["cycle"]):
        lines.append(f"next: {advice(stop, result['cycle'])}")
    if result.get("notify_error"):
        lines.append(result["notify_error"])
    for item in result.get("look_at") or []:
        lines.append(f"worth a look: {item['id']} — {item['why']}"
                     + (": " + "; ".join(item["criteria"]) if item["criteria"] else ""))
    for note in result.get("dropped") or []:
        lines.append(f"dropped finding ({note.get('item') or '—'}): {note.get('text')}")
    wt = result.get("worktree")
    if wt:
        lines.append(f"ran in {wt['path']} on {wt['branch']}: {wt['ahead']} commit(s) not here yet — {wt['land']}")
    if result["open_decisions"]:
        lines.append(f"decisions waiting: {', '.join(result['open_decisions'])} (/rite:decide)")
    return "\n".join(lines)
