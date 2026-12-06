"""PreToolUse hook on Bash: block a command that would delete, move or overwrite a protected path
(``~/.config/rite/guards.toml`` or ``[guards].protected``), and, in a step of `rite run`, one that
would do so outside the checkouts the run works in, or signal a process the step did not start.

Reads the command's text, as the shell would not: it stops accidents, it is not a boundary (the
sandbox of `[run].bash = "sandbox"` is). Without rite.toml only the user's protected paths apply.
Exit 2 blocks the call and shows stderr to the model.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rite_lib import config, guard  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except (json.JSONDecodeError, ValueError):
        return 0
    command = str((event.get("tool_input") or {}).get("command") or "")
    if not command.strip():
        return 0
    cwd = Path(event.get("cwd") or ".")
    try:
        cfg = config.load_for_hook(cwd)
    except (config.NoConfig, config.ConfigError):
        cfg = None
    in_run = os.environ.get("RITE_RUN") == "1"
    try:
        roots = json.loads(os.environ.get("RITE_RUN_ROOTS") or "[]")
    except json.JSONDecodeError:
        roots = []
    if in_run and not roots and cfg is not None:
        roots = [str(cfg.root), *map(str, cfg.repo_paths().values())]
    why = guard.check_command(cfg, command, cwd, in_run=in_run, roots=roots)
    if why:
        print(why, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
