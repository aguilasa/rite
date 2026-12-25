---
description: Drive a Rite cycle — execute, review and fix run in the background, one session per step; only the decisions come to you
argument-hint: "[cycle] [--phase P] [--max-steps N] [--budget USD]"
allowed-tools: Bash, Read, AskUserQuestion
parts: [cli]
---

# /rite:run

Arguments: `$ARGUMENTS`

Works on no item here: `rite run` does, each step in a headless session of its own, so this
conversation holds only what the run reports. Never run a `/rite:` work command yourself in its place,
and never repair what a run left wrong unless the user asks.

1. `rite resolve-cycle [cycle] --json`; several live cycles and none named → ask which, never guess.
2. `rite run <c> [flags] --dry-run --json`. `next.kind` is `stop` → go to step 5 with that stop,
   starting nothing. Otherwise say in one line what starts (`next.prompt`, `next.why`) and the limits
   in force (`limits`: steps, budget — "no budget limit" when it is 0), and, when `estimate.low_s` is
   set, about how long to the next stop (`low_s`–`high_s`, approximate).
   `limits.bash` empty → the user has not said what a step may run: ask before starting, one
   AskUserQuestion call with two questions. **What may a step run?** — `sandbox` (any command, in a
   checkout of its own, confined by the OS sandbox: writes only there, no network), `open` (the same
   without the sandbox; pushes, resets and deletions outside the checkout still refused), `off` (only
   the commands the repository declares: safest, reviews see less). Recommend `sandbox`; when
   `limits.sandbox_problem` is set, put it in that option's description and recommend `open`.
   **For how long?** — this run only, or always in this project. Add `--bash <mode>` to the flags,
   and `--remember` for always.
3. Start `rite run <c> [flags] --json` with Bash **in the background** and end the turn's work there:
   no polling, no `sleep`. Each step is a paid session; the user may ask how it goes at any time —
   answer from `rite run <c> --log --tail 10 --json`, starting nothing. To stop it: `/rite:stop-run`
   (`--safe` lets the step under way end and keeps what it did) — never `kill`.
4. When the background command ends, read its JSON (`steps`, `cost_usd`, `stop`, `open_decisions`,
   `worktree`). `worktree` set → the run worked on its own branch, in its own checkout: nothing
   here moved. Before asking decisions, `rite run <c> --land --json` (fast-forward only; refused →
   report its message and stop). On any other stop, land nothing: give `worktree.land` in the report.
5. By `stop.reason`:
   - `decisions` → ask the queue: `rite decision list --cycle <c> --json`, then AskUserQuestion,
     oldest first, at most 4 questions per call, as many calls as it takes. Per question: the
     decision's `question` (its ID and `item` in the header), its `options` as written, the
     `recommended` one first with ` (Recommended)`, `context` as the description. Never answer for
     the user. Per answer: `rite decision answer <ID> --cycle <c> --answer "<label, or their words>"
     [--note "…"] --json`. At least one answered → back to step 3; none → report.
   - `gate`, `phase-done` → the phase is finished and reviewed: name its review file
     (`phase-<stop.phase>-review.md` in the cycle's folder), then report. The next phase starts when the user
     runs `/rite:run` again — never on your own.
   - `done` → report; `next:` is `/rite:close-cycle`, which is the user's to run.
   - `stopped` → the user stopped it (`/rite:stop-run`): report; the items left in progress resume first
     when the user runs `/rite:run` again — never on your own.
   - start refused because the last run was cut during a step (its message names `--stop --safe`) →
     tell the user `/rite:stop-run <c> --safe` keeps that work; start nothing.
   - `sandbox` → the OS sandbox cannot run here: give `stop.detail` and ask again with `open` or `off`.
   - anything else (`no-progress`, `step-failed`, `timeout`, `check`, `audit`, `blocked`,
     `max-steps`, `budget`) → `rite run <c> --log --tail 20 --json`, say which step stopped it and
     the shortest line that shows why, and what would let it go on. Start nothing.

## Report

At most 15 lines: `look_at` first when it is not empty (the tasks worth reading, with why) and `dropped` (findings a
step left out) ·
steps run (command, seconds, `nothing changed` where so) · cost · decisions asked
with their answers · `stopped:` reason and detail · `next:` one command.

<!-- rite:parts -->
