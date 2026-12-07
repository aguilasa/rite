"""Load and validate ``rite.toml`` (the repo-config layer)."""

from __future__ import annotations

import copy
import json
import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_NAME = "rite.toml"
REPOS_ENV = "RITE_REPOS"

DEFAULTS: dict = {
    "project": {
        "name": "",
        "docs_language": "en-US",
        "code_language": "en-US",
        "commit_language": "en-US",
        "session_language": "",  # the language commands reply in; empty keeps the session's
    },
    "paths": {
        "cycles_root": "docs/rite/cycles",
        "archive_dir": "docs/rite/cycles/archive",
        "profiles_dir": "docs/rite/profiles",
        "plans_dir": "docs/plans",
        "templates_dir": "",
        "link_style": "root-absolute",
        "default_cycle": "",
        "default_repo": "",
    },
    # name -> folder of a git repository outside the root (absolute, ~, or relative to rite.toml's folder):
    # Rite's documents stay in the root's own repository, the work lands in these
    "repos": {},
    "naming": {
        "task_id": "{prefix}-TASK-{n:02}",
        "fix_id": "FIX-{prefix}-{n:03}",
        "task_file": "{n:02}-{slug}.md",
        "fix_file": "{id}.md",
        "progress_file": "progress.md",
        "fixes_file": "fixes.md",
        # the state: the markdown files above are views rendered from these
        "progress_state": "progress.json",
        "fixes_state": "fixes.json",
        "profile_file": "{cycle}.md",
        "pitfalls_file": "{cycle}.pitfalls.md",
    },
    # each value is a title or a list of them: the first is the one Rite writes, all are read
    "sections": {
        "execution_log": "Execution Log",
        "phase_checks": "Phase-specific checks",
        "phase_label": "Phase",
        "dependency_graph": "Dependency graph",
        "evidence": "Evidence",
        "verification": "Verification",
        "files": "Files",
        "scope": "Scope",
        "gates": "Gates",
        "serialized_resources": "Serialized resources",
        "confirmed_decisions": "Confirmed decisions",
        "generated_artifacts": "Generated artifacts",
        "done_criteria": "Done criteria",
    },
    "commit": {
        "style": "conventional",
        "co_author_footer": True,
        "bookkeeping": "separate-commit",
        "push": "on-request",
        "never_stage": [],
        "ticket_format": "Refs: {ticket}",
    },
    "guards": {
        "read_only": [],
        "read_only_reason": "",
        "generated": [],
        # paths outside the repository no command may delete, move or overwrite (~ expanded); the user's
        # own list, for every project, is ~/.config/rite/guards.toml: protected = ["~/ROMs"]
        "protected": [],
    },
    "gates": {"global": [], "shell": "bash"},
    "resources": {"serialized": []},
    "vocab": {"task_types": ["feature", "tool", "research", "verification", "closing"]},
    "profile": {"max_kb": 12},
    "output": {"context_kb": 24},
    # inline_triage_max_output_kb: break-even of holding a fix's reproduction inline against starting
    # its reproducer, measured on a small example (docs/tokens/2026-09-24-fixall-as-is-vs-inline.md);
    # a repository measures its own with `rite tokens --suggest-limits`
    # reproduce_timeout_s: a fix's command past it is killed with its children — a run that never
    # ends tells nothing, and held `rite reproduce --all` silent for half an hour
    # review_parallel: reviewers per wave of /rite:review-all — each is a whole agent context
    "limits": {"read_kb": 8, "delegate_above_kb": 5000, "sweep_hits": 40, "inline_triage_max_output_kb": 7,
               "reproduce_timeout_s": 300, "review_parallel": 4},
    "status": {"review_age_days": 7},
    "hooks": {"stop_check": False},
    # true: execute, review and fix end with their open decisions asked, recommended options first
    "decisions": {"recommend": False},
    # `rite run`: the program that drives a cycle, one headless session per step
    # phase_gate: human — stop when a phase is finished and reviewed; auto — go on to the next
    # max_fix_rounds: a fix deeper than this in fixes on fixes is handed to the user, not retried
    # budget_usd / step_budget_usd: 0 is no limit; skip_permissions is for a throw-away machine only
    # auto_allow: a step is given the Bash rules `rite permissions` lists, besides allowed_tools
    # claude_args: --strict-mcp-config starts a step without the user's MCP servers, whose tool lists were
    # measured at over half of a step's cost
    # worktree: the run works in a checkout of its own, on the branch rite/run-<cycle>; worktree_bash: and
    # there every Bash command is allowed — the user's tree and branch are out of reach, the machine is not
    # notify: a command run when the run stops (RITE_RUN_CYCLE, _STOP, _DETAIL, _COST, _STEPS in its environment)
    # phase_budget_usd: what one phase may cost, 0 no limit; anomaly_factor: a step costing this many times
    # the median of its kind stops the run after it (0 off; needs three earlier steps of the kind)
    # max_minor_rounds: a medium or low fix deeper than this in fixes on fixes is the user's to decide
    # model_escalate: the model of a fix step once a fix is a repair of a repair
    # stability_runs: a new fix's Evidence is run this many times; exits that differ make it the user's
    # env_strip: a step's environment loses what looks like a secret (*_TOKEN, *_KEY, …) unless env_keep names it
    # second_review: a reviewed task that `rite risk` scores worth a look gets one more review, told to
    # look where the first did not, before its phase is reviewed as a whole
    # control: after a step closes tasks, their done criteria are run at the commit before the work; one
    # that passed there already measures nothing, and is listed for the user at the gate
    # live: a step's output is read as it comes (stream-json), so the board shows what it is doing and
    # the raw stream is kept beside the journal; false waits for the one JSON object at the end
    # verify: after a step closes fixes, the Verification of every closed fix of the same task is run again
    # bash: what a step may run — "sandbox" every Bash command, in a checkout of its own, confined by the
    # OS sandbox (writes to the checkouts and sandbox_write, no network but sandbox_network); "open" the
    # same without the sandbox; "off" the rules `rite permissions` lists; "" not decided yet: the run asks
    # when it can, otherwise "off". denied_tools: rules added to those always denied with Bash
    # (git push, reset --hard, clean, sudo, …). sandbox_sockets: unix sockets a step may use (an X display)
    "run": {"claude": "claude", "model": "", "model_execute": "", "model_review": "", "model_fix": "",
            "permission_mode": "acceptEdits", "allowed_tools": [], "auto_allow": True, "skip_permissions": False,
            "claude_args": ["--strict-mcp-config"], "phase_gate": "human", "max_steps": 40, "max_fix_rounds": 3,
            "step_timeout_s": 2700, "budget_usd": 0, "step_budget_usd": 0, "verify": True,
            "worktree": False, "worktree_bash": True, "control": True,
            "notify": "", "phase_budget_usd": 0, "anomaly_factor": 4, "max_minor_rounds": 1,
            "model_escalate": "", "stability_runs": 3, "env_keep": [], "env_strip": True, "sandbox": False,
            "second_review": False, "live": True, "bash": "", "denied_tools": [], "sandbox_write": [],
            "sandbox_network": [], "sandbox_sockets": []},
}

ENUMS = {
    ("gates", "shell"): {"bash", "system"},
    ("paths", "link_style"): {"root-absolute", "relative"},
    ("commit", "style"): {"conventional", "free"},
    ("commit", "bookkeeping"): {"separate-commit"},
    ("commit", "push"): {"never", "on-request", "after-each-item"},
    ("run", "phase_gate"): {"human", "auto"},
    ("run", "bash"): {"", "sandbox", "open", "off"},
}

TASK_STATUSES = ("pending", "in-progress", "done", "blocked", "skipped")
# a blocked fix waits on the environment (emulator, credential, hardware) and names in `unblocked_by`
# the command that passes once it is there; Rite runs it to re-evaluate the block
# a deferred fix is real and still there, left out of the cycle by the user's decision (`rite defer`):
# closed, with its reason and where it is tracked, and no commit borrowed
FIX_STATUSES = ("pending", "in-progress", "done", "blocked", "stale", "deferred")
# open is debt still owed — a blocked fix is waiting, not gone; closed is history. Counting open is not
# picking: the pickers (next fix, batch-plan) leave blocked out where they pick
OPEN_FIX_STATUSES = ("pending", "in-progress", "blocked")
CLOSED_FIX_STATUSES = ("done", "stale", "deferred")
SEVERITIES = ("critical", "high", "medium", "low")
# done_commit of an item closed with --no-repo: its only artifact lives outside git. Not hex, never a SHA.
NO_COMMIT = "none"


REPO_NAME = re.compile(r"^[A-Za-z0-9][\w.-]*$")


class ConfigError(Exception):
    pass


class NoConfig(ConfigError):
    pass


@dataclass
class Config:
    root: Path
    data: dict

    def __getitem__(self, section: str) -> dict:
        return self.data[section]

    def path(self, key: str) -> Path:
        value = self.data["paths"][key]
        return (self.root / value).resolve() if value else self.root

    def repo_paths(self) -> dict[str, Path]:
        """`[repos]` resolved: name -> absolute folder (relative paths from rite.toml's folder).

        `RITE_REPOS` (a JSON object, name -> folder) replaces the folder of the names it gives: a run in
        worktrees points each repository at its own checkout without rewriting rite.toml."""
        paths = {name: (self.root / Path(value).expanduser()).resolve()
                 for name, value in self.data["repos"].items()}
        try:
            moved = json.loads(os.environ.get(REPOS_ENV) or "{}")
        except json.JSONDecodeError:
            moved = {}
        for name, value in (moved.items() if isinstance(moved, dict) else ()):
            if name in paths and isinstance(value, str) and value:
                paths[name] = Path(value).resolve()
        return paths

    @property
    def link_style(self) -> str:
        return self.data["paths"]["link_style"]


def find_root(start: Path) -> Path:
    start = start.resolve()
    for candidate in [start, *start.parents]:
        if (candidate / CONFIG_NAME).is_file():
            return candidate
    raise NoConfig(f"no {CONFIG_NAME} found in {start} or any parent (run /rite:init)")


def _merge(defaults: dict, user: dict, where: str, errors: list[str]) -> dict:
    out = copy.deepcopy(defaults)
    for key, value in user.items():
        if key not in defaults:
            errors.append(f"unknown key [{where}].{key}" if where else f"unknown section [{key}]")
            continue
        if isinstance(defaults[key], dict):
            if not isinstance(value, dict):
                errors.append(f"[{key}] must be a table")
                continue
            # [repos] holds the user's own names, not keys of Rite's
            out[key] = dict(value) if key == "repos" and not where else _merge(defaults[key], value, key, errors)
        else:
            out[key] = value
    return out


def load(root: Path | None = None, *, start: Path | None = None) -> Config:
    if root is None:
        root = find_root(start or Path.cwd())
    root = Path(root).resolve()
    file = root / CONFIG_NAME
    if not file.is_file():
        raise NoConfig(f"no {CONFIG_NAME} in {root} (run /rite:init)")
    return parse(root, file.read_text(encoding="utf-8"))


def load_for_hook(cwd: Path) -> Config:
    """The config a hook enforces: found from the event's cwd, else from the session's project folder —
    a session started in Rite's documents that `cd`s into an external repository keeps its guards."""
    try:
        return load(start=cwd)
    except NoConfig:
        project_dir = os.environ.get("CLAUDE_PROJECT_DIR")
        if not project_dir:
            raise
        return load(start=Path(project_dir))


def parse(root: Path, text: str) -> Config:
    """Build a Config from TOML text (used by load, and by migrations before rite.toml exists)."""
    try:
        user = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{CONFIG_NAME}: {exc}") from exc
    errors: list[str] = []
    data = _merge(DEFAULTS, user, "", errors)
    for (section, key), allowed in ENUMS.items():
        if data[section][key] not in allowed:
            errors.append(f"[{section}].{key} = {data[section][key]!r}; expected one of {sorted(allowed)}")
    for key in ("task_id", "fix_id", "task_file", "fix_file"):
        value = data["naming"][key]
        values = value if isinstance(value, list) else [value]
        if not values or not all(isinstance(v, str) and v.strip() for v in values):
            errors.append(f"[naming].{key} must be a template string or a non-empty list of them")
    for key, value in data["sections"].items():
        values = value if isinstance(value, list) else [value]
        if not values or not all(isinstance(v, str) and v.strip() for v in values):
            errors.append(f"[sections].{key} must be a title or a non-empty list of them")
    fmt = data["commit"]["ticket_format"]
    if not isinstance(fmt, str) or "{ticket}" not in fmt:
        errors.append("[commit].ticket_format must be a string containing {ticket}")
    if not isinstance(data["project"]["session_language"], str):
        errors.append("[project].session_language must be a language tag such as \"pt-BR\", or \"\"")
    if not isinstance(data["commit"]["co_author_footer"], bool):
        errors.append("[commit].co_author_footer must be true or false")
    if not isinstance(data["decisions"]["recommend"], bool):
        errors.append("[decisions].recommend must be true or false")
    for name, value in data["repos"].items():
        if not REPO_NAME.match(name):
            errors.append(f"[repos].{name}: a name is letters, digits, '.', '_' or '-', "
                          "starting with a letter or digit")
        if not isinstance(value, str) or not value.strip():
            errors.append(f"[repos].{name} must be the path of a git repository")
    if not isinstance(data["paths"]["default_repo"], str):
        errors.append("[paths].default_repo must be a repository name")
    protected = data["guards"]["protected"]
    if not isinstance(protected, list) or not all(isinstance(v, str) and v.strip() for v in protected):
        errors.append("[guards].protected must be a list of paths")
    for gen in data["guards"]["generated"]:
        if not isinstance(gen, dict) or "paths" not in gen or "generator" not in gen:
            errors.append("[[guards.generated]] entries need 'paths' and 'generator'")
    for res in data["resources"]["serialized"]:
        if not isinstance(res, dict) or "name" not in res:
            errors.append("[resources].serialized entries need a 'name'")
    for key in ("inline_triage_max_output_kb", "reproduce_timeout_s"):
        limit = data["limits"][key]
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or limit <= 0:
            errors.append(f"[limits].{key} must be a number > 0")
    run = data["run"]
    for key in ("max_steps", "max_fix_rounds", "max_minor_rounds", "stability_runs"):
        if isinstance(run[key], bool) or not isinstance(run[key], int) or run[key] < 0:
            errors.append(f"[run].{key} must be an integer >= 0")
    timeout = run["step_timeout_s"]
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or (timeout < 0 and timeout != -1):
        errors.append("[run].step_timeout_s must be a number >= 0 (0 or -1: no time limit)")
    for key in ("budget_usd", "step_budget_usd", "phase_budget_usd", "anomaly_factor"):
        if isinstance(run[key], bool) or not isinstance(run[key], (int, float)) or run[key] < 0:
            errors.append(f"[run].{key} must be a number >= 0")
    for key in ("skip_permissions", "verify", "auto_allow", "worktree", "worktree_bash", "control", "env_strip", "sandbox", "second_review", "live"):
        if not isinstance(run[key], bool):
            errors.append(f"[run].{key} must be true or false")
    if not isinstance(run["notify"], str) or not isinstance(run["model_escalate"], str):
        errors.append("[run].notify and [run].model_escalate must be strings")
    for key in ("allowed_tools", "claude_args", "env_keep", "denied_tools", "sandbox_write", "sandbox_network",
                "sandbox_sockets"):
        if not isinstance(run[key], list) or not all(isinstance(v, str) for v in run[key]):
            errors.append(f"[run].{key} must be a list of strings")
    cap = data["limits"]["review_parallel"]
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
        errors.append("[limits].review_parallel must be an integer >= 1")
    if errors:
        raise ConfigError(f"{CONFIG_NAME}: " + "; ".join(errors))
    return Config(root=root, data=data)
