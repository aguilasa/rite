"""State-changing operations. The only code path allowed to write item status (the cycle's JSON)."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import re
from pathlib import Path

from . import frontmatter, gitutil, markdown, state, views
from .config import CLOSED_FIX_STATUSES, FIX_STATUSES, NO_COMMIT, SEVERITIES, TASK_STATUSES
from .guard import glob_regex
from .markdown import append_to_section
from .model import Cycle, Item, Project, RiteError, display, make_link, resolve_link, seq_value
from .naming import slugify

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

# the plugin root of one installed version: `~/.claude/plugins/cache/<marketplace>/rite/0.15.0` (#10)
PINNED_CLI = re.compile(r"""(?:~|/)[^\s"'`;|&()<>=]*?/\.claude/plugins/cache/"""
                        r"""[^/\s"'`;|&()<>]+/rite/[^/\s"'`;|&()<>]+""")
# that root's launcher, quoted or not, as a command writes it
_PINNED_LAUNCHER = re.compile(r"""(["']?)""" + PINNED_CLI.pattern + r"""/bin/rite\1""")
STABLE_CLI = '"$RITE_HOME/bin/rite"'


def unpin_item_files(paths) -> list[Path]:
    """Rewrite, in item files, the CLI path of an installed version to `"$RITE_HOME/bin/rite"`.

    Why (#30): Claude Code expands `${CLAUDE_PLUGIN_ROOT}` when a command loads, so the only CLI
    path a command shows is the versioned one, and Evidence copied it. That version's folder goes
    away with the next update. Every pinned version is rewritten, still on disk or not."""
    changed = []
    for path in paths:
        if path.suffix != ".md" or not path.is_file():
            continue
        text = path.read_bytes().decode("utf-8", errors="surrogateescape")  # line endings kept
        new = _PINNED_LAUNCHER.sub(STABLE_CLI, text)
        if new != text:
            path.write_bytes(new.encode("utf-8", errors="surrogateescape"))
            changed.append(path)
    return changed
BOOKKEEPING_PREFIXES = ("chore(rite):", "rite:")
# a ticket template may put the key before the subject ("PROJ-1 chore(rite): close ...")
_BOOKKEEPING_RE = re.compile(r"(?:^|\s)(?:chore\(rite\)|rite):\s")


def is_bookkeeping(subject: str) -> bool:
    return bool(_BOOKKEEPING_RE.search(subject))


# --- time spent ------------------------------------------------------------------
def now() -> str:
    """The current time as ISO 8601 with offset; `RITE_NOW` overrides it (tests)."""
    fixed = os.environ.get("RITE_NOW")
    if fixed:
        return dt.datetime.fromisoformat(fixed).isoformat(timespec="seconds")
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _seconds(start, end) -> int | None:
    try:
        return max(0, int((dt.datetime.fromisoformat(str(end)) - dt.datetime.fromisoformat(str(start)))
                          .total_seconds()))
    except (TypeError, ValueError):
        return None


def timing(item: Item, status: str, at: str) -> dict:
    """The time fields a move to ``status`` at ``at`` writes. Only the periods spent `in-progress`
    count: `active_since` opens one, leaving `in-progress` adds it to `active_s`. An item that never
    opened a period (one older than these fields) gets nothing invented."""
    f = item.fields
    updates: dict = {}
    if f.get("active_since") and status != "in-progress":
        spent = _seconds(f["active_since"], at)
        updates["active_s"] = int(f.get("active_s") or 0) + (spent or 0)
        updates["active_since"] = None
    elif status == "in-progress" and not f.get("active_since"):
        updates["active_since"] = at
        if not f.get("started_at"):
            updates["started_at"] = at
        if f.get("active_s") is None:
            updates["active_s"] = 0
    if status in CLOSED_FIX_STATUSES and (f.get("active_since") or f.get("started_at")):
        updates["finished_at"] = at
    return updates


# --- commit messages -----------------------------------------------------------
def commit_refs(project: Project, cycle: Cycle, item: Item | None = None) -> dict:
    """How a commit of this cycle names what it belongs to — the one place that decides it.

    A tracked cycle refers to the item (`Refs: <ID>`) so `git log --grep <ID>` finds its commits.
    A local cycle does not: its documents are not in the repository, so the ID would point nowhere.
    The cycle's ticket goes in every commit either way; the tracker lives outside the repository.
    `co_author_footer` is not a trailer Rite writes: it tells the agent whether its own attribution stays.
    """
    fmt = project.cfg["commit"]["ticket_format"]
    ticket = cycle.ticket
    # a repository outside the root holds none of Rite's documents: the ID would point nowhere there
    external = bool(item) and project.is_external(item)
    trailers = [f"Refs: {item.id}"] if item and not cycle.local and not external else []
    subject_template = "{subject}"
    if ticket:
        if "{subject}" in fmt:
            subject_template = fmt.replace("{ticket}", ticket)
        else:
            trailers.append(fmt.replace("{ticket}", ticket))
    refs = {"local": cycle.local, "ticket": ticket, "repo": project.repo_of(item) if item else None,
            "subject_template": subject_template, "trailers": trailers,
            "co_author_footer": project.cfg["commit"]["co_author_footer"]}
    if project.multi_repo:
        refs["external"] = external
        if item or project.default_repo:  # a workspace root without a default is no repository
            refs["repo_dir"] = project.work_dir(item).as_posix()
    return refs


def compose_message(refs: dict, subject: str, body: str = "") -> str:
    head = refs["subject_template"].replace("{subject}", subject)
    parts = [head, body.strip(), "\n".join(refs["trailers"])]
    return "\n\n".join(p for p in parts if p)


def bookkeeping_message(project: Project, verb: str, item_id: str, detail: str = "",
                        cycle: Cycle | None = None) -> str:
    head = "chore(rite):" if project.cfg["commit"]["style"] == "conventional" else "rite:"
    subject = f"{head} {verb} {item_id}{detail}"
    if cycle is None:
        return subject
    # the item ID is already in the subject; only the ticket is added
    return compose_message(commit_refs(project, cycle), subject)


def template_path(project: Project, name: str) -> Path:
    local = project.cfg["paths"]["templates_dir"]
    if local:
        candidate = project.root / local / name
        if candidate.is_file():
            return candidate
    return PLUGIN_ROOT / "templates" / name


def render(project: Project, name: str, values: dict) -> str:
    text = template_path(project, name).read_text(encoding="utf-8")
    values = {**{key: project.section_title(key) for key in project.cfg["sections"]}, **values}
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


def _write_item(item: Item, updates: dict, log_line: str | None, log_titles: list[str]) -> None:
    """Set fields in the item's JSON entry; the Execution Log line goes in its markdown body."""
    try:
        state.update_item(item.state_path, item.kind, item.id, updates)
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    if log_line:
        text = item.path.read_text(encoding="utf-8")
        item.path.write_text(append_to_section(text, log_titles, log_line), encoding="utf-8", newline="\n")
        item._md = None
    item.fields.update(updates)


# planning fields: what the model fills in after creating an item; every other field is the CLI's
PLANNING_FIELDS = ("files", "resources", "depends_on")
CYCLE_FIELDS = ("order", "ticket", "plan", "pitfalls", "seq")


def seed(text: str, item_id: str) -> tuple[dict, str]:
    """Split a rendered item template into (its frontmatter, the markdown to write).

    The template's frontmatter seeds the item's JSON entry — so a local template override may add its
    own keys — and the file keeps only its `id`: the JSON is the one place fields live.
    """
    fields, body = frontmatter.parse(text)
    return fields, f"---\nid: {frontmatter.dump_value(item_id)}\n---\n{body}"


def _entry(item_id: str, rel: str, fields: dict) -> dict:
    return {"id": item_id, "file": rel, **{k: v for k, v in fields.items() if k not in ("id", "file")}}


def _head(project: Project, item: Item) -> str | None:
    """HEAD of the repository the item's work lives in; None when there is none to read."""
    try:
        root = project.git_root(item)
    except RiteError:
        return None
    return gitutil.short(root, "HEAD") if gitutil.is_repo(root) else None


def _check_repo(project: Project, repo: str | None) -> str | None:
    """The repository a new item names, checked: the given one, else `[paths].default_repo` — written
    into the item, so changing the default later does not move the work an item already recorded."""
    repo = (repo or "").strip().strip("/") or project.default_repo
    if repo and not project.is_git(project.repo_dir(repo)):
        where = (f"{project.repo_map[repo]} ([repos].{repo})" if repo in project.repo_map
                 else f"under {project.root}")
        raise RiteError(f"repo {repo!r} is not a git repository {where} "
                        f"(repositories here: {', '.join(project.repo_names()) or 'none'})")
    return repo


def _reload(project: Project, cycle: Cycle) -> Cycle:
    return project.load_cycle(cycle.path, archived=cycle.archived)


def _commit(project: Project, cycle: Cycle, paths: list[Path], message: str, removed: list[Path] = ()) -> str:
    if not gitutil.is_repo(project.root):
        raise RiteError("not a git repository; bookkeeping needs git (use --no-commit to only write files)")
    existing = [p for p in dict.fromkeys(paths) if p.exists()]
    return gitutil.commit_paths(project.root, [*existing, *removed], message)


def _finish(project: Project, cycle: Cycle, item_paths: list[Path], message: str, commit: bool,
            removed: list[Path] = ()) -> dict:
    """Sync the views and commit. ``removed``: tracked files deleted on purpose, whose removal is staged."""
    unpinned = unpin_item_files(item_paths)  # never commit an installed version's CLI path (#30)
    cycle = _reload(project, cycle)
    views.sync(project, cycle)
    paths = [*item_paths, cycle.progress_state_path, cycle.fixes_state_path, cycle.progress_path, cycle.fixes_path]
    # a local cycle's documents are not in git (usually ignored, where `git add` would fail):
    # the state is written to the files and that is the whole record
    commit = commit and not cycle.local
    sha = _commit(project, cycle, paths, message, removed) if commit else None
    return {"commit": sha, "message": message if commit else None, "local": cycle.local,
            "files": [display(project.root, p) for p in paths if p.exists()],
            "unpinned": [display(project.root, p) for p in unpinned]}


def _allocate(path_for_n, start: int) -> tuple[int, Path, int]:
    """Create the first free file atomically (O_EXCL). Returns (n, path, fd)."""
    n = start
    while True:
        path = path_for_n(n)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            return n, path, fd
        except FileExistsError:
            n += 1


def _max_n(items: list[Item], deleted_ids: list[str] = (), project: Project | None = None) -> int:
    """The highest number in use — deleted IDs included: a number is never handed out twice."""
    numbers = [i.n for i in items]
    for item_id in deleted_ids:
        parsed = project.naming.parse_id(item_id) if project else None
        if parsed and str(parsed[1].get("n") or "").isdigit():
            numbers.append(int(parsed[1]["n"]))
    return max(numbers, default=0)


def _deleted_ids(cycles: list[Cycle], kind: str) -> list[str]:
    return [str(d.get("id")) for c in cycles for d in c.deleted
            if isinstance(d, dict) and d.get("kind", "task") == kind]


# --- creation ----------------------------------------------------------------
def new_task(project: Project, cycle: Cycle, *, title: str, type_: str, phase, depends_on: list[str],
             source_of_truth: str, slug: str | None = None, repo: str | None = None) -> Item:
    if not cycle.prefix:
        raise RiteError(f"cycle {cycle.name} has no 'prefix' in {display(project.root, cycle.progress_path)}")
    types = project.cfg["vocab"]["task_types"]
    if types and type_ not in types:
        raise RiteError(f"type {type_!r} not in [vocab].task_types {types}")
    _check_depends(cycle, None, depends_on)
    repo = _check_repo(project, repo)
    if project.workspace and not repo:
        raise RiteError("rite.toml is outside git (a workspace): pass --repo, the repository the task's work "
                        f"lands in ({', '.join(project.repo_names()) or 'none found'})")
    slug = slug or slugify(title)
    naming = project.naming
    n, path, fd = _allocate(lambda k: cycle.path / naming.task_file(cycle.prefix, k, slug), _max_n(cycle.tasks, _deleted_ids([cycle], "task"), project) + 1)
    item_id = naming.task_id(cycle.prefix, n)
    rendered = render(project, "task.md", {
        "id": item_id, "title": frontmatter.dump_value(title), "title_text": title,
        "type": frontmatter.dump_value(type_), "phase": frontmatter.dump_value(phase),
        "depends_on": frontmatter.dump_value(depends_on),
        "source_of_truth": frontmatter.dump_value(source_of_truth),
    })
    return _create(project, cycle, "task", item_id, path, fd, rendered, repo)


def new_fix(project: Project, cycle: Cycle, *, origin: str, title: str, severity: str,
            depends_on: list[str] | None = None, slug: str | None = None, repo: str | None = None) -> Item:
    if severity not in SEVERITIES:
        raise RiteError(f"severity {severity!r}; expected one of {list(SEVERITIES)}")
    if not cycle.prefix:
        raise RiteError(f"cycle {cycle.name} has no 'prefix' in {display(project.root, cycle.progress_path)}")
    if origin not in cycle.by_id():
        raise RiteError(f"origin {origin} is not an item of cycle {cycle.name}")
    repo = _check_repo(project, repo or cycle.by_id()[origin].repo)  # a fix defaults to its origin's repo
    if project.workspace and not repo:
        raise RiteError(f"rite.toml is outside git (a workspace) and {origin} names no repo: pass --repo")
    # fix numbers are unique per prefix across every cycle, archived ones included
    prefixed = [c for c in project.all_cycles() if c.prefix == cycle.prefix]
    same_prefix = [f for c in prefixed for f in c.fixes]
    slug = slug or slugify(title)
    naming = project.naming
    n, path, fd = _allocate(lambda k: cycle.path / naming.fix_file(cycle.prefix, k, slug), _max_n(same_prefix, _deleted_ids(prefixed, "fix"), project) + 1)
    item_id = naming.fix_id(cycle.prefix, n)
    origin_item = cycle.by_id()[origin]
    rendered = render(project, "fix.md", {
        "id": item_id, "title": frontmatter.dump_value(title), "title_text": title,
        "origin": origin, "severity": severity,
        "depends_on": frontmatter.dump_value(depends_on or []),
        "origin_link": make_link(project.root, path, origin_item.path, project.cfg.link_style),
    })
    return _create(project, cycle, "fix", item_id, path, fd, rendered, repo)


def _create(project: Project, cycle: Cycle, kind: str, item_id: str, path: Path, fd: int, rendered: str,
            repo: str | None) -> Item:
    """Write the item's markdown (taken by `_allocate`) and add its entry to the cycle's JSON."""
    try:
        fields, text = seed(rendered, item_id)
    except frontmatter.FrontmatterError as exc:
        os.close(fd)
        path.unlink()
        raise RiteError(f"template for a {kind}: {exc}") from exc
    if repo:
        fields["repo"] = repo
    if kind == "fix":  # when it was found: a fix opened after its task was reviewed escaped that review
        fields["opened_at"] = now()
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    state_path = cycle.progress_state_path if kind == "task" else cycle.fixes_state_path
    default = state.new_progress(cycle.meta) if kind == "task" else state.new_fixes(cycle.name)
    try:
        state.add_item(state_path, kind, _entry(item_id, path.relative_to(cycle.path).as_posix(), fields), default)
    except state.StateError as exc:
        path.unlink()
        raise RiteError(str(exc)) from exc
    cycle = _reload(project, cycle)
    views.sync(project, cycle)
    return cycle.by_id()[item_id]


def commit_new(project: Project, cycle: Cycle, item: Item) -> dict:
    """Commit a freshly created (and filled-in) item together with the regenerated views."""
    if item.status not in ("pending",):
        raise RiteError(f"{item.id} has status {item.status!r}; commit-new is for newly created items")
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "open", item.id, cycle=cycle), True)
    return {"id": item.id, **result}


def _check_depends(cycle: Cycle, item: Item | None, deps: list[str]) -> None:
    """Dependencies stay inside the cycle and the graph stays acyclic. ``item`` is None for an item
    being created: nothing depends on it yet, so it cannot close a loop."""
    index = cycle.by_id()
    for dep in deps:
        if item is not None and dep == item.id:
            raise RiteError(f"{item.id} cannot depend on itself")
        if dep not in index:
            raise RiteError(f"depends_on {dep} is not an item of cycle {cycle.name}")
    if item is None:
        return
    graph = {i.id: i.depends_on for i in cycle.items}
    graph[item.id] = deps
    trail: list[str] = []
    cleared: set[str] = set()  # explored without reaching the item

    def visit(node: str) -> None:
        if node == item.id and trail:
            raise RiteError("depends_on would close a dependency cycle: " + " -> ".join([*trail, node]))
        if node in trail or node in cleared:
            return
        trail.append(node)
        for dep in graph.get(node, []):
            visit(dep)
        trail.pop()
        cleared.add(node)

    visit(item.id)


def set_fields(project: Project, cycle: Cycle, item: Item, updates: dict) -> dict:
    """Set an item's planning fields (`files`, `resources`, `depends_on`) — the only fields the model
    writes. `depends_on` grows as a phase does: a closing task covers tasks added after it."""
    bad = [k for k in updates if k not in PLANNING_FIELDS]
    if bad:
        raise RiteError(f"rite set writes {list(PLANNING_FIELDS)} only; {', '.join(bad)} "
                        "belongs to the CLI (close, mark, mark-reviewed, mark-stale, rebind)")
    for key, value in updates.items():
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise RiteError(f"{key} must be a list of strings")
    if "depends_on" in updates:
        if item.status in CLOSED_FIX_STATUSES:
            raise RiteError(f"{item.id} is {item.status}: its dependencies were the order it ran in")
        _check_depends(cycle, item, updates["depends_on"])
    _write_item(item, updates, None, [])
    views.sync(project, _reload(project, cycle))
    return {"id": item.id, **updates, "file": display(project.root, item.state_path)}


def repo_file(project: Project, path: str, what: str) -> Path:
    """An existing file inside the repository, named repo-relative or root-absolute."""
    target, _ = resolve_link(project.root, project.root / "x", "/" + path.strip().lstrip("/"))
    if not target.is_file():
        raise RiteError(f"{what} {path} not found in the repository")
    return target


def set_cycle(project: Project, cycle: Cycle, updates: dict) -> dict:
    """Set the cycle's `order`, `ticket`, `plan`, `pitfalls` or `seq` (its place among the cycles)."""
    bad = [k for k in updates if k not in CYCLE_FIELDS]
    if bad:
        raise RiteError(f"rite set-cycle writes {list(CYCLE_FIELDS)} only, not {', '.join(bad)}")
    if "order" in updates:
        tasks = {t.id for t in cycle.tasks}
        order = updates["order"]
        unknown = [i for i in order if i not in tasks]
        if unknown:
            raise RiteError(f"order lists {', '.join(unknown)}, not tasks of cycle {cycle.name}")
        if len(set(order)) != len(order):
            raise RiteError("order lists a task twice")
    if "seq" in updates and seq_value(updates["seq"]) is None:
        raise RiteError(f"seq must be a positive integer, not {updates['seq']!r}")
    if updates.get("pitfalls"):
        updates["pitfalls"] = make_link(project.root, cycle.progress_path,
                                        repo_file(project, updates["pitfalls"], "pitfalls file"),
                                        project.cfg.link_style)
    try:
        state.update_meta(cycle.progress_state_path, updates)
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    views.sync(project, _reload(project, cycle))
    return {"cycle": cycle.name, **updates, "file": display(project.root, cycle.progress_state_path)}


# --- status transitions ------------------------------------------------------
def close(project: Project, cycle: Cycle, item: Item, *, sha: str | None = None, commit: bool = True,
          force: bool = False, no_repo: bool = False, reason: str = "", amend_files: bool = False) -> dict:
    """Record a finished item from its work commit, then commit the bookkeeping separately.

    With `no_repo` there is no work commit: the item's only artifact lives outside git (a workspace
    document). `done_commit` gets the NO_COMMIT sentinel and the reason goes in the Execution Log.
    With `amend_files` the work commit's paths outside the declared `files` are added to them, in the
    same bookkeeping commit, instead of being reported as outside.
    """
    if item.status == "done" and commit and not force:
        resumed = _resume_close(project, cycle, item, sha, no_repo)
        if resumed:
            return resumed
    if item.status not in ("pending", "in-progress") and not force:
        raise RiteError(f"{item.id} has status {item.status!r}; only pending/in-progress items can be closed")
    if no_repo:
        if amend_files:
            raise RiteError("--amend-files needs a work commit: with --no-repo there are no paths to add")
        return _close_without_commit(project, cycle, item, sha=sha, reason=reason, commit=commit)
    given = bool(sha)
    sha = sha or "HEAD"
    root = project.git_root(item)
    if not gitutil.is_repo(root):
        raise RiteError("close needs git: done_on and the file list come from the work commit")
    where = f" in {project.repo_of(item)}" if project.repo_of(item) else ""
    full = gitutil.resolve(root, sha)
    if full and not given and not force and _before(gitutil.commit_time(root, full), item.fields.get("active_since")):
        # HEAD taken for granted was a commit from before the work began: not this item's (#36)
        raise RiteError(f"HEAD{where} ({gitutil.short(root, full)}, {gitutil.commit_date(root, full)}) predates the "
                        f"work on {item.id}: pass --sha with its work commit (in Rite's repository when only "
                        "Rite documents changed), or --sha HEAD if it is this one")
    moved = None
    if not full and sha != "HEAD" and root != project.root and gitutil.is_repo(project.root):
        # a fix of a task whose work lives in another repository, repaired in Rite's own documents (a
        # plan, a note, a script of the cycle): its work commit is here, and so is the item now
        full = gitutil.resolve(project.root, sha)
        if full:
            moved, root, where = project.repo_of(item), project.root, ""
    if not full:
        raise RiteError(f"{sha!r} is not a commit{where}")
    subj = gitutil.subject(root, full)
    if is_bookkeeping(subj) and not force:
        raise RiteError(f"{sha} is a bookkeeping commit ({subj!r}); pass the work commit with --sha")
    short = gitutil.short(root, full)
    date = gitutil.commit_date(root, full)
    files = gitutil.changed_files(root, full)
    updates = {"status": "done", "done_on": date, "done_commit": short}
    if moved:
        updates["repo"] = "."
    # the work commit ends the work: in a batch the `finish` calls come later, one after another
    at = gitutil.commit_time(root, full)
    if item.fields.get("active_since") and (_seconds(item.fields["active_since"], at) or 0) <= 0:
        at = now()  # a commit older than the period (a rebind, a clock skew) cannot end it
    updates.update(timing(item, "done", at))
    if item.kind == "task":
        updates["reviewed_on"] = "pending"
    # moved to Rite's own repository: the item still names the old one, where the commit is not (#37)
    label = None if moved else project.repo_label(item)
    git_c = f"git -C {label}" if label else "git"
    log = [f"- **Closed** — commit `{short}`{where} ({date}): {subj}",
           *([f"  - **Repository** — the work commit is in this repository, not in {moved}: `repo` is now `.`"]
             if moved else []),
           f"  - Files (`{git_c} show --name-status {short}`):"]
    log += [f"    - `{st} {p}`" for st, p in files] or ["    - *(none)*"]
    declared = _declared_files(item)
    earlier, shared = _earlier_commits(root, cycle, item, full, declared)
    log += _earlier_lines(earlier, shared, git_c)
    # the item's document and the cycle's state and views: what Rite itself writes during the work
    exempt = {display(root, p) for p in (item.path, cycle.progress_state_path, cycle.fixes_state_path,
                                         cycle.progress_path, cycle.fixes_path)}
    # a task without `files` declared no scope, so all of its commit is outside it; a fix rarely
    # declares any, and warning on every one would be noise
    outside = _outside_declared(declared, files, exempt) if declared or item.kind == "task" else []
    amended: list[str] = []
    if outside and amend_files:
        amended, outside = outside, []
        updates["files"] = list(dict.fromkeys([*declared, *amended]))
        log.append("  - **Files amended** — added to `files`:")
        log += [f"    - `{p}`" for p in amended]
    if outside:
        log.append(f"  - **Outside declared files** ({', '.join(f'`{d}`' for d in declared)}):" if declared
                   else "  - **No files declared** — the work commit changed:")
        log += [f"    - `{p}`" for p in outside]
    _write_item(item, updates, "\n".join(log), project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "close", item.id, cycle=cycle), commit)
    return {"id": item.id, "repo": project.repo_of(item), "done_on": date, "done_commit": short, "work_subject": subj,
            "outside_files": outside, "amended_files": amended,
            **_earlier_json(earlier, shared), **result}


def _earlier_commits(root: Path, cycle: Cycle, item: Item, full: str,
                     declared: list[str]) -> tuple[list[dict], list[dict]]:
    """(earlier, shared): the commits before the done commit, since the item was started, that are its
    work, and those it cannot tell from another item's. A step interrupted after a WIP commit left part
    of the work there, and the record listed only the last commit (#39).

    Neither bookkeeping nor another item's done commit counts. A `Refs:` trailer decides when there is
    one: naming this item, the commit is its work whatever it touches; naming another item of the cycle,
    it is not. With no trailer (a repository outside the root gets none) a commit counts when it touches
    a declared file — and goes to ``shared`` when another item declaring a file it touches was in
    progress when it was made: two items on one file cannot be told apart by the file (#40). Without
    declared files nothing tells this work from the rest, so only a trailer can name a commit."""
    since = item.fields.get("started_at")
    if not since:
        return [], []
    others = [i for i in [*cycle.tasks, *cycle.fixes] if i.id != item.id]
    other_ids = {i.id for i in others}
    done = [str(i.fields.get("done_commit") or "") for i in others]
    done = [d for d in done if d and d != NO_COMMIT]
    earlier: list[dict] = []
    shared: list[dict] = []
    for sha, when, subj in gitutil.commits_before(root, full, str(since)):
        if is_bookkeeping(subj) or any(sha.startswith(d) for d in done):
            continue
        refs = gitutil.refs_of(root, sha)
        files = gitutil.changed_files(root, sha)
        entry = {"commit": gitutil.short(root, sha), "date": gitutil.commit_date(root, sha),
                 "subject": subj, "files": files}
        if item.id in refs:
            earlier.append(entry)
            continue
        if other_ids.intersection(refs) or not declared:
            continue
        if len(_outside_declared(declared, files, set())) == len(files):
            continue  # touches none of the declared files
        busy = [o.id for o in others if _in_progress(root, o, when)
                and _declared_files(o) and len(_outside_declared(_declared_files(o), files, set())) < len(files)]
        if busy:
            shared.append({**entry, "while": busy})
        else:
            earlier.append(entry)
    return earlier, shared


def _instant(value) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.astimezone()


def _in_progress(root: Path, item: Item, when: str) -> bool:
    """Whether ``item`` was under way at ``when``: started, and not yet finished — `finished_at`, else
    the time of its done commit. An item never started was not; one closed with no time known is left
    out rather than guessed."""
    at, start = _instant(when), _instant(item.fields.get("started_at"))
    if at is None or start is None or at < start:
        return False
    end = _instant(item.fields.get("finished_at"))
    commit = str(item.fields.get("done_commit") or "")
    if end is None and commit and commit != NO_COMMIT:
        with contextlib.suppress(gitutil.GitError):
            end = _instant(gitutil.commit_time(root, commit))
    if end is None:
        return item.status not in ("done", *CLOSED_FIX_STATUSES, "skipped")
    return at < end


def _earlier_lines(earlier: list[dict], shared: list[dict], git_c: str) -> list[str]:
    """The Execution Log lines of a close's earlier and shared commits, each with its files."""
    lines = []
    for e in earlier:
        lines.append(f"  - Earlier commit `{e['commit']}` ({e['date']}): {e['subject']} — "
                     f"`{git_c} show --name-status {e['commit']}`:")
        lines += [f"    - `{st} {p}`" for st, p in e["files"]]
    for e in shared:
        lines.append(f"  - Commit on the same files while {', '.join(e['while'])} "
                     f"{'was' if len(e['while']) == 1 else 'were'} in progress `{e['commit']}` ({e['date']}): "
                     f"{e['subject']} — `{git_c} show --name-status {e['commit']}`:")
        lines += [f"    - `{st} {p}`" for st, p in e["files"]]
    return lines


def _earlier_json(earlier: list[dict], shared: list[dict]) -> dict:
    flat = lambda e: {**e, "files": [f"{st} {p}" for st, p in e["files"]]}  # noqa: E731
    return {"earlier_commits": [flat(e) for e in earlier], "shared_commits": [flat(e) for e in shared]}


def _resume_close(project: Project, cycle: Cycle, item: Item, sha: str | None, no_repo: bool) -> dict | None:
    """Finish a close that wrote the state and then lost its bookkeeping commit (a held index lock, a
    hook that refused): the item reads done, the files are uncommitted, and closing again was refused.
    Only the same close is resumed — the work commit asked for is the one already recorded."""
    if cycle.local or not gitutil.is_repo(project.root):
        return None
    recorded = str(item.fields.get("done_commit") or "")
    if not no_repo:
        root = project.git_root(item)
        full = gitutil.resolve(root, sha or "HEAD") if gitutil.is_repo(root) else None
        if not full or gitutil.short(root, full) != recorded:
            return None
    elif recorded != NO_COMMIT:
        return None
    paths = [item.path, cycle.progress_state_path, cycle.fixes_state_path, cycle.progress_path, cycle.fixes_path]
    if not gitutil.dirty(project.root, [p for p in paths if p.exists()]):
        return None
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "close", item.id, cycle=cycle), True)
    return {"id": item.id, "repo": project.repo_of(item), "done_on": item.fields.get("done_on"),
            "done_commit": recorded, "work_subject": None, "outside_files": [], "amended_files": [],
            "resumed": True, **result}


def _before(at, start) -> bool:
    """Whether time ``at`` is strictly earlier than ``start``; False when either is unknown."""
    try:
        a, b = dt.datetime.fromisoformat(str(at)), dt.datetime.fromisoformat(str(start))
        return (a - b).total_seconds() < 0
    except (TypeError, ValueError):
        return False


def _declared_files(item: Item) -> list[str]:
    value = item.fields.get("files")
    if value is None:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _outside_declared(declared: list[str], files: list[tuple[str, str]], exempt: set[str]) -> list[str]:
    """Paths of the work commit that no declared `files` entry covers — a warning, never a refusal:
    the scope was a prediction, and the review judges whether leaving it was right. A rename counts by
    its new path; an ``exempt`` path (the item's document, the files Rite writes) is never outside."""
    patterns = [d.strip().removeprefix("./").lstrip("/") for d in declared if d.strip()]
    outside = []
    for _, path in files:
        path = path.split(" -> ")[-1]
        if path in exempt:
            continue
        if not any(path == d or path.startswith(d.rstrip("/") + "/") or glob_regex(d).fullmatch(path)
                   for d in patterns):
            outside.append(path)
    return outside


def _close_without_commit(project: Project, cycle: Cycle, item: Item, *, sha: str | None, reason: str,
                          commit: bool) -> dict:
    if sha:
        raise RiteError("--no-repo and --sha exclude each other: an item has a work commit or it has none")
    if not reason.strip():
        raise RiteError("close --no-repo needs --reason: what was done and where (which documents)")
    date = dt.date.today().isoformat()
    updates = {"status": "done", "done_on": date, "done_commit": NO_COMMIT, **timing(item, "done", now())}
    if item.kind == "task":
        updates["reviewed_on"] = "pending"
    _write_item(item, updates, f"- **Closed** — no work commit ({date}): {reason.strip()}",
                project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "close", item.id, cycle=cycle), commit)
    return {"id": item.id, "repo": project.repo_of(item), "done_on": date, "done_commit": NO_COMMIT,
            "work_subject": None, "outside_files": [], "amended_files": [], **result}


def mark(project: Project, cycle: Cycle, item: Item, status: str, *, reason: str = "",
         unblocked_by: str = "", commit: bool = False) -> dict:
    """Set a status `close` and `mark-stale` do not. A blocked task waits on another task, which Rite
    re-evaluates by itself; a blocked fix waits on the environment, which Rite does not know — so it
    names the command that passes once the environment is there, and `reproduce` runs it."""
    allowed = [s for s in (TASK_STATUSES if item.kind == "task" else FIX_STATUSES) if s not in CLOSED_FIX_STATUSES]
    if status not in allowed:
        raise RiteError(f"mark accepts {allowed} for a {item.kind}; use 'close' for done"
                        + (", 'mark-stale' for stale and 'defer' for deferred" if item.kind == "fix" else ""))
    unblocked_by = unblocked_by.strip()
    blocked_fix = item.kind == "fix" and status == "blocked"
    if unblocked_by and not blocked_fix:
        raise RiteError("--unblocked-by applies to a fix marked blocked")
    if blocked_fix and not unblocked_by:
        raise RiteError('a blocked fix needs --unblocked-by "<command>": the command that passes once the '
                        "environment is there. A block with no exit test is a lost item: nothing re-checks it")
    if blocked_fix and not reason.strip():
        raise RiteError("a blocked fix needs --reason: what is missing, and the SHA of any partial work")
    updates: dict = {"status": status, **timing(item, status, now())}
    if blocked_fix:
        updates["unblocked_by"] = unblocked_by
    elif item.kind == "fix" and item.fields.get("unblocked_by") is not None:
        updates["unblocked_by"] = None  # leaving the block: its exit test goes with it
    if item.status == "deferred":  # reopened: the decision stays in the log, its date goes
        updates["done_on"] = None
    today = dt.date.today().isoformat()
    log = f"- **{status}** ({today})" + (f": {reason}" if reason else "")
    if blocked_fix:
        log += f" — unblocked by `{unblocked_by}`"
    _write_item(item, updates, log if (reason or status in ("blocked", "skipped")) else None,
                project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, status, item.id, cycle=cycle), commit)
    return {"id": item.id, "status": status, **result}


def mark_reviewed(project: Project, cycle: Cycle, item: Item, *, fixes: list[str], commit: bool = True,
                  force: bool = False, date: str | None = None) -> dict:
    if item.kind != "task":
        raise RiteError("mark-reviewed applies to tasks")
    if (item.status != "done" or item.fields.get("reviewed_on") != "pending") and not force:
        raise RiteError(f"{item.id} is not awaiting review (status={item.status}, "
                        f"reviewed_on={item.fields.get('reviewed_on')})")
    index = cycle.by_id()
    fix_items = []
    for fid in fixes:
        if fid not in index or index[fid].kind != "fix":
            raise RiteError(f"{fid} is not a fix of cycle {cycle.name}")
        fix_items.append(index[fid])
    date = date or dt.date.today().isoformat()
    head = _head(project, item)
    log = f"- **Reviewed** ({date}) at `{head}`: " + (", ".join(fixes) if fixes else "no finding")
    updates = {"reviewed_on": date, "review_commit": head, "reviewed_at": now()}
    spent = _seconds(item.fields.get("review_started_at"), now())
    if spent is not None:
        updates["review_s"] = spent
    _write_item(item, updates, log, project.section_titles("execution_log"))
    detail = f" ({len(fixes)} fix{'es' if len(fixes) != 1 else ''}: {', '.join(fixes)})" if fixes else " (no finding)"
    result = _finish(project, cycle, [item.path, *(f.path for f in fix_items)],
                     bookkeeping_message(project, "review", item.id, detail, cycle=cycle), commit)
    return {"id": item.id, "reviewed_on": date, "review_commit": head, "fixes": fixes,
            "review_s": updates.get("review_s"), **result}


def mark_review_started(project: Project, cycle: Cycle, item: Item) -> str:
    """Open a review of a task: its latest attempt is what `review_s` measures, because an interrupted
    review is redone from scratch by a fresh agent. Writes the JSON and the views; commits nothing."""
    at = now()
    _write_item(item, {"review_started_at": at}, None, project.section_titles("execution_log"))
    views.sync(project, _reload(project, cycle))
    return at


def mark_stale(project: Project, cycle: Cycle, item: Item, *, reason: str, commit: bool = True) -> dict:
    if item.kind != "fix":
        raise RiteError("mark-stale applies to fixes")
    if item.status == "blocked":
        raise RiteError(f"{item.id} is blocked: stale needs the symptom measured, and its environment is "
                        f"missing — once `{item.fields.get('unblocked_by')}` passes, mark it pending and reproduce")
    if item.status not in ("pending", "in-progress"):
        raise RiteError(f"{item.id} has status {item.status!r}")
    if not reason.strip():
        raise RiteError("mark-stale needs --reason: what was measured and why the symptom is gone")
    today = dt.date.today().isoformat()
    head = _head(project, item)
    _write_item(item, {"status": "stale", "done_on": today, "done_commit": head, **timing(item, "stale", now())},
                f"- **Stale** ({today}) at `{head}`: {reason}", project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "stale", item.id, cycle=cycle), commit)
    return {"id": item.id, "status": "stale", **result}


def retitle(project: Project, cycle: Cycle, item: Item, *, title: str, reason: str = "",
            commit: bool = True) -> dict:
    """Give an item a new title where it is kept: its state entry, its `# <ID> — <title>` heading and
    the views. A decision that moves part of a task's scope leaves the old title promising it (#41).
    The file keeps its name: the ID is the item's identity, and links to the file keep working."""
    title = " ".join(title.split())
    old = item.title
    if not title:
        raise RiteError("retitle needs a non-empty --title")
    if title == old:
        raise RiteError(f"{item.id} is already titled {title!r}")
    text = item.path.read_text(encoding="utf-8")
    heading = re.compile(rf"(?m)^#[ \t]+{re.escape(item.id)}[ \t]+—[ \t]+.*$")
    found = heading.search(text)
    if found:
        item.path.write_text(text[:found.start()] + f"# {item.id} — {title}" + text[found.end():],
                             encoding="utf-8", newline="\n")
        item._md = None
    today = dt.date.today().isoformat()
    line = f'- **Retitled** ({today}): "{old}" → "{title}"' + (f" — {reason.strip()}" if reason.strip() else "")
    _write_item(item, {"title": title}, line, project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "retitle", item.id, cycle=cycle),
                     commit)
    return {"id": item.id, "old_title": old, "title": title, "heading": bool(found),
            "file": display(project.root, item.path), **result}


def note_interrupted(project: Project, cycle: Cycle, item: Item, *, sha: str, step: int, run_id: str,
                     commit: bool = True) -> dict:
    """Say in an item's log that a run was cut while it worked on it, and where its work so far is."""
    today = dt.date.today().isoformat()
    line = (f"- **Interrupted** ({today}): step {step} of run {run_id} was stopped; the work so far is in "
            f"`{sha}` — the item resumes from there")
    _write_item(item, {}, line, project.section_titles("execution_log"))
    return _finish(project, cycle, [item.path], bookkeeping_message(project, "interrupted", item.id, cycle=cycle),
                   commit)


def defer(project: Project, cycle: Cycle, item: Item, *, reason: str, tracked_in: str = "",
          commit: bool = True) -> dict:
    """Close a fix that is real and still there, left out of the cycle by the user's decision.

    Neither done (nothing was fixed) nor stale (the symptom was just measured): the decision is the
    history, so it needs its reason, and `tracked_in` says where the problem lives on. No commit is
    borrowed. Unlike stale, a blocked fix can be deferred: a decision measures nothing."""
    if item.kind != "fix":
        raise RiteError("defer applies to fixes; a task left out is 'rite mark <TASK> skipped'")
    if item.status not in ("pending", "in-progress", "blocked"):
        raise RiteError(f"{item.id} has status {item.status!r}; defer closes an open fix")
    if not reason.strip():
        raise RiteError("defer needs --reason: who decided, and why the problem is out of this cycle")
    tracked_in = tracked_in.strip()
    today = dt.date.today().isoformat()
    updates = {"status": "deferred", "done_on": today, "done_commit": None, "tracked_in": tracked_in or None,
               **timing(item, "deferred", now())}
    if item.fields.get("unblocked_by") is not None:
        updates["unblocked_by"] = None
    log = f"- **Deferred** ({today}): {reason.strip()}" + (f" — tracked in {tracked_in}" if tracked_in else "")
    _write_item(item, updates, log, project.section_titles("execution_log"))
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, "defer", item.id, cycle=cycle), commit)
    return {"id": item.id, "status": "deferred", "tracked_in": tracked_in or None, **result}


DELETABLE = ("pending", "blocked", "skipped")


def _outside_views(text: str) -> str:
    """The text with each generated region blanked, line numbers kept: the views re-render without
    the item, so their links are not the user's to rewrite."""
    out, inside = [], False
    for line in text.split("\n"):
        if line.strip().startswith("<!-- rite:begin "):
            inside = True
        out.append("" if inside else line)
        if inside and line.strip() == "<!-- rite:end -->":
            inside = False
    return "\n".join(out)


def _inbound_links(project: Project, cycle: Cycle, item: Item) -> list[str]:
    """`path:line` of every markdown link to the item's file from the cycle's documents, its profile,
    pitfalls and plan: prose the user rewrites, never Rite."""
    files = [p for p in sorted(cycle.path.rglob("*.md")) if p != item.path]
    files += [cycle.profile_path, cycle.pitfalls_path]
    if cycle.meta.get("plan"):
        files.append(resolve_link(project.root, cycle.progress_path, str(cycle.meta["plan"]))[0])
    target = item.path.resolve()
    found = []
    for path in dict.fromkeys(files):
        if not path.is_file():
            continue
        for line, link in markdown.links(_outside_views(path.read_text(encoding="utf-8"))):
            if markdown.is_external(link):
                continue
            if resolve_link(project.root, path, link)[0] == target:
                found.append(f"{display(project.root, path)}:{line}")
    return found


def delete_item(project: Project, cycle: Cycle, item: Item, *, reason: str, detach: bool = False,
                dry_run: bool = False, commit: bool = True) -> dict:
    """Remove an item created by mistake: its file, its entry, and — with `detach` — its place in other
    items' `depends_on`. Only an item never worked on: one with a work commit has a history, and giving
    it up is `mark skipped` (task) or `mark-stale` (fix). Its ID is kept under `deleted`."""
    if item.status not in DELETABLE or item.fields.get("done_commit"):
        way_out = "mark it skipped" if item.kind == "task" else "mark-stale it"
        raise RiteError(f"{item.id} has status {item.status!r}: only items never worked on ({', '.join(DELETABLE)}) "
                        f"are deleted; to give it up, {way_out}")
    origins = [f.id for f in cycle.fixes if str(f.fields.get("origin")) == item.id]
    dependents = [i.id for i in cycle.items if i.id != item.id and item.id in i.depends_on]
    links = _inbound_links(project, cycle, item)
    blockers = ([f"{fid} has origin {item.id}: delete that fix first" for fid in origins]
                + ([] if detach else [f"{d} depends_on {item.id}: pass --detach to drop it" for d in dependents])
                + [f"{where} links to {display(project.root, item.path)}: rewrite that link" for where in links])
    in_order = item.id in (cycle.meta.get("order") or [])
    result = {"id": item.id, "kind": item.kind, "title": item.title, "status": item.status,
              "file": display(project.root, item.path), "blockers": blockers,
              "detach": dependents, "order": in_order}
    if dry_run:
        return {**result, "eligible": not blockers}
    if blockers:
        raise RiteError(f"{item.id} cannot be deleted:\n  " + "\n  ".join(blockers))
    if not reason.strip():
        raise RiteError("delete needs --reason: why the item should not exist (a duplicate, created by mistake)")
    index = cycle.by_id()
    for dep_id in dependents:
        dep = index[dep_id]
        _write_item(dep, {"depends_on": [d for d in dep.depends_on if d != item.id]}, None, [])
    if in_order:
        state.update_meta(cycle.progress_state_path,
                          {"order": [i for i in cycle.meta["order"] if i != item.id]})
    today = dt.date.today().isoformat()
    tombstone = {"id": item.id, "kind": item.kind, "title": item.title, "reason": reason.strip(),
                 "deleted_on": today}
    try:
        state.remove_item(item.state_path, item.kind, item.id, tombstone)
    except state.StateError as exc:
        raise RiteError(str(exc)) from exc
    root = project.root
    tracked = gitutil.is_repo(root) and gitutil.is_tracked(root, item.path)
    item.path.unlink()
    touched = [index[d].path for d in dependents]
    message = bookkeeping_message(project, "delete", item.id, f" ({reason.strip()})", cycle=cycle)
    res = _finish(project, cycle, touched, message, commit, removed=[item.path] if tracked else [])
    return {**result, "deleted_on": today, "reason": reason.strip(), **res}


def rebind(project: Project, cycle: Cycle, item: Item, *, sha: str, commit: bool = True,
           repo: str | None = None, relog: bool = False) -> dict:
    """Point a closed item at its work commit again after a squash or rebase rewrote that commit, or
    at a commit of another repository when it was recorded in the wrong one (#36).

    Only `done_commit` (and, moved, `repo`) changes: the item stays done and its review state is kept.
    Why not close again: closing reopens the review and repeats the Execution Log entry for work that
    did not change. ``repo`` names where the commit is (`.` Rite's own repository); without it, a commit
    the item's repository lacks is looked for in Rite's, as `finish` does.

    ``relog`` recomputes the earlier and shared commits of the item's last `**Closed**` entry with the
    rule `finish` follows now (#40); with ``sha`` the commit already recorded, that is all it does.
    """
    if item.status not in ("done", "stale"):
        raise RiteError(f"{item.id} has status {item.status!r}; rebind is for done or stale items")
    old_repo = project.repo_of(item) or "."
    if repo is not None:
        names = [".", *project.repo_names()]
        if repo not in names:
            raise RiteError(f"--repo {repo!r} is not a repository here ({', '.join(names)})")
        root = project.root if repo == "." else project.repo_dir(repo)
    else:
        root = project.git_root(item)
    if not gitutil.is_repo(root):
        raise RiteError("rebind needs git")
    full = gitutil.resolve(root, sha)
    if not full and repo is None and root != project.root and gitutil.is_repo(project.root):
        full = gitutil.resolve(project.root, sha)  # repaired in Rite's own documents
        if full:
            root, repo = project.root, "."
    if not full:
        where = repo if repo is not None else project.repo_of(item)
        raise RiteError(f"{sha!r} is not a commit" + (f" in {where}" if where else "")
                        + ("; --repo names the repository it is in" if repo is None and project.repo_names() else ""))
    subj = gitutil.subject(root, full)
    if is_bookkeeping(subj):
        raise RiteError(f"{sha} is a bookkeeping commit ({subj!r}); pass the work commit")
    old = item.fields.get("done_commit")
    short = gitutil.short(root, full)
    new_repo = repo if repo is not None else old_repo
    rebinding = str(old) != short or new_repo != old_repo
    if not rebinding and not relog:
        raise RiteError(f"{item.id} already points at {short}")
    warnings = []
    declared = _declared_files(item)
    if declared:
        touched = gitutil.changed_files(root, full)
        if touched and len(_outside_declared(declared, touched, set())) == len(touched):
            warnings.append(f"{short} touches none of {item.id}'s files ({', '.join(declared)})")
    updates = {"done_commit": short}
    if new_repo != old_repo:
        updates["repo"] = new_repo
    today = dt.date.today().isoformat()
    lines = []
    if rebinding:
        lines.append(f"- **Rebound** ({today}): done_commit `{old}` -> `{short}`: {subj}")
        if new_repo != old_repo:
            lines.append(f"  - **Repository** — `{old_repo}` -> `{new_repo}`")
    relogged = None
    if relog:
        label = None if new_repo == "." else str(project.cfg["repos"].get(new_repo, new_repo))
        relogged = _relog(cycle, item, root, full, f"git -C {label}" if label else "git")
        if relogged["changed"]:
            lines.append(f"- **Relogged** ({today}): earlier commits of `{short}` recomputed — "
                         f"{len(relogged['earlier_commits'])} earlier, {len(relogged['shared_commits'])} shared")
    info = {"id": item.id, "old_commit": old, "done_commit": short, "work_subject": subj,
            "old_repo": old_repo, "repo": new_repo, "warnings": warnings, "relogged": relogged}
    if not lines:  # relog only, and the log already says what the rule gives: nothing to write
        return {**info, "commit": None, "message": None, "local": cycle.local, "files": [], "unpinned": []}
    _write_item(item, updates if rebinding else {}, "\n".join(lines), project.section_titles("execution_log"))
    verb = "rebind" if rebinding else "relog"
    result = _finish(project, cycle, [item.path], bookkeeping_message(project, verb, item.id, cycle=cycle),
                     commit)
    return {**info, **result}


_EARLIER_LINE = re.compile(r"^  - (Earlier commit |Commit on the same files while )")


def _relog(cycle: Cycle, item: Item, root: Path, full: str, git_c: str) -> dict:
    """Rewrite the earlier and shared commit lines of the item's last `**Closed**` entry (#40). Only
    those lines and their file lists change; the rest of the entry and of the log stays as written."""
    lines = item.path.read_text(encoding="utf-8").split("\n")
    closed = [n for n, line in enumerate(lines) if line.startswith("- **Closed**")]
    if not closed:
        raise RiteError(f"{item.id} has no '- **Closed**' entry in its Execution Log: nothing to relog")
    start = closed[-1]
    end = start + 1
    while end < len(lines) and lines[end].startswith("  "):
        end += 1
    entry = lines[start + 1:end]
    kept, at, n = [], None, 0
    while n < len(entry):
        if _EARLIER_LINE.match(entry[n]):
            at = len(kept) if at is None else at
            n += 1
            while n < len(entry) and entry[n].startswith("    "):
                n += 1
            continue
        kept.append(entry[n])
        n += 1
    if at is None:  # after the work commit's file list, where `finish` puts them
        at = next((k for k, line in enumerate(kept) if line.startswith("  - Files")), None)
        at = len(kept) if at is None else at + 1
        while at < len(kept) and kept[at].startswith("    "):
            at += 1
    earlier, shared = _earlier_commits(root, cycle, item, full, _declared_files(item))
    new_entry = kept[:at] + _earlier_lines(earlier, shared, git_c) + kept[at:]
    changed = new_entry != entry
    if changed:
        item.path.write_text("\n".join(lines[:start + 1] + new_entry + lines[end:]), encoding="utf-8", newline="\n")
        item._md = None
    return {"changed": changed, **_earlier_json(earlier, shared)}
