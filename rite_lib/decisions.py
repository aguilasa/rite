"""The decision queue of a cycle: questions only the user answers, kept until they do.

A run with nobody to ask (`--queue`, `rite run`) cannot stop for a question and must not guess one that
is the user's alone: deferring a fix, turning a gap into a task, touching a guarded path. It records
the question here instead, blocks the item that waits on it, and goes on with the rest. The user
answers later (`rite decision answer`, `/rite:decide`); the answer unblocks the item, and `rite context`
hands it to whoever works the item next.

``decisions.json`` sits next to the cycle's state and is written the same way (`state.edit`).
"""

from __future__ import annotations

import re
from pathlib import Path

from . import state
from .config import CLOSED_FIX_STATUSES
from .model import Cycle, Item, Project, RiteError, display

FILE = "decisions.json"
KEY = "decisions"
ID_TEMPLATE = "DEC-{prefix}-{n:03}"
ID_RE = re.compile(r"^DEC-(?P<prefix>.+)-(?P<n>\d+)$")


def path_of(cycle: Cycle) -> Path:
    return cycle.path / FILE


def _new(cycle: Cycle) -> dict:
    return {"schema": state.SCHEMA, "cycle": cycle.name, "next": 1, KEY: []}


def load(cycle: Cycle) -> list[dict]:
    """The cycle's decisions, oldest first; none when the file is not there."""
    try:
        data = state.read(path_of(cycle))
    except FileNotFoundError:
        return []
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    return [d for d in data.get(KEY) or [] if isinstance(d, dict)]


def open_of(cycle: Cycle) -> list[dict]:
    return [d for d in load(cycle) if d.get("status") == "open"]


def for_item(cycle: Cycle, item_id: str) -> list[dict]:
    return [d for d in load(cycle) if d.get("item") == item_id]


def find(cycle: Cycle, decision_id: str) -> dict:
    for d in load(cycle):
        if d.get("id") == decision_id:
            return d
    raise RiteError(f"{decision_id} is not a decision of cycle {cycle.name}")


def unblock_command(decision_id: str, cycle: Cycle) -> str:
    """What a blocked fix names as its exit test: passes once the decision is answered."""
    return f'sh "$RITE_HOME/bin/rite" decision check {decision_id} --cycle {cycle.name}'


def _commit(project: Project, cycle: Cycle, paths: list[Path], verb: str, decision_id: str) -> str | None:
    from . import gitutil, ops
    if cycle.local or not gitutil.is_repo(project.root):
        return None
    existing = [p for p in dict.fromkeys(paths) if p.exists()]
    return gitutil.commit_paths(project.root, existing,
                                ops.bookkeeping_message(project, verb, decision_id, cycle=cycle))


def _blockable(item: Item) -> bool:
    return item.status not in (*CLOSED_FIX_STATUSES, "skipped")


def new(project: Project, cycle: Cycle, *, question: str, options: list[str], recommended: str | None = None,
        item_id: str | None = None, kind: str = "", source: str = "", context: str = "", block: bool = False,
        commit: bool = True) -> dict:
    """Queue a question. With ``block`` the item it is about is marked blocked until the answer."""
    from . import ops
    question = " ".join(question.split())
    options = [" ".join(o.split()) for o in options if o and o.strip()]
    if not question:
        raise RiteError("a decision needs --question")
    if len(options) < 2 or len(set(options)) != len(options):
        raise RiteError("a decision needs at least two different --option values: one option is not a question")
    recommended = " ".join(recommended.split()) if recommended else None
    if recommended and recommended not in options:
        raise RiteError(f"--recommended {recommended!r} is not one of the options: {', '.join(map(repr, options))}")
    item = None
    if item_id:
        item = cycle.by_id().get(item_id)
        if item is None:
            raise RiteError(f"{item_id} is not an item of cycle {cycle.name}")
    if block and item is None:
        raise RiteError("--block needs --item: the item that waits on the answer")
    if block and not _blockable(item):
        raise RiteError(f"{item.id} has status {item.status!r}: a closed item waits on nothing")
    made: dict = {}

    def change(data: dict) -> None:
        n = int(data.get("next") or 1)
        entry = {"id": ID_TEMPLATE.format(prefix=cycle.prefix, n=n), "status": "open", "item": item_id,
                 "kind": kind.strip() or None, "question": question, "options": options,
                 "recommended": recommended, "context": context.strip() or None,
                 "source": source.strip() or None, "blocks": bool(block), "asked_at": ops.now(),
                 "answer": None, "note": None, "answered_at": None}
        data["next"] = n + 1
        data.setdefault(KEY, []).append(entry)
        made.update(entry)
    try:
        state.edit(path_of(cycle), change, _new(cycle))
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    paths = [path_of(cycle)]
    if block and item.status != "blocked":
        fix = item.kind == "fix"
        ops.mark(project, cycle, item, "blocked", reason=f"awaits decision {made['id']}: {question}",
                 unblocked_by=unblock_command(made["id"], cycle) if fix else "", commit=False)
        paths += [item.path, cycle.progress_state_path, cycle.fixes_state_path, cycle.progress_path,
                  cycle.fixes_path]
    sha = _commit(project, cycle, paths, "ask", made["id"]) if commit else None
    return {**made, "cycle": cycle.name, "commit": sha, "file": display(project.root, path_of(cycle))}


def answer(project: Project, cycle: Cycle, decision_id: str, *, answer: str, note: str = "",
           commit: bool = True) -> dict:
    """Record the user's answer; an item the decision blocked goes back to pending."""
    from . import ops
    answer = " ".join(answer.split())
    if not answer:
        raise RiteError("an answer needs --answer: one of the options, or the user's own words")
    current = find(cycle, decision_id)
    if current.get("status") != "open":
        raise RiteError(f"{decision_id} is already answered: {current.get('answer')!r}")
    done: dict = {}

    def change(data: dict) -> None:
        for d in data.get(KEY) or []:
            if d.get("id") == decision_id:
                d.update(status="answered", answer=answer, note=note.strip() or None, answered_at=ops.now())
                done.update(d)
    try:
        state.edit(path_of(cycle), change)
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    paths = [path_of(cycle)]
    unblocked = None
    item = cycle.by_id().get(str(done.get("item")))
    # the item goes back to the queue only while this decision is the one it waits on
    waits = item is not None and item.status == "blocked" and not any(
        d.get("blocks") and d.get("id") != decision_id for d in open_of(cycle) if d.get("item") == item.id)
    if done.get("blocks") and waits:
        ops.mark(project, cycle, item, "pending", reason=f"decision {decision_id}: {answer}", commit=False)
        paths += [item.path, cycle.progress_state_path, cycle.fixes_state_path, cycle.progress_path,
                  cycle.fixes_path]
        unblocked = item.id
    sha = _commit(project, cycle, paths, "decide", decision_id) if commit else None
    return {**done, "cycle": cycle.name, "unblocked": unblocked, "commit": sha,
            "file": display(project.root, path_of(cycle))}


def in_options(decision: dict) -> bool:
    """Whether the answer is one of the options offered (False: the user's own words)."""
    return decision.get("answer") in (decision.get("options") or [])


def render(decision: dict) -> str:
    head = f"{decision['id']} [{decision['status']}]" + (f" {decision['item']}" if decision.get("item") else "")
    lines = [f"{head} — {decision['question']}"]
    for option in decision.get("options") or []:
        mark = " (recommended)" if option == decision.get("recommended") else ""
        lines.append(f"  - {option}{mark}")
    if decision.get("context"):
        lines.append(f"  context: {decision['context']}")
    if decision.get("status") == "answered":
        lines.append(f"  answer: {decision['answer']}" + (f" — {decision['note']}" if decision.get("note") else ""))
    return "\n".join(lines)
