"""Path guards from ``[guards]``: read-only paths and generated artifacts."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from .config import Config

DECISIONS_FILE = "decisions.json"  # decisions.FILE, named here so the hook loads no more than it needs


@lru_cache(maxsize=512)
def glob_regex(pattern: str) -> re.Pattern:
    """Glob with ``**`` (any depth), ``*`` and ``?`` (within one segment), matched on posix paths."""
    pattern = pattern.strip().lstrip("/")
    if pattern.endswith("/"):
        pattern += "**"
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE)


def matches(rel: str, patterns) -> str | None:
    for pat in [patterns] if isinstance(patterns, str) else patterns:
        if glob_regex(pat).match(rel):
            return pat
    return None


def relative(root: Path, path: Path) -> str | None:
    path = path if path.is_absolute() else root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _is_state(cfg: Config, rel: str) -> bool:
    """A cycle's JSON state: the state file names under cycles_root (the archive is inside it or not)."""
    name = rel.rsplit("/", 1)[-1]
    if name not in (cfg["naming"]["progress_state"], cfg["naming"]["fixes_state"], DECISIONS_FILE):
        return False
    for key in ("cycles_root", "archive_dir"):
        base = relative(cfg.root, cfg.path(key))
        if base is not None and (base in ("", ".") or rel.startswith(base.rstrip("/") + "/")):
            return True
    return False


def _external(cfg: Config, path: Path) -> tuple[str, str] | None:
    """(name, path relative to it) of the `[repos]` repository holding an absolute ``path``."""
    if not path.is_absolute():
        return None
    for name, repo in cfg.repo_paths().items():
        rel = relative(repo, path)
        if rel is not None:
            return name, rel
    return None


def classify(cfg: Config, path: Path) -> dict:
    rel = relative(cfg.root, path)
    shown = rel
    external = _external(cfg, path) if cfg["repos"] else None
    if external and (rel is None or external[1].count("/") < rel.count("/")):
        # a repository of [repos] (the innermost, when one holds the other): the guards match the path
        # as that repository sees it
        rel, shown = external[1], f"{external[0]}:{external[1]}"
    verdict = {"path": shown or str(path), "blocked": False, "kind": None, "pattern": None,
               "generator": None, "check": None, "message": ""}
    if rel is None:
        return verdict
    guards = cfg["guards"]
    if not external and _is_state(cfg, rel):
        verdict.update(blocked=True, kind="state", pattern=Path(rel).name,
                       message=f"rite guard: {rel} is Rite's state; only the CLI writes it (rite set, set-cycle, "
                               "mark, close, mark-reviewed, mark-stale, rebind, decision) — never edit it by hand.")
        return verdict
    pat = matches(rel, guards["read_only"])
    if pat:
        reason = guards.get("read_only_reason") or "declared read-only in rite.toml [guards].read_only"
        verdict.update(blocked=True, kind="read_only", pattern=pat,
                       message=f"rite guard: {shown} is read-only ({pat}): {reason}")
        return verdict
    for gen in guards["generated"]:
        pat = matches(rel, gen["paths"])
        if pat:
            check = gen.get("check")
            msg = (f"rite guard: {shown} is generated ({pat}). Edit the generator {gen['generator']} "
                   "and regenerate" + (f", then run `{check}`" if check else "") + " — never edit the output.")
            verdict.update(blocked=True, kind="generated", pattern=pat, generator=gen["generator"],
                           check=check, message=msg)
            return verdict
    return verdict
