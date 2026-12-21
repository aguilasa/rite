---
description: Stop a Rite run — now, or with --safe between two steps, keeping what the run did for the next one
argument-hint: "[cycle] [--safe] [--wait S]"
allowed-tools: Bash, Read, AskUserQuestion
parts: [cli]
---

# /rite:stop-run

Arguments: `$ARGUMENTS`

Stops the `rite run` driving a cycle. Never `kill` it yourself, never repair or discard what the run
left, never start a run.

1. `rite resolve-cycle [cycle] --json`; several live cycles and none named → ask which, never guess.
2. `rite run <c> --stop [--safe] [--wait S] --json`, in the foreground. With `--safe` give the Bash call a
   timeout of the wait plus 60 seconds (default wait: 600). Exit 1 with `no run of <c> is going` → say
   so; `--safe` alone still keeps what an earlier run left.
3. Read the JSON:
   - `stopped`: `flag` (between two steps), `term` (the step under way was killed), `kill` (the driver
     did not answer and was killed with its step), `already` (no run was going).
   - Without `--safe`: `left` names uncommitted files the cut step left; when it is not empty,
     `next` is `rite run <c> --stop --safe`, which keeps that work: say so.
   - With `--safe`: `kept` (per item, the `wip` commit holding its work so far), `state_commit` (the
     cycle's state the step left), `in_progress` (resumed first by the next run), `unknown` (files no
     item declares, left as they are).
4. `unknown` not empty → one AskUserQuestion, at most 4 questions, one per file (the rest named in the
   report): keep it (the user commits it), or drop it. Do neither yourself: give the git command for
   each answer (`git -C <repo> add … && git commit`, or `git -C <repo> checkout -- …` / `git clean -f
   …`) for the user to run. The next run refuses to start while they are there.

## Report

At most 15 lines: how it stopped · the `wip` commits (item, sha) · the items in progress · what is
left uncommitted · `next:` `/rite:run <c>`, or `land` when the run worked on its own branch
(`rite run <c> --land`).

<!-- rite:parts -->
