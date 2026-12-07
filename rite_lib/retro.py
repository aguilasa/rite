"""`rite retro-suggest` — where each lesson of a retro could go, with its evidence. Deterministic and
read-only: the retro still decides, this only replaces rereading cycles with a measured list."""

from __future__ import annotations

import re
from pathlib import Path

from . import gitutil, markdown
from .config import NO_COMMIT
from .guard import glob_regex
from .model import Cycle, Item, Project, RiteError, display
from .naming import slugify
from .stats import items_in

_ENTRY_KEY = re.compile(r"^\s*[-*]\s+(tags|paths|proven by|rule)\s*:\s*(.*)$", re.IGNORECASE)


def _strip_hints(text: str) -> str:
    """Template hints are not entries (the pitfalls template documents its format in a comment)."""
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)


def _values(raw: str) -> list[str]:
    return [v.strip().strip("`").strip() for v in re.split(r"[,;]", raw) if v.strip().strip("`").strip()]


def pitfall_entries(path: Path) -> list[dict]:
    """Entries of a pitfalls file in the template's format: a heading below the title, then
    `- tags:`, `- paths:`, `- proven by:` and `- rule:` bullets. Anything else is skipped."""
    if not path.is_file():
        return []
    entries: list[dict] = []
    current: dict | None = None
    for line in _strip_hints(path.read_text(encoding="utf-8", errors="replace")).splitlines():
        heading = markdown._HEADING_RE.match(line)
        if heading:
            current = None
            if len(heading.group(1)) >= 2:
                current = {"title": heading.group(2).strip(), "tags": [], "paths": [], "proven_by": []}
                entries.append(current)
            continue
        match = _ENTRY_KEY.match(line)
        if current is None or not match:
            continue
        key, raw = match.group(1).lower(), match.group(2)
        if key == "proven by":
            # `FIX-X-007 (2026-01-02), abc1234 (2026-01-03)`: the first word of each, never the date
            current["proven_by"] += [v.split()[0] for v in _values(raw)]
        elif key in ("tags", "paths"):
            current[key] += [v.removeprefix("./").lstrip("/") for v in _values(raw)] if key == "paths" \
                else _values(raw)
    return entries


def covers(pattern: str, path: str) -> bool:
    """A declared path covers ``path`` exactly, as a folder or as a glob — the rule `rite close` uses."""
    pattern = pattern.strip().removeprefix("./").lstrip("/")
    return bool(pattern) and (path == pattern or path.startswith(pattern.rstrip("/") + "/")
                              or bool(glob_regex(pattern).fullmatch(path)))


def _fix_paths(project: Project, cycle: Cycle, fix: Item) -> list[str]:
    """The fix's declared `files` and the paths of its work commit, but for the files Rite writes."""
    paths = [str(f).removeprefix("./").lstrip("/") for f in (fix.fields.get("files") or [])]
    sha = str(fix.fields.get("done_commit") or "")
    root = project.git_root(fix)
    if sha and sha != NO_COMMIT and gitutil.is_repo(root) and gitutil.resolve(root, sha):
        exempt = {display(root, p) for p in (fix.path, cycle.progress_state_path, cycle.fixes_state_path,
                                             cycle.progress_path, cycle.fixes_path)}
        paths += [p.split(" -> ")[-1] for _, p in gitutil.changed_files(root, sha)
                  if p.split(" -> ")[-1] not in exempt]
    return list(dict.fromkeys(paths))


def _done_dates(cycle: Cycle) -> list[str]:
    return sorted(str(i.fields["done_on"]) for i in cycle.items if re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                                                                 str(i.fields.get("done_on"))))


def previous_cycle(project: Project, cycle: Cycle, cycles: list[Cycle]) -> Cycle | None:
    """The cycle before this one: of the others, the one that finished last, no later than this one
    started — or, when this cycle has a `seq`, the one with the highest lower `seq`."""
    if cycle.seq is not None:
        earlier = [c for c in cycles if c.seq is not None and c.seq < cycle.seq]
        return max(earlier, key=lambda c: c.seq) if earlier else None
    dates = _done_dates(cycle)
    start = dates[0] if dates else "9999-12-31"
    best: tuple[str, Cycle] | None = None
    for other in cycles:
        done = _done_dates(other)
        if other.path == cycle.path or not done or done[-1] > start:
            continue
        if best is None or done[-1] > best[0]:
            best = (done[-1], other)
    return best[1] if best else None


def _empty(body: str) -> bool:
    return not _strip_hints(body).strip()


def _sections(text: str) -> list[tuple[str, str]]:
    """The `##` sections of a profile, in order, each with its body (subsections included)."""
    out: list[tuple[str, str]] = []
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r"^##\s+\S", line)]
    for k, i in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        out.append((lines[i][2:].strip(), "\n".join(lines[i + 1:end])))
    return out


_PHASES_LINE = re.compile(r"^Phases:\s*(.*?)\s*$", re.MULTILINE)


def partial_name(phases: list[str]) -> str:
    """The file a retro of these phases is written to, in the cycle folder."""
    if len(phases) == 1:
        return f"retro-phase-{slugify(phases[0])}.md"
    return "retro-phases-" + "-".join(slugify(p) for p in phases) + ".md"


def partials(project: Project, cycle: Cycle) -> list[dict]:
    """The retros of some phases already written in the cycle folder, each with the phases its
    `Phases:` line names — that line, not the file name, says what a partial retro covered."""
    out = []
    for path in sorted(cycle.path.glob("retro-phase*.md")):
        found = _PHASES_LINE.search(path.read_text(encoding="utf-8", errors="replace"))
        out.append({"file": display(project.root, path),
                    "phases": _values(found.group(1)) if found else []})
    return out


def scope(project: Project, cycle: Cycle, phases=None, *, since_last: bool = False,
          review_age_days: int = 7) -> dict:
    """What a retro of some phases covers: the phases (named, or every ready phase no partial retro
    covered yet), whether each is ready — the gate of a phase review, `reviewable` —, what is left in
    those that are not, and the file the retro is written to."""
    from . import phase as ph
    done = partials(project, cycle)
    covered = {p: d["file"] for d in done for p in d["phases"]}
    reports: dict[str, dict] = {}

    def report(p: str) -> dict:
        if p not in reports:
            reports[p] = ph.phase_report(project, cycle, p, review_age_days=review_age_days)
        return reports[p]

    if since_last:
        if phases:
            raise RiteError("--phase and --since-last exclude each other")
        wanted = [p for p in ph.phases(cycle) if p not in covered and report(p)["reviewable"]]
        if not wanted:
            raise RiteError(f"no phase of cycle {cycle.name} is ready and uncovered by a partial retro "
                            f"(covered: {', '.join(covered) or 'none'}); see rite phase")
    else:
        wanted = ph.check_phases(cycle, phases)
    rows = []
    for p in wanted:
        r = report(p)
        review = cycle.path / f"phase-{p}-review.md"
        rows.append({"phase": p, "reviewable": r["reviewable"], "pending": r["pending"],
                     "blocked": r["blocked"], "unreviewed": r["unreviewed"], "open_fixes": r["open_fixes"],
                     "phase_review": display(project.root, review) if review.is_file() else None,
                     "covered_by": covered.get(p)})
    target = cycle.path / partial_name(wanted)
    return {"cycle": cycle.name, "phases": wanted, "ready": all(r["reviewable"] for r in rows),
            "detail": rows, "file": display(project.root, target), "exists": target.is_file(),
            "partials": done}


def render_scope(s: dict) -> str:
    lines = [f"retro-scope {s['cycle']}: phases {', '.join(s['phases'])} — "
             + ("ready" if s["ready"] else "not ready") + f" → {s['file']}" + (" (exists)" if s["exists"] else "")]
    for r in s["detail"]:
        left = [f"{k} {', '.join(r[k])}" for k in ("pending", "unreviewed", "open_fixes") if r[k]]
        left += [f"blocked {', '.join(r['blocked'])}"] if r["blocked"] else []
        lines.append(f"  phase {r['phase']}: " + ("reviewable" if r["reviewable"] else "; ".join(left))
                     + ("" if r["phase_review"] else " — no phase review")
                     + (f" — covered by {r['covered_by']}" if r["covered_by"] else ""))
    return "\n".join(lines)


def suggest(project: Project, cycle: Cycle, previous: str | None = None,
            phases: list[str] | None = None) -> dict:
    cycles = project.all_cycles()
    prev = project.resolve_cycle(previous) if previous else previous_cycle(project, cycle, cycles)
    owner = {i.id: c.name for c in cycles for i in c.items}
    own = pitfall_entries(cycle.pitfalls_path)
    files = [display(project.root, cycle.pitfalls_path)] if cycle.pitfalls_path.is_file() else []

    # a retro of some phases weighs only their fixes; prune and carry-over stay the cycle's
    pool = items_in(cycle, phases)[1] if phases else cycle.fixes
    # a deferred fix taught nothing yet: it is listed apart, with where it is tracked
    fixes = sorted((f for f in pool if f.status not in ("stale", "deferred")), key=lambda f: f.id)
    deferred = [{"fix": f.id, "title": f.title, "severity": f.fields.get("severity"),
                 "tracked_in": f.fields.get("tracked_in")}
                for f in sorted(pool, key=lambda f: f.id) if f.status == "deferred"]
    fix_paths = {f.id: _fix_paths(project, cycle, f) for f in fixes}

    keep = []
    for fix in fixes:
        matches = []
        for entry in own:
            if fix.id in entry["proven_by"]:
                matches.append({"title": entry["title"], "file": files[0], "by": "proven_by"})
            elif any(covers(p, path) for p in entry["paths"] for path in fix_paths[fix.id]):
                matches.append({"title": entry["title"], "file": files[0], "by": "paths"})
        keep.append({"fix": fix.id, "origin": fix.fields.get("origin"), "paths": fix_paths[fix.id],
                     "matches_existing": matches, "suggest": "update-existing" if matches else "new"})

    # an entry inherited by copy appears in both files: this cycle's copy wins, the proofs merge
    sources = [(cycle.pitfalls_path, own)]
    if prev is not None and prev.pitfalls_path != cycle.pitfalls_path:
        sources.append((prev.pitfalls_path, pitfall_entries(prev.pitfalls_path)))
    merged: dict[str, dict] = {}
    for path, entries in sources:
        for entry in entries:
            slot = merged.setdefault(entry["title"], {**entry, "file": display(project.root, path),
                                                      "proven_by": []})
            slot["proven_by"] = list(dict.fromkeys([*slot["proven_by"], *entry["proven_by"]]))
    promote = []
    for entry in merged.values():
        # a fix under the entry's paths may have another cause: it is listed, never taken as a proof
        proofs = list(entry["proven_by"])
        by_paths = [f.id for f in fixes if f.id not in proofs and entry["paths"]
                    and any(covers(p, path) for p in entry["paths"] for path in fix_paths[f.id])]
        where = list(dict.fromkeys(owner[p] for p in [*proofs, *by_paths] if p in owner))
        if len(where) >= 2:
            proven = {owner[p] for p in proofs if p in owner}
            promote.append({"title": entry["title"], "file": entry["file"], "proven_by": proofs,
                            "path_matches": by_paths, "cycles": where, "confirmed": len(proven) >= 2})

    prune = []
    # in a split layout the paths an entry names live in the repositories of [repos], not here
    tracked = []
    for root in dict.fromkeys([project.root, *(project.repo_dir(n) for n in project.repo_names())]):
        if project.is_git(root):
            tracked += gitutil.run(root, "ls-files").splitlines()
    for entry in own:
        if entry["paths"] and not any(covers(p, t) for p in entry["paths"] for t in tracked):
            prune.append({"kind": "pitfall-paths-gone", "title": entry["title"], "file": files[0],
                          "paths": entry["paths"]})
    limit = int(project.cfg["profile"]["max_kb"]) * 1024
    if cycle.profile_path.is_file() and limit and cycle.profile_path.stat().st_size > limit:
        text = cycle.profile_path.read_text(encoding="utf-8", errors="replace")
        sizes = sorted(((t, len(b.encode("utf-8"))) for t, b in _sections(text)), key=lambda s: -s[1])
        prune.append({"kind": "profile-over-max-kb", "file": display(project.root, cycle.profile_path),
                      "kb": cycle.profile_path.stat().st_size // 1024, "max_kb": limit // 1024,
                      "largest_sections": [{"title": t, "bytes": n} for t, n in sizes]})

    carry_over = []
    if prev is not None and prev.profile_path.is_file() and prev.profile_path != cycle.profile_path:
        now = dict(_sections(cycle.profile_path.read_text(encoding="utf-8", errors="replace"))) \
            if cycle.profile_path.is_file() else {}
        for title, body in _sections(prev.profile_path.read_text(encoding="utf-8", errors="replace")):
            if not _empty(body) and _empty(now.get(title, "")):
                carry_over.append({"section": title, "from_cycle": prev.name,
                                   "content": _strip_hints(body).strip()})

    return {"cycle": cycle.name, "previous": prev.name if prev else None,
            "scope": {"phases": list(phases)} if phases else None,
            "partials": partials(project, cycle), "pitfalls": files, "keep": keep, "promote": promote, "prune": prune, "carry_over": carry_over,
            "deferred": deferred}


def render_text(s: dict) -> str:
    scoped = f", phases {', '.join(s['scope']['phases'])}" if s.get("scope") else ""
    lines = [f"retro-suggest {s['cycle']}{scoped} (previous: {s['previous'] or '—'})"]
    if s.get("partials"):
        lines.append("partial retros: " + ", ".join(f"{p['file']} ({', '.join(p['phases']) or '?'})"
                                                     for p in s["partials"]))
    lines.append(f"keep ({len(s['keep'])}):")
    for k in s["keep"]:
        hit = ", ".join(m["title"] for m in k["matches_existing"])
        lines.append(f"  {k['fix']}: {k['suggest']}" + (f" — {hit}" if hit else ""))
    lines.append(f"promote ({len(s['promote'])}):")
    lines += [f"  {p['title']} — {', '.join(p['proven_by']) or 'no proof'}"
              + (f" (paths only: {', '.join(p['path_matches'])})" if p.get("path_matches") else "")
              + f" ({', '.join(p['cycles'])})" + ("" if p.get("confirmed", True) else ", unconfirmed")
              for p in s["promote"]]
    lines.append(f"prune ({len(s['prune'])}):")
    for p in s["prune"]:
        lines.append(f"  {p['title']}: paths gone ({', '.join(p['paths'])})" if p["kind"] == "pitfall-paths-gone"
                     else f"  {p['file']}: {p['kb']} KB > {p['max_kb']} KB")
    lines.append(f"carry-over ({len(s['carry_over'])}):")
    lines += [f"  {c['section']} (from {c['from_cycle']})" for c in s["carry_over"]]
    lines.append(f"deferred ({len(s['deferred'])}):")
    lines += [f"  {d['fix']} ({d['severity']}): {d['title']} — tracked in {d['tracked_in'] or 'nowhere'}"
              for d in s["deferred"]]
    return "\n".join(lines)

