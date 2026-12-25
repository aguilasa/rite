"""`rite serve`: a read-only board of the cycles, served over HTTP to a single-page app (board.html).

Open (live) and closed (archived) cycles, each with its tasks and fixes in the columns of the markdown
views, and each item's markdown. Every request reads the state from disk again. One thing is written:
the answer to a queued decision (`POST /api/decision`), recorded and committed as `rite decision answer`
does — only on a board bound to loopback, and only from the page it served (its token). A watcher polls the state files and pushes a Server-Sent Event when they change,
so an open page follows `rite finish`, `mark`, `archive`… run elsewhere. Polling by `os.stat`, not
inotify: stdlib only, the same on every system, and a few dozen stats a second cost nothing.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import queue
import secrets
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import config, decisions as decisionsmod, gitutil, ops, phase, render_md
from .config import FIX_STATUSES, OPEN_FIX_STATUSES, SEVERITIES, TASK_STATUSES
from .model import Cycle, Project, RiteError, display

PAGE = Path(__file__).resolve().parent / "board.html"
PING_SECONDS = 15
TOKEN_MARK = b"__RITE_TOKEN__"
MAX_BODY = 16 * 1024
# a port taken (or refused) means "try the next one"; 10048/10013 are their Windows codes
_PORT_TAKEN = {errno.EADDRINUSE, errno.EACCES, 10048, 10013}

TASK_COLUMNS = ("id", "title", "phase", "type", "depends_on", "status", "done_on", "reviewed_on", "review")
FIX_COLUMNS = ("id", "title", "origin", "severity", "status", "done_on")


def _tokens(usage) -> dict | None:
    """What a step read and wrote, from the usage `claude -p` reports."""
    if not isinstance(usage, dict):
        return None
    num = lambda k: int(usage.get(k) or 0)  # noqa: E731
    return {"input": num("input_tokens") + num("cache_creation_input_tokens") + num("cache_read_input_tokens"),
            "cached": num("cache_read_input_tokens"), "output": num("output_tokens")}


def _event_text(e: dict) -> str:
    """One line for what the driver did between steps."""
    kind = e.get("event")
    if kind == "decision":
        return f"asked {e.get('id')} ({e.get('kind')}) about {e.get('item')}"
    if kind == "verify":
        ran = ", ".join(f"{r.get('id')} {r.get('verdict')}" for r in e.get("ran") or []) or "nothing to run"
        opened = "".join(f"; {o.get('red')} red again: opened {o.get('id')}" for o in e.get("opened") or [])
        return f"verified closed fixes: {ran}{opened}"
    if kind == "control":
        return f"{e.get('id')}: {len(e.get('weak') or [])} criterion(s) passed before the work too"
    if kind == "note":
        return f"{e.get('kind') or 'note'}: {e.get('text')}"
    if kind == "second-review":
        return f"second review of {e.get('item')}"
    if kind == "answered":
        return (f"applied {e.get('id')}: {e.get('answer')} (answered while a step ran)" if not e.get("skipped")
                else f"dropped the queued answer to {e.get('id')}: {e.get('skipped')}")
    if kind == "salvage":
        kept = ", ".join(f"{k.get('item')} in {k.get('sha')}" for k in e.get("kept") or [])
        return ("kept what the stopped step left" + (f": {kept}" if kept else "")
                + (f"; {len(e.get('unknown') or [])} file(s) left for the user" if e.get("unknown") else ""))
    if kind == "stash":
        return f"files left by {e.get('whose')} in {e.get('repo')}: stashed"
    return str(kind)


STAGES = (("execute", ("execute", "execute-phase", "execute-batch")), ("review", ("review", "review-all", "second-review")),
          ("fix", ("fix", "fix-all")), ("phase review", ("review-phase",)))


def _rail(cycle: Cycle, steps: list[dict], current: dict | None, only_phase: str | None) -> dict | None:
    """Where a phase is on its way — execute, review, fix, the phase's review — from the cycle's state:
    `done`, `now` (a step runs it), `todo` (work waits there) or `—` (nothing for it to do)."""
    from . import run as runmod
    from .stats import items_in
    phases = [p for p in phase.phases(cycle) if only_phase is None or p == only_phase]
    at = str(current["phase"]) if current and current.get("phase") else next(
        (p for p in phases if not runmod.review_file(cycle, p).is_file()), None)
    if at is None:
        return None
    tasks, fixes = items_in(cycle, [at])
    waits = {"execute": any(t.status in ("pending", "in-progress", "blocked") for t in tasks),
             "review": any(t.status == "done" and t.fields.get("reviewed_on") == "pending" for t in tasks),
             "fix": any(f.status in ("pending", "in-progress") for f in fixes),
             "phase review": not runmod.review_file(cycle, at).is_file()}
    ran = {s.get("command") for s in steps if str(s.get("phase")) == at}
    stages = []
    for name, commands in STAGES:
        state = ("now" if current and current.get("command") in commands else "todo" if waits[name]
                 else "done" if ran & set(commands) or name == "execute" and tasks or name == "phase review" else "—")
        stages.append({"name": name, "state": state})
    return {"phase": at, "stages": stages, "phases": phases}


def _run_summary(entries: list[dict]) -> dict:
    steps = [e for e in entries if e.get("event") == "step"]
    stop = next((e for e in reversed(entries) if e.get("event") == "stop"), None)
    return {"id": entries[0].get("run"), "started_at": entries[0].get("at"), "steps": len(steps),
            "seconds": round(sum(float(e.get("seconds") or 0) for e in steps)),
            "cost_usd": round(sum(float(e.get("cost_usd") or 0) for e in steps), 2),
            "stop": stop.get("reason") if stop else "interrupted", "detail": stop.get("detail") if stop else ""}


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class Board:
    """What the handler serves and the watcher compares: cycles read from ``root`` on each call."""

    def __init__(self, root: Path, poll: float = 1.0, show_activity: bool = True):
        # what a step runs and says may quote the project: served to this machine, or when asked to
        self.show_activity = show_activity
        self.root = root
        self.poll = poll
        self.stopped = threading.Event()
        self.watching = threading.Event()  # set once the watcher holds its first snapshot
        self._subscribers: set[queue.Queue] = set()
        self._lock = threading.Lock()

    def project(self) -> Project:
        return Project(config.load(self.root))

    def cycle_dirs(self, project: Project) -> list[tuple[Path, bool]]:
        """[(folder, archived)]: live cycles first, then the archive."""
        return ([(p, False) for p in project._cycle_dirs(project.cycles_root)]
                + [(p, True) for p in project.archived_dirs()])

    # --- what the API returns ------------------------------------------------
    def cycles(self) -> dict:
        project = self.project()
        out: dict = {"open": [], "closed": []}
        for path, archived in self.cycle_dirs(project):
            entry: dict = {"folder": display(project.root, path), "name": path.name, "archived": archived}
            try:
                cycle = project.load_cycle(path, archived=archived)
            except RiteError as exc:
                entry["error"] = str(exc)
            else:
                counts = {s: 0 for s in ("pending", "in-progress", "done", "blocked", "skipped")}
                for t in cycle.tasks:
                    counts[t.status] = counts.get(t.status, 0) + 1
                entry |= {"name": cycle.name, "prefix": cycle.prefix, "seq": cycle.seq, "tasks": counts | {"total": len(cycle.tasks)},
                          "open_fixes": sum(1 for f in cycle.fixes if f.status in OPEN_FIX_STATUSES)}
                if not archived:
                    entry["run"] = self.run(project, cycle, brief=True)
                    entry["decisions"] = len(self.decisions(project, cycle))
            out["closed" if archived else "open"].append(entry)
        return out

    def find(self, folder: str) -> tuple[Project, Cycle]:
        """The cycle whose folder is ``folder`` — only among the listed ones, never a free path."""
        project = self.project()
        for path, archived in self.cycle_dirs(project):
            if display(project.root, path) == folder:
                return project, project.load_cycle(path, archived=archived)
        raise LookupError(f"no cycle at {folder!r}")

    @staticmethod
    def _run_root(project: Project, name: str) -> Path | None:
        """The checkout the cycle's last run worked in, when that is not this one and still exists."""
        from . import run as runmod
        return runmod.run_root(project, name)

    def view(self, project: Project, cycle: Cycle) -> tuple[Project, Cycle, dict | None]:
        """Where to read a cycle from. A run in a checkout of its own commits there: until it lands,
        this checkout's items are behind, and the page would show nothing moving."""
        from . import run as runmod
        root = self._run_root(project, cycle.name) if not cycle.archived else None
        if root is None:
            return project, cycle, None
        try:
            info = runmod.worktree_info(project, cycle)
            if not info:
                return project, cycle, None
            inside = Project(config.load(root))
            there = inside.resolve_cycle(cycle.name)
            # a step that started an item has not committed yet: its state is on disk there only
            dirty = gitutil.run(root, "status", "--porcelain", "--",
                                there.path.relative_to(root).as_posix()).splitlines()
            if not info.get("ahead") and not dirty:
                return project, cycle, None
            return inside, there, {"branch": info["branch"], "ahead": info["ahead"], "uncommitted": len(dirty),
                                   "land": info["land"], "path": str(root)}
        except Exception:  # noqa: BLE001 — a checkout half gone: show this one
            return project, cycle, None

    def cycle(self, folder: str) -> dict:
        home, mine = self.find(folder)
        project, cycle, viewing = self.view(home, mine)
        fix_fields = [f.fields for f in cycle.fixes]
        derived = {"depends_on": lambda t: t.depends_on,
                   "review": lambda t: render_md.review_status(t.fields, fix_fields)}
        # `exec`: the task's place in the order it runs (the cycle's `order`, then the number)
        tasks = [{**{k: derived[k](t) if k in derived else t.fields.get(k) for k in TASK_COLUMNS}, "exec": n}
                 for n, t in enumerate(cycle.tasks)]
        fixes = [{k: f.fields.get(k) for k in FIX_COLUMNS} for f in cycle.fixes]
        return {"name": cycle.name, "prefix": cycle.prefix, "folder": folder, "archived": cycle.archived,
                "phases": phase.phases(cycle), "tasks": tasks, "fixes": fixes, "viewing": viewing,
                # every value a filter can take, also those no item of this cycle has yet
                "vocab": {"tasks": {"type": [str(t) for t in project.cfg["vocab"]["task_types"]],
                                    "status": list(TASK_STATUSES), "review": list(render_md.REVIEW_STATES)},
                          "fixes": {"severity": list(SEVERITIES), "status": list(FIX_STATUSES)}},
                # the queue is answered here, and a run reads the answers when it starts again
                "decisions": self.decisions(home, mine), "run": self.run_now(project, cycle)}

    def run_of(self, folder: str) -> dict:
        """Only the run of a cycle: what the page asks for each time the step under way says something."""
        project, cycle, _ = self.view(*self.find(folder))
        return {"folder": folder, "run": self.run_now(project, cycle)}

    def run_now(self, project: Project, cycle: Cycle) -> dict | None:
        """The run, and for the step under way what it is doing and the commits it made so far."""
        from . import live, run as runmod
        out = self.run(project, cycle)
        current = out and out.get("current")
        if not current:
            return out
        with contextlib.suppress(Exception):  # noqa: BLE001 — the step shows without its details
            seen = live.read(runmod.run_dir(project), cycle.name)
            if seen and (seen.get("run"), seen.get("n")) == (out["id"], current["n"]):
                if not self.show_activity:
                    seen = {k: v for k, v in seen.items() if k not in ("activity", "text", "agents")} | {"hidden": True}
                current["live"] = seen
        commits = []
        for name, head in (current.get("heads") or {}).items():
            where = (out.get("repos") or {}).get(name)
            if not (where and head and Path(where).is_dir()):
                continue
            with contextlib.suppress(Exception):  # noqa: BLE001
                from . import gitutil
                log = gitutil.run(Path(where), "log", "--format=%h%x09%s", "--max-count=40", f"{head}..HEAD", check=False)
                commits += [{"repo": name, "hash": line.split("\t", 1)[0], "subject": line.split("\t", 1)[-1]}
                            for line in log.splitlines() if line.strip()]
        current["commits"] = commits
        return out

    @staticmethod
    def decisions(project: Project, cycle: Cycle) -> list[dict]:
        """The questions that wait for the user, here and in the run's own checkout, with the answer
        queued for each while a step runs."""
        from . import run as runmod
        try:
            return [{k: d.get(k) for k in ("id", "item", "kind", "question", "options", "recommended", "context",
                                           "asked_at", "in_run", "queued")}
                    for d in runmod.decisions_view(project, cycle)]
        except RiteError:
            return []

    @staticmethod
    def run(project: Project, cycle: Cycle, brief: bool = False) -> dict | None:
        """The last `rite run` of the cycle, from its journal: what runs now, each step with what
        happened around it, the limits in force, why it stopped and what lets it go on, and the runs
        before it. None when the cycle was never driven. ``brief``: only what a list of cycles shows."""
        from . import run as runmod, state
        try:
            entries = runmod.read_journal(project, cycle)
            lock = runmod.run_dir(project) / f"run-{cycle.name}.lock"
        except Exception:  # noqa: BLE001 — the board shows the cycle whatever the journal is
            return None
        runs: list[list[dict]] = []
        for e in entries:
            if e.get("event") == "start":
                runs.append([])
            if runs:
                runs[-1].append(e)
        if not runs:
            return None
        last = runs[-1]
        start = last[0]
        stop = next((e for e in reversed(last) if e.get("event") == "stop"), None)
        owner = state._owner(lock) if lock.exists() else None
        running = stop is None and owner is not None and (os.name != "posix" or state._alive(owner))
        steps, events, current = [], [], None
        for e in last[1:]:
            kind = e.get("event")
            if kind == "step-start":
                current = {k: e.get(k) for k in ("n", "command", "args", "phase", "why", "prompt", "model", "at", "heads",
                                                 "units")}
            elif kind == "step":
                current = None
                steps.append({k: e.get(k) for k in (
                    "n", "command", "phase", "why", "prompt", "seconds", "cost_usd", "turns", "changed", "at",
                    "closed", "opened", "denied", "audit", "generated", "killed", "check_errors", "timed_out", "is_error", "exit_code")}
                    | {"usage": _tokens(e.get("usage")), "result": str(e.get("result") or "")[-1500:], "events": []})
            elif kind not in ("stop", "step-pid"):
                event = {"at": e.get("at"), "event": kind, "text": _event_text(e), "item": e.get("item") or e.get("id")}
                events.append(event | {"step": steps[-1]["n"] if steps else None})
                if steps:
                    steps[-1]["events"].append(event)
        cost = round(sum(float(s["cost_usd"] or 0) for s in steps), 2)
        out = {"id": start.get("run"), "started_at": start.get("at"), "running": running,
               "current": current if stop is None else None,  # not running and no stop: it died in this step
               "phase": start.get("phase"), "cost_usd": cost, "steps": steps if not brief else len(steps),
               "stop": {"reason": stop.get("reason"), "detail": stop.get("detail"), "at": stop.get("at")} if stop else None,
               "total_cost_usd": round(sum(float(e.get("cost_usd") or 0) for e in entries if e.get("event") == "step"), 2)}
        if brief:
            return out
        out |= {"limits": start.get("limits") or {}, "gate": start.get("gate"), "pid": start.get("pid"),
                "bash": start.get("bash"), "sandbox": start.get("sandbox"),
                "worktree": start.get("worktree"), "repos": start.get("repos") or {}, "events": events, "now": ops.now(),
                "advice": runmod.advice(stop, cycle.name) if stop else "",
                "previous": [_run_summary(r) for r in reversed(runs[:-1])][:20]}
        if start.get("worktree"):
            with contextlib.suppress(Exception):  # the checkout may be gone: the panel still shows the rest
                info = runmod.worktree_info(project, cycle)
                if info:
                    out["worktree"] = {**start["worktree"], "ahead": info.get("ahead"), "land": info.get("land")}
        with contextlib.suppress(Exception):  # noqa: BLE001
            out["rail"] = _rail(cycle, steps, current if running else None, start.get("phase"))
            others = runmod.other_steps(project, cycle)
            out["estimate"] = {k: v for k, v in runmod.estimate(cycle, entries, start.get("phase"), others).items()
                               if k in ("steps", "low_usd", "high_usd", "basis", "low_s", "high_s", "partial",
                                        "time_basis")}
            if current is not None and stop is None:
                current["expected_s"] = runmod.expected(cycle, current, entries, others)
            if not running:  # what would run next, were it started again: read from the state, costs nothing
                acked = {str(e.get("phase")) for e in entries if e.get("event") == "stop" and e.get("reason") == "gate"}
                nxt = runmod.next_step(cycle, gate=start.get("gate") or "human", acked=acked,
                                       only_phase=start.get("phase"))
                out["next"] = ({"prompt": nxt["prompt"], "why": nxt["why"]} if nxt["kind"] == "step"
                               else {"stop": nxt["reason"], "why": nxt["detail"]})
        if not running:  # what a finished run asks the user to read; measured, so not while files move
            with contextlib.suppress(Exception):
                from . import risk
                weak = runmod.weak_criteria(project, cycle)
                out["look_at"] = [{"id": r["id"], "score": r["score"], "why": "; ".join(r["reasons"]),
                                   "criteria": weak.get(r["id"], [])}
                                  for r in risk.cycle_risk(project, cycle, weak)["tasks"]
                                  if r["score"] >= risk.LOOK or r["id"] in weak]
            out["dropped"] = [{"item": n.get("item"), "text": n.get("text"), "at": n.get("at")}
                              for n in runmod.notes(project, cycle, "dropped")]
        return out

    def item(self, folder: str, item_id: str) -> dict:
        project, cycle, _ = self.view(*self.find(folder))
        item = cycle.by_id().get(item_id)
        if item is None:
            raise LookupError(f"no item {item_id!r} in {folder!r}")
        _, body, error = item.read_md()
        return {"id": item.id, "title": item.title, "kind": item.kind, "status": item.status,
                "severity": item.fields.get("severity"), "folder": folder, "cycle": cycle.name,
                "path": display(project.root, item.path), "markdown": body, "error": error}

    # --- live updates ----------------------------------------------------------
    def answer(self, folder: str, decision_id: str, answer: str, note: str = "") -> dict:
        """Answer a queued decision from the page, where it is: this checkout, the run's own checkout,
        or the queue the run answers from when the step under way ends."""
        from . import run as runmod
        project, cycle = self.find(folder)
        done = runmod.answer_decision(project, cycle, decision_id, answer=answer, note=note)
        self.publish({"folders": [folder], "run": [], "cycles": False})
        return {k: done.get(k) for k in ("id", "item", "answer", "note", "unblocked", "commit", "where", "queued",
                                         "land")}

    def snapshot(self) -> dict[str, tuple]:
        """{folder: fingerprint} — (mtime, size) of the state files and the item files of each cycle."""
        project = self.project()
        out = {}
        try:  # the journal and the lock of `rite run` live in the git folder: a step shows as it ends
            from . import run as runmod
            journal_dir = runmod.run_dir(project)
        except Exception:  # noqa: BLE001
            journal_dir = None
        for path, _ in self.cycle_dirs(project):
            files = [path / project.progress_state, path / project.fixes_state]
            files += [file for _, file, _ in project.item_files(path)]
            files.append(path / "decisions.json")
            run_files = ([journal_dir / f"run-{path.name}{end}" for end in (".jsonl", ".lock", ".live.json")]
                         if journal_dir else [])
            there = self._run_root(project, path.name) if journal_dir else None
            if there:  # the run's own checkout: its items are the ones that move
                with contextlib.suppress(Exception):  # noqa: BLE001
                    inside = Project(config.load(there))
                    twin = inside.root / path.relative_to(project.root)
                    files += [twin / inside.progress_state, twin / inside.fixes_state, twin / "decisions.json"]
                    files += [file for _, file, _ in inside.item_files(twin)]
            # two fingerprints: the cycle's state, and the run's own files, which change every second
            out[display(project.root, path)] = (tuple((f.name, *_stat(f)) for f in files),
                                                tuple((f.name, *_stat(f)) for f in run_files))
        return out

    def watch(self) -> None:
        """Compare snapshots every ``poll`` seconds and tell the subscribers what changed. Never dies:
        a file caught mid-write or a broken rite.toml is reported and tried again on the next round."""
        previous, delay = None, 0.0
        while not self.stopped.wait(delay):
            delay = self.poll
            try:
                current = self.snapshot()
            except Exception as exc:  # noqa: BLE001 — the watcher must outlive any bad read
                print(f"rite serve: watcher: {exc}", file=sys.stderr)
                continue
            if previous is not None:
                part = lambda snap, f, i: (snap.get(f) or (None, None))[i]  # noqa: E731
                both = current.keys() | previous.keys()
                folders = sorted(f for f in both if part(current, f, 0) != part(previous, f, 0))
                runs = sorted(f for f in both if f not in folders and part(current, f, 1) != part(previous, f, 1))
                if folders or runs:  # `run`: only the run moved — the page asks for it alone
                    self.publish({"folders": folders, "run": runs, "cycles": current.keys() != previous.keys()})
            previous = current
            self.watching.set()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event: dict | None) -> None:
        with self._lock:
            for q in self._subscribers:
                q.put(event)

    def close(self) -> None:
        self.stopped.set()
        self.publish(None)  # wakes every open event stream so its thread ends


def _stat(path: Path) -> tuple:
    try:
        st = path.stat()
    except OSError:
        return (None, None)
    return (st.st_mtime_ns, st.st_size)


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"

    def log_message(self, format, *args) -> None:  # noqa: A002 — the base class names it so
        pass

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        board = self.server.board
        try:
            if url.path in ("/", "/index.html"):
                token = getattr(self.server, "token", "") if self._writable() else ""
                self._send(200, PAGE.read_bytes().replace(TOKEN_MARK, token.encode("ascii")),
                           "text/html; charset=utf-8")
            elif url.path == "/api/cycles":
                self._json(200, board.cycles())
            elif url.path == "/api/cycle":
                self._json(200, board.cycle(query.get("folder", "")))
            elif url.path == "/api/run":
                self._json(200, board.run_of(query.get("folder", "")))
            elif url.path == "/api/item":
                self._json(200, board.item(query.get("folder", ""), query.get("id", "")))
            elif url.path == "/api/info":  # who serves: `rite board-status` asks it
                self._json(200, getattr(self.server, "info", None) or {"app": "rite-board"})
            elif url.path == "/api/events":
                self._events()
            else:
                self._json(404, {"error": f"not found: {url.path}"})
        except LookupError as exc:
            self._json(404, {"error": str(exc.args[0])})
        except (RiteError, config.ConfigError, OSError, ValueError) as exc:
            # a state file caught mid-write: the page retries
            self._json(503, {"error": str(exc)})

    def _writable(self) -> bool:
        """Answers are taken only by a board bound to loopback: one open on the network stays read-only."""
        return self.server.server_address[0] in LOCAL_HOSTS

    def _trusted(self) -> str | None:
        """Why a write is refused, or None. The token is the page's own: another site's page cannot read
        it, and its custom header makes the browser ask (a preflight this server never grants) before
        sending. Host and Origin must be this server's, against DNS rebinding."""
        if not self._writable():
            return "this board is not bound to loopback: it is read-only"
        token = getattr(self.server, "token", "")
        if not token or not secrets.compare_digest(self.headers.get("X-Rite-Token", ""), token):
            return "missing or wrong token: answer from the board's own page"
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if self.headers.get("Host", "") not in hosts:
            return "unexpected Host"
        origin = self.headers.get("Origin")
        if origin and origin.removeprefix("http://") not in hosts:
            return "unexpected Origin"
        return None

    def do_POST(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        if url.path != "/api/decision":
            self._json(404, {"error": f"not found: {url.path}"})
            return
        refused = self._trusted()
        if refused:
            self._json(403, {"error": refused})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if not 0 < length <= MAX_BODY or self.headers.get_content_type() != "application/json":
            self._json(400, {"error": f"a JSON body of at most {MAX_BODY} bytes"})
            return
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("not an object")
            fields = {k: str(body.get(k) or "") for k in ("folder", "id", "answer", "note")}
        except ValueError as exc:
            self._json(400, {"error": f"bad JSON: {exc}"})
            return
        try:
            done = self.server.board.answer(fields["folder"], fields["id"], fields["answer"], fields["note"])
        except LookupError as exc:
            self._json(404, {"error": str(exc.args[0])})
        except RiteError as exc:
            text = str(exc)
            self._json(409 if "already answered" in text else 400, {"error": text})
        except (gitutil.GitError, OSError, config.ConfigError) as exc:
            self._json(409, {"error": str(exc)})
        else:
            self._json(200, done)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _events(self) -> None:
        board = self.server.board
        q = board.subscribe()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while not board.stopped.is_set():
                try:
                    event = q.get(timeout=PING_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")  # keeps the connection open; a closed tab fails here
                else:
                    if event is None:
                        break
                    self.wfile.write(f"event: change\ndata: {json.dumps(event)}\n\n".encode("utf-8"))
                self.wfile.flush()
        except OSError:
            pass  # the tab went away
        finally:
            board.unsubscribe(q)


class _Server(ThreadingHTTPServer):
    # Linux only: there SO_REUSEADDR still refuses a port something listens on and only skips the
    # TIME_WAIT left by closed connections (a restart would otherwise land on 3001). On Windows it lets
    # a second server take a listening port, and on BSD/macOS bind 127.0.0.1 under someone's wildcard.
    allow_reuse_address = sys.platform.startswith("linux")
    daemon_threads = True
    board: Board


def bind(host: str, port: int, tries: int = 100) -> _Server:
    """A server on the first free port from ``port`` on: 3000 taken → 3001, 3002…"""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    server_class = type("_BoundServer", (_Server,), {"address_family": family})
    last = min(port + max(tries, 1), 65536)
    for candidate in range(port, last):
        try:
            return server_class((host, candidate), _Handler)
        except OSError as exc:
            if exc.errno not in _PORT_TAKEN:
                raise
    raise RiteError(f"no free port in {port}–{last - 1} on {host}")


def url_of(server: _Server) -> str:
    host, port = server.server_address[:2]
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{f'[{host}]' if ':' in host else host}:{port}/"


def serve(root: Path, *, host: str = "127.0.0.1", port: int | None = None, tries: int = 100, poll: float = 1.0,
          open_browser: bool = True, as_json: bool = False, restart: bool = False, show_activity: bool = False,
          if_stale: bool = False) -> int:
    """Serve until Ctrl+C (or SIGTERM). The socket listens once ``bind`` returns, so the browser opens
    on a ready server; the URL is printed first, for whoever runs this in the background.

    ``restart`` stops every board of ``root`` first and takes the port the stopped one had (open tabs
    reconnect by themselves). ``if_stale``: a board of this rite already serving ``root`` is reported
    and kept — no second one —; one of another rite (an older install) is restarted."""
    from . import boardproc
    restarted = []
    if restart or if_stale:
        found = boardproc.running(root)
        current = [b for b in found if b["current"]]
        if if_stale and not restart and current:
            b = current[0]
            print(json.dumps({"url": b["url"], "port": b["port"], "already_running": True, "pid": b["pid"]})
                  if as_json else f"rite board: {b['url']}  (already running, pid {b['pid']})", flush=True)
            return 0
        for b in found:
            boardproc.stop(b)
            restarted.append({"pid": b["pid"], "version": b.get("version")})
        if port is None:
            port = next((b["port"] for b in found if b.get("port")), None)
    board = Board(root, poll, show_activity=show_activity or host in LOCAL_HOSTS)
    server = bind(host, 3000 if port is None else port, tries)
    server.board = board
    server.token = secrets.token_urlsafe(24)
    url = url_of(server)
    server.info = boardproc.identity(root, host=host, port=server.server_address[1], url=url)
    boardproc.register(server.info)
    if restarted:
        note = ", ".join(f"pid {r['pid']} (rite {r['version'] or 'checkout'})" for r in restarted)
    print(json.dumps({"url": url, "port": server.server_address[1], "restarted": restarted}) if as_json
          else f"rite board: {url}  (Ctrl+C to stop)" + (f"; stopped {note}" if restarted else ""), flush=True)
    _term_is_interrupt()
    threading.Thread(target=board.watch, name="rite-board-watch", daemon=True).start()
    if open_browser:
        try:
            opened = webbrowser.open(url)
        except Exception:  # noqa: BLE001 — no browser is not a reason to stop serving
            opened = False
        if not opened:
            print(f"rite serve: could not open a browser; open {url}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        board.close()
        server.server_close()
        boardproc.unregister(root, server.info["pid"])
    return 0


def _term_is_interrupt() -> None:
    """SIGTERM — how `rite serve --restart` stops a board — ends it as Ctrl+C does, so its registry
    goes too. Only in the main thread (a test serving from a thread keeps its own handlers)."""
    import signal
    if hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread():
        def stop(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop)
