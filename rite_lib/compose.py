"""Composite subcommands: one CLI call where a command used to spend five turns.

Each of these answers a whole question of the rite (*what do I work on?*, *what must I read?*,
*is it green?*, *what else mentions this?*, *record it*) instead of a step of it. Why: a turn costs
the whole context, so the ceremony around the work was measured as a third of an invocation's cost.
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Callable

from . import check as checkmod, decisions as decisionsmod, gitutil, markdown, ops, selection, views
from .config import DEFAULTS, NO_COMMIT
from .model import Cycle, Item, Project, RiteError, display, resolve_link
from .naming import as_list

CODE_SPAN = re.compile(r"`([^`]+)`")
# a list item: the marker, then a space — `**Bold prose**` opens with a star and is no bullet
BULLET = re.compile(r"^\s*[-*+]\s")


# --- shared helpers ------------------------------------------------------------
def _cycle_digest(project: Project, cycle: Cycle) -> dict:
    """What `rite.toml` says that changes how an item is worked on — no prose, no defaults to re-read."""
    cfg = project.cfg
    return {
        "languages": {k: cfg["project"][k] for k in ("docs_language", "code_language", "commit_language",
                                                         "session_language")},
        "link_style": cfg.link_style,
        "read_only": list(cfg["guards"]["read_only"]),
        "generated": [{"paths": g.get("paths"), "generator": g.get("generator"), "check": g.get("check")}
                      for g in cfg["guards"]["generated"]],
        "gates": list(cfg["gates"]["global"]),
        "never_stage": list(cfg["commit"]["never_stage"]),
        "push": cfg["commit"]["push"],
        "serialized_resources": [r.get("name") for r in cfg["resources"]["serialized"]],
        "limits": dict(cfg["limits"]),
        "context_kb": cfg["output"]["context_kb"],
    }


def _item_facts(project: Project, item: Item) -> dict:
    f = item.fields
    return {
        "id": item.id, "kind": item.kind, "path": display(project.root, item.path),
        "title": item.title, "status": item.status, "type": f.get("type"), "phase": f.get("phase"),
        "severity": f.get("severity"), "origin": f.get("origin"), "repo": project.repo_of(item),
        "source_of_truth": f.get("source_of_truth"), "files": f.get("files") or [],
        "resources": f.get("resources") or [], "depends_on": item.depends_on,
        **({"repo_dir": project.work_dir(item).as_posix()} if project.multi_repo else {}),
    }


def _repo_kb(root: Path) -> int | None:
    """Rough size of a repository, from git's own count — cheap on any size."""
    if not gitutil.is_repo(root):
        return None
    out = gitutil.run(root, "count-objects", "-v", check=False)
    total = 0
    for line in out.splitlines():
        key, _, value = line.partition(":")
        if key.strip() in ("size", "size-pack") and value.strip().isdigit():
            total += int(value.strip())
    return total


# --- begin ---------------------------------------------------------------------
def begin(project: Project, *, kind: str, cycle_name: str | None, item_id: str | None,
          claim: bool = True) -> dict:
    """Resolve cycle and item, take the item, and hand back everything the first turn needed.

    Idempotent: an item already in progress is returned unchanged, so a resumed run does not rewrite
    files or add a second log line. A review is the exception: each begin restarts `review_started_at`,
    since a review cut short is redone from scratch. ``claim=False`` takes nothing: a run that only
    plans must not make its item the one the next run resumes first.
    """
    cycle = project.resolve_cycle(cycle_name)
    index = cycle.by_id()
    if item_id:
        if item_id not in index:
            raise RiteError(f"{item_id} is not an item of cycle {cycle.name}")
        item = index[item_id]
        if item.kind != ("task" if kind in ("task", "review") else "fix"):
            raise RiteError(f"{item_id} is a {item.kind}, not a {kind}")
        unmet = selection.unmet_deps(item, index)
        reason = "named explicitly"
        if unmet:
            raise RiteError(f"{item_id} waits for {', '.join(unmet)}")
    else:
        pick = {"task": selection.next_task, "fix": selection.next_fix,
                "review": selection.next_review}[kind](cycle)
        item, reason = pick.item, pick.reason
        if item is None:
            return {"cycle": cycle.name, "kind": kind, "item": None, "reason": reason,
                    "blocked_by": pick.blocked_by, "decisions": decisions(project)}
    taken = False
    if claim and kind in ("task", "fix") and item.status == "pending":
        ops.mark(project, cycle, item, "in-progress")
        taken = True
    elif claim and kind == "review" and item.status == "done" and item.fields.get("reviewed_on") == "pending":
        ops.mark_review_started(project, cycle, item)  # the start of `review_s`
        taken = True
    repo_dir = project.work_dir(item)
    return {
        "cycle": cycle.name, "kind": kind, "reason": reason, "taken": taken,
        "paths": {
            "cycle": display(project.root, cycle.path),
            "progress": display(project.root, cycle.progress_path),
            "fixes": display(project.root, cycle.fixes_path),
            "progress_state": display(project.root, cycle.progress_state_path),
            "fixes_state": display(project.root, cycle.fixes_state_path),
            "profile": display(project.root, cycle.profile_path),
            "profile_exists": cycle.profile_path.is_file(),
            "pitfalls": display(project.root, cycle.pitfalls_path),
            "plan": cycle.meta.get("plan"),
        },
        "prefix": cycle.prefix, "ticket": cycle.ticket, "local": cycle.local,
        **project.layout(),
        "item": _item_facts(project, item),
        "commit": ops.commit_refs(project, cycle, item),
        "config": _cycle_digest(project, cycle),
        "repo_kb": _repo_kb(repo_dir),
        "decisions": decisions(project),
        "next_step": f"rite context {item.id} --json",
    }


def decisions(project: Project) -> dict:
    """`[decisions]`: whether the commands end by asking their open decisions, recommended first."""
    return {"recommend": bool(project.cfg["decisions"]["recommend"])}


# --- context -------------------------------------------------------------------
def _slice_anchor(text: str, anchor: str) -> tuple[int, int] | None:
    """(first line, last line) of the anchored heading and everything under it, 1-based inclusive."""
    lines = text.splitlines()
    # (line index, level, slug, number): the slugs `rite anchors` and `check` use
    heads = [(n - 1, level, slug, num) for n, level, _, slug, num in markdown.anchored_headings(text)]
    want = anchor.lstrip("#").strip()
    start = level = None
    for i, lvl, slug, num in heads:
        if want and (slug == want or (num and num == want.rstrip("."))):
            start, level = i, lvl
            break
    if start is None:  # explicit anchors (<a id="5.2">) sit on their own line
        for i, line in enumerate(lines):
            if re.search(rf'(?:name|id)=["\']{re.escape(want)}["\']|\{{#{re.escape(want)}\}}', line):
                start = i
                level = next((lvl for j, lvl, _, _ in heads if j >= i), 2)
                break
    if start is None:
        return None
    end = len(lines)
    for i, lvl, _, _ in heads:
        if i > start and lvl <= level:
            end = i
            break
    return start + 1, end


def _pitfall_entries(text: str, terms: list[str]) -> list[str]:
    """Entries of the pitfalls file that mention one of the terms; entries are headings or bullets."""
    if not text.strip() or not terms:
        return []
    blocks, current = [], []
    for line in text.splitlines():
        if markdown._HEADING_RE.match(line) or (line.startswith(("- ", "* ")) and current):
            if current:
                blocks.append("\n".join(current).strip())
            current = [line]
        else:
            current.append(line)
    if current:
        blocks.append("\n".join(current).strip())
    lowered = [t.lower() for t in terms if t]
    return [b for b in blocks if b and any(t in b.lower() for t in lowered)]


def _plan_part(project: Project, item: Item) -> dict:
    sot = str(item.fields.get("source_of_truth") or "")
    if not sot:
        return {"name": "source_of_truth", "text": "", "note": "the item declares none"}
    path, anchor = resolve_link(project.root, item.path, sot)
    rel = display(project.root, path)
    if not path.is_file():
        return {"name": rel, "text": "", "note": f"{rel} does not exist"}
    text = path.read_text(encoding="utf-8", errors="replace")
    span = _slice_anchor(text, anchor) if anchor else None
    if span is None:
        head = "\n".join(text.splitlines()[:80])
        note = (f"anchor #{anchor} not found; first 80 lines shown — read on with "
                f"`sed -n '1,200p' {rel}`") if anchor else f"whole file; slice it with `sed -n` if long"
        return {"name": rel, "text": head, "note": note, "anchor": anchor}
    first, last = span
    body = "\n".join(text.splitlines()[first - 1:last])
    return {"name": f"{rel}#{anchor}", "text": body, "lines": [first, last], "file": rel,
            "note": f"section and its subsections (`sed -n '{first},{last}p' {rel}` for the same text)"}


def _shares(parts: list[dict], budget: int) -> list[int]:
    """Budget per part, smallest first: everyone gets an equal share, and what a small part does not
    use goes to the bigger ones. Why: a 26 KB item file once ate the whole budget and left its plan
    section and its profile rules at zero bytes — the cut has to hurt the biggest part, not the rest."""
    sizes = [len(((p.get("text") or "")).encode("utf-8")) for p in parts]
    shares = [0] * len(parts)
    remaining, left = budget, len(parts)
    for index in sorted(range(len(parts)), key=lambda i: sizes[i]):
        share = remaining // left if left else 0
        shares[index] = min(sizes[index], share)
        remaining -= shares[index]
        left -= 1
    return shares


def context(project: Project, *, item_id: str, cycle_name: str | None = None) -> dict:
    """Everything one item needs read, sliced: the item, its plan section, the profile's rules for it,
    and the pitfalls that mention its files, type or phase. Deterministic for the same inputs."""
    cycle, item = project.find_item(item_id, project.resolve_cycle(cycle_name) if cycle_name else None)
    parts: list[dict] = [{"name": display(project.root, item.path), "text": item.body.strip()}]
    parts.append(_plan_part(project, item))

    if cycle.profile_path.is_file():
        profile = cycle.profile_path.read_text(encoding="utf-8", errors="replace")
        rel = display(project.root, cycle.profile_path)
        for key in ("confirmed_decisions", "gates", "generated_artifacts"):
            found = markdown.first_section(profile, project.section_titles(key))
            if found and found[1].strip():
                parts.append({"name": f"{rel} § {found[0]}", "text": found[1].strip()})
        phase = item.fields.get("phase")
        checks = markdown.first_section(profile, project.section_titles("phase_checks"))
        if checks and phase is not None:
            label = project.section_title("phase_label")
            labels = checkmod.label_pattern(project.section_titles("phase_label"))
            wanted = [b for b in re.split(r"(?m)^(?=#{3,6}\s|\s*[-*]\s+\*\*)", checks[1])
                      if re.search(rf"(?i)\b{labels}s?\s+{re.escape(str(phase))}\b", b)]
            if wanted:
                parts.append({"name": f"{rel} § {checks[0]} ({label} {phase})",
                              "text": "\n".join(w.strip() for w in wanted)})
    terms = [*(str(f) for f in (item.fields.get("files") or [])),
             str(item.fields.get("type") or ""), project.repo_of(item) or "",
             *(f"{label} {item.fields.get('phase')}" for label in project.section_titles("phase_label"))]
    if cycle.pitfalls_path.is_file():
        entries = _pitfall_entries(cycle.pitfalls_path.read_text(encoding="utf-8", errors="replace"), terms)
        if entries:
            parts.append({"name": f"{display(project.root, cycle.pitfalls_path)} (matching entries)",
                          "text": "\n\n".join(entries)})

    if item.kind == "fix":  # a repair of a repair: what was tried before it, so the same is not tried again
        index, chain, origin = cycle.by_id(), [], str(item.fields.get("origin") or "")
        while origin in index and index[origin].kind == "fix" and origin not in {c.id for c in chain}:
            chain.append(index[origin])
            origin = str(index[origin].fields.get("origin") or "")
        if chain:
            parts.append({"name": f"earlier repairs {item.id} stands on (read their commits before repeating one)",
                          "text": "\n".join(f"- {f.id} [{f.status}] {f.title} — commit "
                                            f"{f.fields.get('done_commit') or 'none'} — {display(project.root, f.path)}"
                                            for f in reversed(chain))})
    # what the user decided about this item, and what still waits on them: the decisions asked about
    # it, and those its document names (a block on a decision asked about no item in particular)
    named = set(re.findall(r"\bDEC-[A-Za-z0-9]+-\d+\b", item.path.read_text(encoding="utf-8", errors="replace")))
    asked = [d for d in decisionsmod.load(cycle) if d.get("item") == item.id or d.get("id") in named]
    if asked:
        parts.append({"name": f"{display(project.root, decisionsmod.path_of(cycle))} (decisions on {item.id}: "
                              "an answer is the user's choice, carried out as written: a new task asked for is a new "
                              "task the item points at, an answer that cannot be followed is asked again — "
                              "DECISIONS.md § Answers)",
                      "text": "\n".join(decisionsmod.render(d) for d in asked)})

    budget = int(project.cfg["output"]["context_kb"]) * 1024
    used, cut = 0, []
    for part, room in zip(parts, _shares(parts, budget)):
        text = part.get("text") or ""
        if len(text.encode("utf-8")) > room:
            keep = text.encode("utf-8")[:room].decode("utf-8", "ignore")
            dropped = len(text.encode("utf-8")) - len(keep.encode("utf-8"))
            part["text"] = keep
            part["truncated_bytes"] = dropped
            where = part.get("file") or part["name"].split(" §")[0].split("#")[0]
            part["read_rest"] = f"sed -n '{part.get('lines', [1, 1])[0]},$p' {where}"
            cut.append({"part": part["name"], "bytes": dropped, "command": part["read_rest"]})
        used += len(part["text"].encode("utf-8"))
    return {"id": item.id, "cycle": cycle.name, "repo": project.repo_of(item), "item": _item_facts(project, item),
            "parts": parts, "bytes": used, "budget": budget, "truncated": cut}


def render_context(data: dict) -> str:
    lines = [f"# context {data['id']} ({data['bytes'] // 1024} KB of {data['budget'] // 1024} KB)"]
    for part in data["parts"]:
        lines += ["", f"## {part['name']}"]
        if part.get("note"):
            lines.append(f"<!-- {part['note']} -->")
        if part.get("text"):
            lines.append(part["text"])
        if part.get("truncated_bytes"):
            lines.append(f"<!-- {part['truncated_bytes']} bytes cut; rest: {part['read_rest']} -->")
    return "\n".join(lines)


# --- gates ---------------------------------------------------------------------
def gate_commands(body: str) -> list[str]:
    """Commands a Gates section lists, one per bullet's code span. Never from a table: a table under
    Gates was measured to be a catalogue of tools — placeholders, emulator runs, a writer — and every
    item runs its gates before it closes."""
    out = []
    for line in body.splitlines():
        if BULLET.match(line):
            span = CODE_SPAN.search(line)
            if span:
                out.append(span.group(1).strip())
    return out


def profile_gates(project: Project, cycle: Cycle) -> list[str]:
    """Commands the profile's gates section lists."""
    if not cycle.profile_path.is_file():
        return []
    found = markdown.first_section(cycle.profile_path.read_text(encoding="utf-8", errors="replace"),
                                   project.section_titles("gates"))
    return gate_commands(found[1]) if found else []


def gates(project: Project, *, cycle_name: str | None, item_id: str | None, tail: int = 20) -> dict:
    _refuse_nested("gates")
    cycle = project.resolve_cycle(cycle_name)
    item = None
    if item_id:
        _, item = project.find_item(item_id, cycle)
    where = project.work_dir(item)
    commands = [*project.cfg["gates"]["global"], *profile_gates(project, cycle)]
    shell = project_shell(project)
    results = []
    for command in commands:
        run = _run_one(command, where, tail, shell)
        results.append({"command": command, "exit_code": run["exit_code"], "passed": run["exit_code"] == 0,
                        "output": run["output"], "truncated": run["truncated"]})
    return {"cycle": cycle.name, "item": item.id if item else None,
            "where": display(project.root, where), "shell": shell_name(shell), "gates": results,
            "passed": all(r["passed"] for r in results), "count": len(results)}


# --- reproduce -----------------------------------------------------------------
SHELL_ERRORS = (126, 127)  # the shell could not run the command at all: not found, not executable
# a path a failed command could not open: `ls: cannot access 'x'`, `head: cannot open 'x' for reading`,
# `python: can't open file 'x'`, node's `ENOENT: …, open 'x'` — quoted; `grep: x: No such file…` — bare
_GONE = ("No such file or directory", "ENOENT")
_GONE_QUOTED = re.compile(r"""(?:cannot access|can't open file|cannot open|ENOENT\b[^'"\n]*?)\s*['"\u2018]"""
                          r"""([^'"\u2019\n]+)['"\u2019]""")
_GONE_BARE = re.compile(r"""(?:^|[:\s])([^\s:'"]+):\s*No such file or directory""")


def _missing_paths(output: str, where: Path) -> list[str]:
    """Paths a failed command reports it could not find and that are indeed absent from ``where``:
    evidence citing a file of someone's scratch copy fails the same before and after a repair."""
    found: list[str] = []
    for line in output.splitlines():
        if not any(g in line for g in _GONE):
            continue
        match = _GONE_QUOTED.search(line) or _GONE_BARE.search(line)
        if not match or match.group(1) in found:
            continue
        try:
            gone = not (where / match.group(1)).exists()
        except OSError:
            gone = True
        if gone:
            found.append(match.group(1))
    return found


def _fenced(body: str) -> list[list[str]]:
    """The lines of each fenced block of a section."""
    blocks, current = [], None
    for line in body.splitlines():
        if markdown._FENCE_RE.match(line):
            if current is None:
                current = []
            else:
                blocks.append(current)
                current = None
        elif current is not None:
            current.append(line)
    return blocks


_HEREDOC = re.compile(r"""(?<!<)<<(?!<)-?\s*(['"]?)([A-Za-z_][\w-]*)\1""")


def _continued(line: str) -> str:
    """A line that goes on a command: the `> ` prompt a copied bash session shows is not part of it."""
    line = line.rstrip()
    return line[2:] if line.startswith("> ") else line


_NOTED = re.compile(r"\s{2,}(?:->|=>|→|⇒)\s.*$")


def _shell_lines(body: str) -> tuple[list[str], list[str], list[str], list[str]]:
    """Commands (`$ ` lines inside fences), every other line of those fences (the recorded output),
    the commands a heredoc left open, and the commands written without a `$ ` prompt.

    A command goes on over a line ending in a backslash and over the body of each heredoc it opens, up
    to its delimiter — one command, run whole. Why: run line by line, `python - <<'EOF'` got no body
    and a continued `for` loop half its text; exit 2 read like a reproduced symptom. A heredoc with no
    closing delimiter is not run at all: half a command measures nothing.

    A line without `$ ` that ends in a backslash is a command written without its prompt, not output:
    it and its continuation lines are `unprompted`. Why: `$ R=…` then `comm -13 \\` on the next line
    ran only the assignment — exit 0, no output, read as a symptom gone."""
    commands, recorded, broken, unprompted = [], [], [], []
    for block in _fenced(body):
        i = 0
        while i < len(block):
            stripped = block[i].strip()
            i += 1
            if not stripped.startswith("$"):
                if stripped.endswith("\\"):
                    command = stripped
                    while command.endswith("\\") and i < len(block):
                        command += "\n" + _continued(block[i])
                        i += 1
                    unprompted.append(command)
                elif stripped:
                    recorded.append(block[i - 1].rstrip())
                continue
            # `$ cmd  -> exit 0` / `$ cmd  ->  42`: a result noted on the command's own line, the way
            # `rite reproduce` prints one. Run as written, `->` redirects into a file named after the result
            command = _NOTED.sub("", stripped[1:].strip())
            if not command:
                continue
            while command.endswith("\\") and i < len(block):
                command += "\n" + _continued(block[i])
                i += 1
            closed = True
            for m in _HEREDOC.finditer(command):
                delimiter, body_lines = m.group(2), []
                while i < len(block) and _continued(block[i]).strip() != delimiter:
                    body_lines.append(_continued(block[i]))
                    i += 1
                if i == len(block):
                    closed = False
                    break
                command += "\n" + "\n".join([*body_lines, delimiter])
                i += 1
            (commands if closed else broken).append(command)
    return commands, recorded, broken, unprompted


def evidence_commands(text: str, evidence: list[str] | None = None,
                      verification: list[str] | None = None) -> dict:
    """Where a fix says how to see its symptom: `$ ` lines of the fenced Evidence, else of the
    Verification, else code spans of the Verification's bullets. None of those: not runnable.

    ``evidence`` and ``verification`` are the titles `[sections]` accepts (the defaults when None).
    `source` names the kind of section whatever the language; `heading` is the title found. `why`
    tells the empty cases apart: `no_section` (neither title is there — `looked_for` lists them; a
    title mismatch, not a clean fix; `near` lists headings that begin with one), `no_command` (a
    section is there, with nothing to run), `unterminated` (a heredoc never closed; `broken`) or
    `unprompted` (a command continued on lines without `$ `, so what would run is not what was meant)."""
    evidence = evidence or as_list(DEFAULTS["sections"]["evidence"])
    verification = verification or as_list(DEFAULTS["sections"]["verification"])
    found_evidence = markdown.first_section(text, evidence)
    found_verification = markdown.first_section(text, verification)
    commands, recorded, broken, unprompted = _shell_lines(found_evidence[1] if found_evidence else "")
    if broken:
        return {"source": "Evidence", "heading": found_evidence[0], "why": "unterminated", "broken": broken,
                "commands": [], "recorded": recorded}
    if unprompted:
        return {"source": "Evidence", "heading": found_evidence[0], "why": "unprompted",
                "unprompted": unprompted, "commands": [], "recorded": recorded}
    if commands:
        return {"source": "Evidence", "heading": found_evidence[0], "why": "ok", "commands": commands,
                "recorded": recorded}
    body = found_verification[1] if found_verification else ""
    commands, _, broken, unprompted = _shell_lines(body)
    if broken:
        return {"source": "Verification", "heading": found_verification[0], "why": "unterminated",
                "broken": broken, "commands": [], "recorded": recorded}
    if unprompted:
        return {"source": "Verification", "heading": found_verification[0], "why": "unprompted",
                "unprompted": unprompted, "commands": [], "recorded": recorded}
    if not commands:
        commands = [span.group(1).strip() for line in body.splitlines()
                    if BULLET.match(line) for span in [CODE_SPAN.search(line)] if span]
    if commands:
        return {"source": "Verification", "heading": found_verification[0], "why": "ok",
                "commands": commands, "recorded": recorded}
    if found_evidence or found_verification:
        return {"source": None, "heading": None, "why": "no_command", "commands": [], "recorded": recorded}
    return {"source": None, "heading": None, "why": "no_section", "looked_for": [*evidence, *verification],
            "near": markdown.near_headings(text, [*evidence, *verification]), "commands": [],
            "recorded": recorded}


def _export(repo: Path, into: Path, rev: str = "HEAD") -> None:
    """A copy of HEAD (or ``rev``), for evidence that writes files: `git archive`, unpacked."""
    import io
    import tarfile
    data = subprocess.run(["git", "archive", "--format=tar", rev], cwd=repo, capture_output=True,
                          check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(into, filter="data")
        else:  # Python before 3.11.4
            tar.extractall(into)


def find_bash() -> list[str] | None:
    """Bash, as Claude Code runs it — Git Bash on Windows. Gates and evidence are written and tried in
    that shell, so `grep 'a  b' f` must mean there what it meant when it was written; cmd.exe would
    pass the quotes as text. None: no bash found."""
    import shutil
    if os.name != "nt":
        return [found, "-c"] if (found := shutil.which("bash")) else None
    candidates = [os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")]
    git = shutil.which("git")
    if git:  # <Git>/cmd/git.exe or <Git>/mingw64/bin/git.exe; never WSL's System32 bash
        for root in Path(git).resolve().parents[:3]:
            candidates += [root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return [str(candidate), "-c"]
    return None


def project_shell(project: Project) -> list[str] | None:
    """The shell `[gates].shell` names: `bash` (default; the platform's own shell when there is none)
    or `system` (cmd.exe on Windows, sh elsewhere), for gates written for cmd.exe."""
    return None if project.cfg["gates"]["shell"] == "system" else find_bash()


def shell_name(shell: list[str] | None) -> str:
    return Path(shell[0]).stem if shell else "system"


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a command and whatever it started: a shell's children outlive the shell."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        proc.kill()


# a launcher path of one installed version: `~/.claude/plugins/cache/<marketplace>/rite/0.15.0` (#10)
_PINNED_CLI = ops.PINNED_CLI


def unpin_cli(command: str) -> tuple[str, list[str]]:
    """``command`` with each Rite install of a version no longer on disk swapped for the running one.

    Why: a reviewer wrote the resolved cache path of its own version into the Evidence; after an
    upgrade that path is gone, and the evidence ran a CLI that is not there. A path still on disk is
    left alone: it is what was written, and it still runs."""
    swapped = []

    def swap(m: re.Match) -> str:
        if Path(os.path.expanduser(m.group(0))).exists():
            return m.group(0)
        swapped.append(f"{m.group(0)} -> {ops.PLUGIN_ROOT}")
        return str(ops.PLUGIN_ROOT)

    return _PINNED_CLI.sub(swap, command), swapped


# a block that runs Rite's own checks again: `rite verify` in a Verification ran the same block,
# which ran `rite verify`, until thousands of processes (#35)
NESTED = "RITE_IN_BLOCK"
_REENTRANT = re.compile(r"\brite(?:\.py)?[\"']?\s+(verify|reproduce|gates|control)\b")
_TMP_PREFIXES = ("rite-block-", "rite-reproduce-", "rite-control-")


def reentrant(commands: list[str]) -> str | None:
    """The Rite check one of ``commands`` runs (`verify`, `reproduce`, `gates`, `control`), or None."""
    for command in commands:
        found = _REENTRANT.search(command)
        if found:
            return found.group(1)
    return None


# `grep -c` prints 0 and exits 1 when nothing matches: an absence check written bare fails exactly
# when it holds, and reopened correct fixes as red again (#38)
_LAST_COMMAND = re.compile(r"(?:;|&&|\|\|)")
_GREP_COUNT = re.compile(r"^\s*[ef]?grep\b.*\s(?:-[a-zA-Z]*c[a-zA-Z]*|--count)(?:\s|$)")
BARE_COUNT_ADVICE = ("grep -c of an absence prints 0 and exits 1 when it holds; "
                     "write `test \"$(… | grep -c …)\" -eq 0`")


def bare_count(command: str) -> bool:
    """Whether ``command`` ends on a `grep -c` whose exit is the command's own, outside `test`/`[ ]`/`$( )`."""
    if "$(" in command or "`" in command or "\n" in command.strip():
        return False
    last = _LAST_COMMAND.split(command)[-1]
    stage = last.split("|")[-1]
    return bool(_GREP_COUNT.match(stage))


def _refuse_nested(what: str) -> None:
    if os.environ.get(NESTED):
        raise RiteError(f"a Verification or Evidence block runs `rite {what}`: a block checks the product, "
                        "it does not run Rite's checks again (it would run itself without end)")


def _block_env() -> dict:
    return {**os.environ, "RITE_HOME": str(ops.PLUGIN_ROOT), NESTED: "1"}


def _prune_tmp(days: float = 1.0) -> None:
    """Remove the temp folders of blocks killed before their cleanup ran, older than ``days``."""
    import shutil
    import tempfile
    import time
    limit = time.time() - days * 86400
    with contextlib.suppress(OSError):
        for entry in os.scandir(tempfile.gettempdir()):
            if entry.name.startswith(_TMP_PREFIXES) and entry.is_dir(follow_symlinks=False):
                with contextlib.suppress(OSError):
                    if entry.stat(follow_symlinks=False).st_mtime < limit:
                        shutil.rmtree(entry.path, ignore_errors=True)


def _run_one(command: str, where: Path, tail: int, shell: list[str] | None = None, *,
             timeout: float | None = None, cap_bytes: int | None = None) -> dict:
    """Run one command and keep its output: the tail when it passes, else up to ``cap_bytes`` of its
    end (`truncated` when cut). Past ``timeout`` seconds the command and its children are killed:
    `timed_out`, no exit code, the output so far."""
    import tempfile
    import time
    run = ([*shell, command], False) if shell else (command, True)
    # a file, not a pipe: a child left in the background keeps a pipe open, and reading it to its
    # end waited forever; nor does an endless output pile up in memory
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
             else {"start_new_session": True})
    started = time.monotonic()
    with tempfile.TemporaryFile() as out:
        # stdin closed: a heredoc arrives one line at a time, and `python -` would wait on it forever
        proc = subprocess.Popen(run[0], shell=run[1], cwd=where, stdout=out, stderr=out,
                                stdin=subprocess.DEVNULL, env=_block_env(), **group)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            proc.wait()
        except BaseException:  # interrupted: the command runs in a session of its own and would outlive us
            _kill_tree(proc)
            raise
        seconds = round(time.monotonic() - started, 1)
        output, clipped, size = _read_capped(out, cap_bytes)
    code = None if timed_out else proc.returncode
    return _result(command, where, output, clipped, size, code, timed_out, seconds, tail)


def _read_capped(fh, cap_bytes: int | None) -> tuple[str, bool, int]:
    """(text, clipped, size) of an output file: up to ``cap_bytes`` of its end, a cut line dropped."""
    size = fh.seek(0, os.SEEK_END)
    fh.seek(max(0, size - cap_bytes) if cap_bytes else 0)
    raw = fh.read()
    output = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
    clipped = len(raw) < size
    if clipped and "\n" in output:
        output = output.split("\n", 1)[1]  # a line cut in half is noise
    return output, clipped, size


def _result(command: str, where: Path, output: str, clipped: bool, size: int, code: int | None,
            timed_out: bool, seconds: float, tail: int, *, shell_error: bool = False) -> dict:
    lines = output.splitlines()
    return {"command": command, "exit_code": code, "shell_error": shell_error or code in SHELL_ERRORS,
            "timed_out": timed_out, "seconds": seconds, "output_bytes": size,
            "missing_path": _missing_paths(output, where) if code else [],
            "output": "\n".join(lines[-tail:]) if code == 0 else output,
            "truncated": clipped or (code == 0 and len(lines) > tail)}


def _run_block(commands: list[str], where: Path, tail: int, shell: list[str], *,
               timeout: float | None = None, cap_bytes: int | None = None) -> list[dict]:
    """Run the commands of one Evidence block in **one** bash, under `set -u`, each with its own
    output and exit code (#28).

    Why: each line in its own shell lost what the line before set — `S=$(mktemp -d)` then
    `cd "$S"` ran `cd ""` and the next command wrote into the real tree. One script keeps variables
    and `cd`; `set -u` turns a variable that is still unset into an error (`shell_error`) instead of
    an empty string. Each command runs as `{ cmd\\n} >k.out 2>&1; echo $? >k.code` in that shell. A
    command whose code was never written ended the script (an `exit`, an unset variable) or was
    running at the timeout; the ones after it are `not_run`. ``timeout`` is for the whole block."""
    import shutil
    import tempfile
    import time
    tmp = Path(tempfile.mkdtemp(prefix="rite-block-"))
    try:
        here = tmp.as_posix()
        script = ["set -u"]
        for k, command in enumerate(commands):
            script.append(f"{{ {command}\n}} >'{here}/{k}.out' 2>&1 </dev/null; echo $? >'{here}/{k}.code'")
        (tmp / "block.sh").write_text("\n".join(script) + "\n", encoding="utf-8", newline="\n")
        group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                 else {"start_new_session": True})
        started_wall, started = time.time(), time.monotonic()
        with tempfile.TemporaryFile() as stray:  # what the script itself prints, outside every command
            proc = subprocess.Popen([shell[0], f"{here}/block.sh"], cwd=where, stdout=stray, stderr=stray,
                                    stdin=subprocess.DEVNULL,
                                    env=_block_env(), **group)
            timed_out = False
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                proc.wait()
            except BaseException:  # interrupted: the block runs in a session of its own
                _kill_tree(proc)
                raise
        ended = time.monotonic()
        results, previous, stopped = [], started_wall, False
        for k, command in enumerate(commands):
            out_file, code_file = tmp / f"{k}.out", tmp / f"{k}.code"
            if stopped or not out_file.exists():
                results.append({"command": command, "exit_code": None, "shell_error": False, "timed_out": False,
                                "not_run": True, "seconds": 0.0, "output_bytes": 0, "missing_path": [],
                                "output": "", "truncated": False})
                stopped = True
                continue
            with out_file.open("rb") as fh:
                output, clipped, size = _read_capped(fh, cap_bytes)
            if code_file.exists():
                text = code_file.read_text(encoding="utf-8").strip()
                code = int(text) if text.lstrip("-").isdigit() else None
                done = code_file.stat().st_mtime
                results.append(_result(command, where, output, clipped, size, code, False,
                                       round(max(0.0, done - previous), 1), tail))
                previous = done
                continue
            # this command ended the script, or was running when the block timed out
            stopped = True
            unset = "unbound variable" in output
            code = None if timed_out else proc.returncode
            seconds = round(max(0.0, ended - started - (previous - started_wall)), 1)
            results.append(_result(command, where, output, clipped, size, code, timed_out, seconds, tail,
                                   shell_error=unset))
        return results
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _undecidable(runs: list[dict]) -> dict:
    """A fix whose evidence could not run as written has no verdict: never *stale*. A command an
    earlier one kept from running (`not_run`) leaves the block undecided too."""
    missing = list(dict.fromkeys(p for r in runs for p in r["missing_path"]))
    return {"missing_path": missing, "timed_out": any(r["timed_out"] for r in runs),
            "cannot_decide": bool(missing) or any(r["shell_error"] or r["timed_out"] or r.get("not_run")
                                                  for r in runs)}


_DECISION_CHECK = re.compile(r"\bdecision\s+check\s+\S+")


def reproduce(project: Project, *, fix_id: str | None, cycle_name: str | None, all_open: bool = False,
              tail: int = 20, scratch: bool = False, timeout: float | None = None,
              progress: Callable[[int, int, dict], None] | None = None) -> dict:
    """Run the evidence of one fix, or of every open fix of the cycle, and measure — never judge.

    Whoever calls compares the output with the recorded Evidence and writes the verdict. Fixes run
    one after the other, so a fix holding a serialized resource never shares it. An output above
    `[limits].inline_triage_max_output_kb` is cut to its tail and flagged `over_limit`: the main
    thread does not hold it; that fix goes to an agent. Runs only commands written in the
    repository's own versioned fix files — the same trust `[gates].global` has. A blocked fix runs
    its `unblocked_by` in place of its evidence: exit 0 says the environment it waited on is there.
    A fix whose command could not run as written (`shell_error`, `missing_path`) is `cannot_decide`,
    and so is one whose command outlived `timeout` (`[limits].reproduce_timeout_s`): it was killed
    with its children, `timed_out`. ``progress`` hears of each fix as soon as it is measured."""
    import shutil
    import tempfile
    _refuse_nested("reproduce")
    _prune_tmp()
    cycle = project.resolve_cycle(cycle_name)
    if all_open:
        fixes = sorted(selection.open_fixes(cycle), key=lambda f: f.n)
    elif fix_id:
        _, item = project.find_item(fix_id, cycle)
        if item.kind != "fix":
            raise RiteError(f"{fix_id} is a {item.kind}, not a fix")
        fixes = [item]
    else:
        raise RiteError("name a fix, or pass --all")
    limit_kb = project.cfg["limits"]["inline_triage_max_output_kb"]
    if timeout is None:
        timeout = project.cfg["limits"]["reproduce_timeout_s"]
    if timeout <= 0:
        raise RiteError("--timeout must be a number of seconds > 0")
    shell = project_shell(project)
    # one byte past the limit: enough to tell an output over it, never the whole of an endless one
    run_raw = functools.partial(_run_one, tail=tail, shell=shell, timeout=timeout, cap_bytes=int(limit_kb * 1024) + 1)

    def run(command: str, where: Path) -> dict:
        command, swapped = unpin_cli(command)
        result = run_raw(command, where)
        return {**result, "rewritten": swapped} if swapped else result

    def run_block(commands: list[str], where: Path) -> list[dict]:
        unpinned = [unpin_cli(c) for c in commands]
        results = _run_block([c for c, _ in unpinned], where, tail, shell, timeout=timeout,
                             cap_bytes=int(limit_kb * 1024) + 1)
        return [{**r, "rewritten": s} if s else r for r, (_, s) in zip(results, unpinned)]

    copies: dict[Path, Path] = {}
    results = []
    try:
        for fix in fixes:
            if fix.status == "blocked":
                # the evidence needs what the environment lacks; the unblock command is what decides
                command = str(fix.fields.get("unblocked_by") or "").strip()
                results.append({
                    "id": fix.id, "path": display(project.root, fix.path), "runnable": False,
                    "source": None, "heading": None, "why": "blocked", "blocked": True,
                    "unblocked_by": command or None,
                    # a wait on a decision asks Rite's own state: it runs where rite.toml is
                    "unblock": run(command, project.root if _DECISION_CHECK.search(command)
                                   else project.work_dir(fix)) if command else None,
                    "resources": fix.fields.get("resources") or [],
                    "recorded": [], "commands": [], "held_bytes": 0, "over_limit": False,
                    "missing_path": [], "timed_out": False, "cannot_decide": False,
                })
                if progress:
                    progress(len(results), len(fixes), results[-1])
                continue
            found = evidence_commands(fix.path.read_text(encoding="utf-8", errors="replace"),
                                      project.section_titles("evidence"), project.section_titles("verification"))
            nested = reentrant(found["commands"])
            if nested:  # it would run Rite's checks again, not the product's: never run, never decided
                results.append({
                    "id": fix.id, "path": display(project.root, fix.path), "runnable": False,
                    "source": found["source"], "heading": found["heading"], "why": f"runs rite {nested}",
                    "blocked": False, "resources": fix.fields.get("resources") or [],
                    "recorded": found["recorded"], "commands": [], "held_bytes": 0, "over_limit": False,
                    "missing_path": [], "timed_out": False, "cannot_decide": True,
                })
                if progress:
                    progress(len(results), len(fixes), results[-1])
                continue
            repo = project.work_dir(fix)
            where = repo
            if scratch and found["commands"]:
                if repo not in copies:
                    copies[repo] = Path(tempfile.mkdtemp(prefix="rite-reproduce-"))
                    _export(repo, copies[repo])
                where = copies[repo]
            # one bash for the block, so a line sees what the line before it set (#28); a system
            # shell ([gates].shell = "system") keeps one shell per line
            runs = run_block(found["commands"], where) if shell and found["commands"] else \
                [run(command, where) for command in found["commands"]]
            # what holding it inline would cost: a failing command's whole output, a passing one's tail
            held = sum(len(r["output"].encode("utf-8")) if r["exit_code"] == 0 else r["output_bytes"] for r in runs)
            over = held > limit_kb * 1024
            if over:
                for r in runs:
                    r["output"] = "\n".join(r["output"].splitlines()[-tail:])
                    r["truncated"] = True
            results.append({
                "id": fix.id, "path": display(project.root, fix.path), "runnable": bool(found["commands"]),
                "source": found["source"], "heading": found["heading"], "why": found["why"], "blocked": False,
                **{k: found[k] for k in ("looked_for", "near", "broken", "unprompted") if k in found},
                "resources": fix.fields.get("resources") or [],
                "recorded": found["recorded"], "commands": runs, "held_bytes": held, "over_limit": over,
                **_undecidable(runs),
            })
            if progress:
                progress(len(results), len(fixes), results[-1])
    finally:
        for copy in copies.values():
            shutil.rmtree(copy, ignore_errors=True)
    return {"cycle": cycle.name, "scratch": scratch, "limit_kb": limit_kb, "timeout_s": timeout,
            "shell": shell_name(shell), "count": len(results),
            "fixes": results}


# --- verify --------------------------------------------------------------------
def verification_commands(text: str, titles: list[str]) -> dict:
    """What a fix says turns green once it is repaired: `$ ` lines of its fenced Verification, else the
    code spans of its bullets. `why` is `ok`, `no_section`, `no_command`, `unterminated` or `unprompted`."""
    found = markdown.first_section(text, titles)
    if not found:
        return {"heading": None, "why": "no_section", "commands": []}
    commands, recorded, broken, unprompted = _shell_lines(found[1])
    if broken or unprompted:
        return {"heading": found[0], "why": "unterminated" if broken else "unprompted", "commands": []}
    if not commands:
        # a fence with no `$ ` at all: in a Verification that is the commands themselves, not an output
        # (how a real review wrote it: one ```sh block, one line)
        commands = [line.strip() for line in recorded if line.strip() and not line.lstrip().startswith("#")]
    if not commands:
        commands = [span.group(1).strip() for line in found[1].splitlines()
                    if BULLET.match(line) for span in [CODE_SPAN.search(line)] if span]
    return {"heading": found[0], "why": "ok" if commands else "no_command", "commands": commands}


def verify(project: Project, fixes: list, *, tail: int = 20, timeout: float | None = None) -> list[dict]:
    """Run the Verification of fixes already closed, at the current HEAD, and say what each shows.

    Unlike Evidence, a Verification states its own verdict: green once the fix is in. So this one
    judges — `green` (every command exits 0), `red` (one does not), `undecided` (a command could not
    run as written, or was killed past the timeout) or `none` (nothing to run). A closed fix that is
    red is a repair that did not hold, or one a later change undid."""
    _refuse_nested("verify")
    _prune_tmp()
    if timeout is None:
        timeout = project.cfg["limits"]["reproduce_timeout_s"]
    shell = project_shell(project)
    cap = int(project.cfg["limits"]["inline_triage_max_output_kb"] * 1024) + 1
    results = []
    for fix in fixes:
        found = verification_commands(fix.path.read_text(encoding="utf-8", errors="replace"),
                                      project.section_titles("verification"))
        where = project.work_dir(fix)
        commands = [unpin_cli(c)[0] for c in found["commands"]]
        nested = reentrant(commands)
        if nested:  # it would verify itself again, without end (#35)
            results.append({"id": fix.id, "path": display(project.root, fix.path), "verdict": "undecided",
                            "why": f"runs rite {nested}: a Verification checks the product, not Rite",
                            "heading": found["heading"], "commands": []})
            continue
        runs = (_run_block(commands, where, tail, shell, timeout=timeout, cap_bytes=cap) if shell and commands
                else [_run_one(c, where, tail=tail, shell=shell, timeout=timeout, cap_bytes=cap) for c in commands])
        undecided = _undecidable(runs)["cannot_decide"]
        verdict = ("none" if not runs else "undecided" if undecided
                   else "green" if all(r["exit_code"] == 0 for r in runs) else "red")
        why = found["why"]
        failed = [r for r in runs if r["exit_code"] != 0]
        if verdict == "red" and all(r["exit_code"] == 1 and r["output"].strip() == "0" and bare_count(r["command"])
                                    for r in failed):
            # the count it failed on may be the absence it checks: not a repair that did not hold (#38)
            verdict, why = "undecided", f"`{failed[0]['command']}` printed 0 and exited 1: {BARE_COUNT_ADVICE}"
        results.append({"id": fix.id, "path": display(project.root, fix.path), "verdict": verdict,
                        "why": why, "heading": found["heading"], "commands": runs})
    return results


# --- control -------------------------------------------------------------------
_TIMING = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:ms|s|sec|secs|seconds|µs|us|ns)\b")


def criteria(text: str, titles: list[str]) -> list[dict] | None:
    """The bullets of a task's Done criteria, each with the command it names (its first code span);
    None when the task has no such section."""
    found = markdown.first_section(text, titles)
    if not found:
        return None
    out = []
    for line in found[1].splitlines():
        if not BULLET.match(line):
            continue
        said = re.sub(r"^\s*[-*+]\s+(?:\[[ xX]\]\s*)?", "", line).strip()
        if not said:
            continue  # the template's empty checkbox
        span = CODE_SPAN.search(said)
        out.append({"text": said, "command": span.group(1).strip() if span else None})
    return out


def control(project: Project, task, *, tail: int = 20, timeout: float | None = None) -> dict:
    """Run a finished task's done criteria where the work is not: at the parent of its work commit, and
    at the commit itself, each in an exported copy. A criterion that exits 0 before the work, with the
    same output it gives after, would have passed with nothing done — `weak`: it measures nothing.

    `measures`: red before, green after. `changed`: green both times, the output differs (it measures
    by what it prints). `undecided`: it could not run in a bare copy (a dependency git does not hold),
    or names no command."""
    import shutil
    import tempfile
    _refuse_nested("control")
    _prune_tmp()
    if task.kind != "task" or task.status != "done":
        raise RiteError(f"{task.id}: control is for a task closed as done")
    repo = project.work_dir(task)
    sha = str(task.fields.get("done_commit") or "")
    base = gitutil.resolve(repo, f"{sha}^") if sha and sha != NO_COMMIT else None
    if not base:
        raise RiteError(f"{task.id} has no work commit with a parent to compare with (done_commit {sha or 'none'})")
    found = criteria(task.path.read_text(encoding="utf-8", errors="replace"), project.section_titles("done_criteria"))
    if timeout is None:
        timeout = project.cfg["limits"]["reproduce_timeout_s"]
    shell = project_shell(project)
    cap = int(project.cfg["limits"]["inline_triage_max_output_kb"] * 1024) + 1
    before_dir, after_dir = (Path(tempfile.mkdtemp(prefix="rite-control-")) for _ in range(2))
    plain = lambda r: _TIMING.sub("<t>", r["output"]).strip()  # noqa: E731
    results = []
    try:
        _export(repo, before_dir, base)
        _export(repo, after_dir, sha)
        for c in found or []:
            if not c["command"]:
                results.append({**c, "verdict": "undecided", "why": "names no command", "before": None, "after": None})
                continue
            command = unpin_cli(c["command"])[0]
            before, after = (_run_one(command, where, tail=tail, shell=shell, timeout=timeout, cap_bytes=cap)
                             for where in (before_dir, after_dir))
            if after["exit_code"] != 0 or after["timed_out"] or before["timed_out"]:
                verdict, why = "undecided", "does not pass in a bare copy of its own commit"
            elif before["exit_code"] != 0:
                verdict, why = "measures", "fails before the work, passes after"
            elif plain(before) == plain(after):
                verdict, why = "weak", "passes before the work, with the same output"
            else:
                verdict, why = "changed", "passes before the work, with another output"
            results.append({**c, "verdict": verdict, "why": why,
                            "before": {k: before[k] for k in ("exit_code", "output")},
                            "after": {k: after[k] for k in ("exit_code", "output")}})
    finally:
        for folder in (before_dir, after_dir):
            shutil.rmtree(folder, ignore_errors=True)
    return {"id": task.id, "path": display(project.root, task.path), "base": base, "commit": sha,
            "has_section": found is not None, "criteria": results,
            "weak": [r["text"] for r in results if r["verdict"] == "weak"]}


# --- sweep ---------------------------------------------------------------------
def sweep_targets(project: Project, cycle: Cycle) -> list[Path]:
    """The documents a change can make stale: the cycle, its profile and pitfalls, the plans, and the
    repository's own top-level markdown."""
    targets: list[Path] = []
    for base in (cycle.path, project.cfg.path("plans_dir")):
        if base.is_dir():
            targets += [p for p in sorted(base.rglob("*.md"))]
    targets += [p for p in (cycle.progress_state_path, cycle.fixes_state_path) if p.is_file()]
    for single in (cycle.profile_path, cycle.pitfalls_path, project.root / "rite.toml"):
        if single.is_file():
            targets.append(single)
    targets += sorted(p for p in project.root.glob("*.md") if p.is_file())
    seen, out = set(), []
    for path in targets:
        if path not in seen:
            seen.add(path)
            out.append(path)
    return out


def sweep(project: Project, *, terms: list[str], cycle_name: str | None, item_id: str | None = None) -> dict:
    cycle = project.resolve_cycle(cycle_name)
    cap = int(project.cfg["limits"]["sweep_hits"])
    skip = None
    if item_id:
        _, item = project.find_item(item_id, cycle)
        skip = item.path
    found = {}
    for term in terms:
        hits = []
        lowered = term.lower()
        for path in sweep_targets(project, cycle):
            if path == skip:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if lowered not in text.lower():
                continue
            for n, line in enumerate(text.splitlines(), start=1):
                if lowered in line.lower():
                    hits.append({"file": display(project.root, path), "line": n,
                                 "text": line.strip()[:160]})
                    if len(hits) >= cap:
                        break
            if len(hits) >= cap:
                break
        found[term] = {"hits": hits, "capped": len(hits) >= cap}
    return {"cycle": cycle.name, "terms": terms, "results": found,
            "files_searched": len(sweep_targets(project, cycle))}


# --- finish --------------------------------------------------------------------
def finish(project: Project, *, item_id: str, cycle_name: str | None, sha: str | None = None,
           commit: bool = True, no_repo: bool = False, reason: str = "", amend_files: bool = False) -> dict:
    """Close the item, verify the cycle and say what comes next — the three calls that ended every run."""
    cycle, item = project.find_item(item_id, project.resolve_cycle(cycle_name) if cycle_name else None)
    closed = ops.close(project, cycle, item, sha=sha, commit=commit, no_repo=no_repo, reason=reason,
                       amend_files=amend_files)
    pushed = _push_after_commit(project, item, no_repo) if closed.get("commit") else []
    cycle = project.load_cycle(cycle.path, archived=cycle.archived)
    findings = checkmod.run(project, [cycle], quick=True)
    errors = [str(f) for f in findings if f.level == "error"]
    kind = "review" if item.kind == "task" else "fix"
    pick = (selection.next_review if kind == "review" else selection.next_fix)(cycle)
    if kind == "review" and pick.item is None:
        pick = selection.next_task(cycle)
        kind = "task"
    return {"closed": closed, "check": {"errors": errors, "warnings":
                                        [str(f) for f in findings if f.level == "warn"]},
            "next": {"kind": kind, **pick.as_dict(project.root)},
            "synced": [display(project.root, p) for p in views.sync(project, cycle)],
            "pushed": pushed}


def commit_new(project: Project, *, item_id: str, cycle_name: str | None) -> dict:
    """Commit a newly created item and, under `after-each-item`, push the bookkeeping repository."""
    cycle, item = project.find_item(item_id, project.resolve_cycle(cycle_name) if cycle_name else None)
    res = ops.commit_new(project, cycle, item)
    return {**res, "pushed": _push_after_commit(project, item, True) if res.get("commit") else []}


def _push_after_commit(project: Project, item: Item, no_repo: bool) -> list[dict]:
    """`[commit].push = "after-each-item"`: push the work repository and the bookkeeping one.

    Run after `rite finish` and `rite commit-new`. A failed push is reported, never fatal: the
    commit already stands in the local history. A repository with no remote is skipped.
    """
    # a step of `rite run` never pushes: what a run with nobody watching made is sent by the user
    if project.cfg["commit"]["push"] != "after-each-item" or os.environ.get("RITE_RUN"):
        return []
    roots = [project.root] if no_repo else [project.git_root(item), project.root]
    result = []
    for root in dict.fromkeys(r.resolve() for r in roots):
        if not gitutil.is_repo(root):
            continue
        entry = {"repo": display(project.root, root) or ".", "ok": True, "error": None, "skipped": None}
        if not gitutil.has_remote(root):
            # local by design (a split layout's documents repository): nothing to push to, nothing failed
            entry["skipped"] = "no remote"
            result.append(entry)
            continue
        try:
            gitutil.push(root)
        except gitutil.GitError as e:
            entry.update(ok=False, error=str(e))
        result.append(entry)
    return result
