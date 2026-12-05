"""What a step of `rite run` is doing while it does it.

Why: a step is one headless session that may take an hour, and `--output-format json` says nothing
until it ends — the board showed a spinner and a clock. With `stream-json` the session prints each
message as it happens; this reads them and keeps a small file the board serves: the last actions,
the subagents at work, turns and tokens, the time of the last output. The raw stream is kept beside
the journal for whoever needs to see exactly what a step did.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from pathlib import Path

from . import ops

KEEP_ACTIVITY = 15   # the last actions shown
KEEP_RUNS = 5        # runs whose raw streams are kept
CUT = 160            # an action's text: a command, a path, a description
AGENT_TOOLS = ("Agent", "Task")


def live_path(run_dir: Path, cycle_name: str) -> Path:
    return run_dir / f"run-{cycle_name}.live.json"


def stream_dir(run_dir: Path, cycle_name: str) -> Path:
    return run_dir / f"run-{cycle_name}"


def read(run_dir: Path, cycle_name: str) -> dict | None:
    try:
        data = json.loads(live_path(run_dir, cycle_name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _brief(name: str, given) -> str:
    """One line for a tool call: what it runs, reads or writes."""
    given = given if isinstance(given, dict) else {}
    for key in ("command", "file_path", "path", "pattern", "description", "skill", "url", "query", "prompt"):
        if given.get(key):
            text = " ".join(str(given[key]).split())
            return text if len(text) <= CUT else text[:CUT - 1] + "…"
    return ""


class Live:
    """Fed the lines of one session's stream; writes what it adds up to, at most once a second."""

    def __init__(self, run_dir: Path, cycle_name: str, run_id: str, n: int, *, every: float = 1.0):
        self.path = live_path(run_dir, cycle_name)
        self.every = every
        self.state: dict = {"run": run_id, "n": n, "started_at": ops.now(), "session_id": None, "model": None,
                            "turns": 0, "output_tokens": 0, "context_tokens": 0, "tools": 0,
                            "last_output_at": None, "text": "", "activity": [], "agents": [], "denied": []}
        self._agents: dict[str, dict] = {}
        self._tasks: dict[str, str] = {}  # the subagents the session started, by task id
        self.killed: list[str] = []  # those stopped before they reported: the session ended over them
        self._written = 0.0
        self.result: dict | None = None
        self.raw = None
        folder = stream_dir(run_dir, cycle_name)
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            self.raw = (folder / f"{run_id}-{n:02d}.jsonl").open("w", encoding="utf-8", newline="\n")
            _prune(folder, run_id)
        self.write(force=True)

    # --- reading the stream ---------------------------------------------------------------
    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        if self.raw:
            with contextlib.suppress(OSError, ValueError):
                self.raw.write(line + "\n")
                self.raw.flush()
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        s = self.state
        s["last_output_at"] = ops.now()
        kind = msg.get("type")
        if kind is None and "result" in msg:  # `--output-format json`: the one object is the result
            kind = "result"
        if kind == "system" and msg.get("subtype") == "init":
            s["session_id"], s["model"] = msg.get("session_id"), msg.get("model")
        elif kind == "assistant":
            self._assistant(msg)
        elif kind == "user":
            self._user(msg)
        elif kind == "system" and msg.get("subtype") == "task_started" and msg.get("task_type") == "local_agent":
            self._tasks[str(msg.get("task_id"))] = str(msg.get("description") or "")
        elif kind == "system" and msg.get("subtype") == "task_notification":
            self._agents.pop(str(msg.get("tool_use_id")), None)
            task = str(msg.get("task_id"))
            if msg.get("status") == "stopped" and task in self._tasks:
                self.killed.append(str(msg.get("summary") or self._tasks[task] or task))
        elif kind == "result":
            self.result = msg
            self._agents.clear()
        s["agents"] = list(self._agents.values())
        self.write()

    def _assistant(self, msg: dict) -> None:
        s = self.state
        parent = msg.get("parent_tool_use_id")
        message = msg.get("message") if isinstance(msg.get("message"), dict) else {}
        usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        s["output_tokens"] += int(usage.get("output_tokens") or 0)
        if not parent:
            s["turns"] += 1
            s["context_tokens"] = sum(int(usage.get(k) or 0) for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        by = self._agents.get(str(parent), {}).get("description") if parent else None
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and not parent and str(block.get("text") or "").strip():
                text = " ".join(str(block["text"]).split())
                s["text"] = text if len(text) <= 400 else text[:399] + "…"
            elif block.get("type") == "tool_use":
                name = str(block.get("name"))
                given = block.get("input") if isinstance(block.get("input"), dict) else {}
                s["tools"] += 1
                s["activity"] = [*s["activity"], {"at": ops.now(), "tool": name, "text": _brief(name, given),
                                                  "by": by}][-KEEP_ACTIVITY:]
                if name in AGENT_TOOLS:
                    self._agents[str(block.get("id"))] = {
                        "description": str(given.get("description") or given.get("subagent_type") or "agent")[:CUT],
                        "type": given.get("subagent_type"), "since": ops.now()}

    def _user(self, msg: dict) -> None:
        message = msg.get("message") if isinstance(msg.get("message"), dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                self._agents.pop(str(block.get("tool_use_id")), None)

    # --- the file the board reads ---------------------------------------------------------
    def write(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._written < self.every:
            return
        self._written = now
        tmp = self.path.with_suffix(".tmp")
        with contextlib.suppress(OSError):
            tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)

    def close(self) -> None:
        """The step ended: its live file goes, its raw stream stays."""
        if self.raw:
            with contextlib.suppress(OSError):
                self.raw.close()
        with contextlib.suppress(OSError):
            self.path.unlink()


def _prune(folder: Path, keep: str) -> None:
    """Keep the streams of the last runs only: they are large and nobody reads old ones."""
    by_run: dict[str, list[Path]] = {}
    for path in folder.glob("*.jsonl"):
        by_run.setdefault(path.name.rsplit("-", 1)[0], []).append(path)
    old = sorted((r for r in by_run if r != keep), key=lambda r: max(p.stat().st_mtime for p in by_run[r]))
    for run in old[:max(0, len(old) - (KEEP_RUNS - 1))]:
        for path in by_run[run]:
            with contextlib.suppress(OSError):
                path.unlink()


def forget(run_dir: Path, cycle_name: str) -> None:
    """Remove everything kept for a cycle's runs besides the journal."""
    with contextlib.suppress(OSError):
        live_path(run_dir, cycle_name).unlink()
    shutil.rmtree(stream_dir(run_dir, cycle_name), ignore_errors=True)
