"""Path guards from ``[guards]``: read-only paths, generated artifacts, and paths outside the
repository no command may delete, move or overwrite (``protected``, also from the user's own
``~/.config/rite/guards.toml``)."""

from __future__ import annotations

import os
import re
import shlex
import tempfile
import tomllib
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


# --- protected paths: outside the repository, for every project ----------------------------------
def user_guards_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "rite" / "guards.toml"


def protected_paths(cfg: Config | None) -> list[Path]:
    """The paths no command may delete, move or overwrite: the user's list, then the project's."""
    raw: list[str] = []
    try:
        raw += [str(p) for p in tomllib.loads(user_guards_path().read_text(encoding="utf-8")).get("protected", [])]
    except (OSError, tomllib.TOMLDecodeError):
        pass
    if cfg is not None:
        raw += [str(p) for p in cfg["guards"]["protected"]]
    out = []
    for value in raw:
        path = Path(os.path.expandvars(value)).expanduser()
        if not path.is_absolute() and cfg is not None:
            path = cfg.root / path
        out.append(Path(os.path.abspath(path)))
    return list(dict.fromkeys(out))


def _under(path: Path, roots) -> Path | None:
    for root in roots:
        if path == root or root in path.parents:
            return root
    return None


def protected_by(cfg: Config | None, path: Path) -> Path | None:
    return _under(Path(os.path.abspath(path.expanduser())), protected_paths(cfg))


# --- what a Bash command would destroy -----------------------------------------------------------
DESTRUCTIVE = {"rm", "rmdir", "unlink", "shred", "truncate", "mv", "cp", "rsync", "dd", "tee", "ln", "install",
               "srm", "trash", "trash-put"}
WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "nohup", "nice", "ionice", "time", "timeout", "stdbuf",
            "xargs", "exec"}
_SPLIT = re.compile(r"\|\||&&|[;|&\n]|\$\(|`|\)")


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=True)
    except ValueError:
        return segment.split()


def _expand(token: str, cwd: Path) -> Path | None:
    token = token.strip()
    if not token or token.startswith("-") or token in ("/dev/null", "/dev/stdout", "/dev/stderr"):
        return None
    glob = re.search(r"[*?\[{]", token)
    if glob:  # ~/ROMs/* touches ~/ROMs
        head = token[:glob.start()]
        token = (head.rsplit("/", 1)[0] or "/") if "/" in head else "."
    token = os.path.expandvars(token)
    path = Path(token).expanduser()
    return Path(os.path.abspath(path if path.is_absolute() else cwd / path))


def destroyed_paths(command: str, cwd: Path) -> list[Path]:
    """Paths a command line would delete, move or overwrite, read from its text: the arguments of a
    destructive program, `find … -delete`, `git clean` (its folder), and the target of `>`. Text, not
    the shell: a guard against accidents, not a boundary."""
    out: list[Path] = []
    redirect = re.compile(r"(?<![0-9&<])>{1,2}\|?\s*([^\s;&|)]+)")
    for target in redirect.findall(command):
        if not target.startswith("&") and (path := _expand(target, cwd)):
            out.append(path)
    text = redirect.sub(" ", command)
    for segment in _SPLIT.split(text):
        tokens = _tokens(segment)
        while tokens and (tokens[0] in WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0])
                          or (tokens[0].startswith("-") and len(tokens) > 1)):
            tokens = tokens[1:]
        if not tokens:
            continue
        verb, args = os.path.basename(tokens[0]), tokens[1:]
        if verb in ("cd", "pushd") and args:  # what follows runs there
            cwd = _expand(args[0], cwd) or cwd
            continue
        if verb in DESTRUCTIVE:
            for a in args:
                a = a.split("=", 1)[1] if verb == "dd" and a.startswith("of=") else a
                if verb == "dd" and "=" in a:
                    continue
                if (path := _expand(a, cwd)):
                    out.append(path)
        elif verb == "find" and any(a in ("-delete", "rm", "shred") for a in args):
            out += [p for a in args if not a.startswith(("-", "(", "!", "{")) and a not in ("rm", "shred", ";")
                    for p in [_expand(a, cwd)] if p][:1] or [cwd]
        elif verb == "git" and "clean" in args:
            where = args[args.index("-C") + 1] if "-C" in args[:-1] else "."
            out.append(_expand(where, cwd) or cwd)
    return list(dict.fromkeys(out))


def check_command(cfg: Config | None, command: str, cwd: Path, *, in_run: bool, roots=()) -> str | None:
    """Why a Bash command must not run, or None. Always: it would destroy a protected path. In a step of
    `rite run`: it would destroy a path outside ``roots`` (the checkouts the run works in, the folders
    it declared, the temp folder), or it signals a process the step did not start."""
    cwd = Path(os.path.abspath(cwd))
    protected = protected_paths(cfg)
    if in_run:
        allowed = [Path(os.path.abspath(Path(r).expanduser())) for r in roots]
        allowed += [Path(tempfile.gettempdir()).resolve(), Path("/tmp"), Path("/dev")]
    for path in destroyed_paths(command, cwd):
        hit = _under(path, protected) or _under(path.resolve() if path.exists() else path, protected)
        if hit:
            return (f"rite guard: {path} is under {hit}, which is protected "
                    f"({user_guards_path()} or [guards].protected): nothing deletes, moves or overwrites it")
        if in_run and not _under(path, allowed) and not _under(path.resolve() if path.exists() else path, allowed):
            return (f"rite guard: {path} is outside the checkouts this run works in; a step of `rite run` "
                    "changes nothing there — declare it in [run].sandbox_write if the work needs it")
    if in_run:
        for segment in _SPLIT.split(command):
            tokens = _tokens(segment)
            if not tokens:
                continue
            verb = os.path.basename(tokens[0])
            if verb in ("pkill", "killall"):
                return f"rite guard: {verb} picks processes by name; a step signals only processes it started (kill <pid>)"
            if verb == "kill":
                for pid in (t for t in tokens[1:] if t.isdigit()):
                    try:
                        if os.getsid(int(pid)) != os.getsid(0):
                            return (f"rite guard: process {pid} was not started by this step; "
                                    "a step of `rite run` does not stop what it did not start")
                    except (ProcessLookupError, PermissionError):
                        pass
    return None


def classify(cfg: Config, path: Path) -> dict:
    hit = protected_by(cfg, path if path.is_absolute() else cfg.root / path)
    if hit:
        return {"path": str(path), "blocked": True, "kind": "protected", "pattern": str(hit), "generator": None,
                "check": None, "message": f"rite guard: {path} is under {hit}, which is protected "
                                          f"({user_guards_path()} or [guards].protected) — never edit it."}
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
