# `rite run` — a cycle driven for you

The commands each do one kind of work and stop; a person reads `next:` and types the next one.
`rite run <cycle>` is that person: it reads the state, picks the command, runs it in a headless
session of its own (`claude -p`), checks what the step left, and goes on. You are called for what is
yours to decide.

```sh
rite run my-cycle --dry-run     # the first step and its command line; runs nothing
rite run my-cycle               # until a phase is finished and reviewed, or something needs you
rite run my-cycle --phase 2     # only that phase
rite run my-cycle --log         # what past runs did
```

From a session, `/rite:run [cycle]` starts the same run in the background, asks you its queued
decisions when it stops on them and starts it again; the conversation holds only what the run reports.

Each step is a fresh session: the context of one never grows into the next, and a run that stops
resumes from the state, not from a transcript.

> **Experimental.** `rite run` is new in this version. It was proven end to end with Claude Code
> 2.1.336 on Linux, on the two examples (`tests/e2e/run_driver.py`) and on one phase of a real
> product (a C++ game with a build, a GUI and a separate documents repository). It spends real money
> without asking: always give it `--budget`. A run on another Claude Code says so when it starts
> (`claude --version` is in the journal's `start`); macOS should behave as Linux, Windows has not been
> run (a timed-out step is killed with `taskkill /T`).

## The order

Per phase, in the cycle's order:

```
/rite:execute-phase   every task of the phase that can run
/rite:review-all      the tasks it finished
/rite:fix-all         the fixes the reviews opened — and again while fixes remain
/rite:review-phase    the phase as a whole, once nothing is left to do, review or fix
/rite:fix-all         what the phase review opened
```

Critical and high fixes go first. A blocked task or fix is re-checked once per run. A phase that
waits only on you does not hold the next one: what can run, runs.

## Where it stops

| Stop | Meaning | Exit |
|---|---|---|
| `gate` | a phase is finished and reviewed (`[run].phase_gate = "human"`): look at it, run again | 0 |
| `decisions` | nothing left to pick; the queue waits for you — `/rite:decide`, run again | 0 |
| `done` | every phase finished and reviewed: `/rite:close-cycle` (never run for you) | 0 |
| `phase-done` | with `--phase`: that phase is finished and reviewed | 0 |
| `blocked` | what is left waits on blocked items no command here can unblock | 1 |
| `permission` | a step was denied a tool call and changed nothing: the stop names the call; allow what is safe in `[run].allowed_tools` | 1 |
| `no-progress` | a step changed nothing — the same step would run again | 1 |
| `step-failed`, `timeout` | the session failed, ended while subagents it started still ran, or ran past `[run].step_timeout_s` (`0`: no limit) | 1 |
| `check` | the step left the bookkeeping inconsistent (`rite check --quick`) | 1 |
| `audit` | the step left uncommitted files, rewrote history, committed a read-only path, or committed a generated path its `check` rejects | 1 |
| `max-steps`, `budget` | `[run].max_steps`, `[run].budget_usd` or `[run].phase_budget_usd` reached | 1 |
| `anomaly` | a step cost several times the median of its kind (`[run].anomaly_factor`) | 1 |
| `stopped` | `rite run <cycle> --stop --safe` (`/rite:stop-run --safe`) asked it to stop between two steps | 0 |
| `interrupted` | the driver got SIGTERM or SIGHUP (its terminal or session ended, or `rite run <cycle> --stop`): the step and the block under way were killed | 1 |
| `sandbox` | `[run].bash = "sandbox"` and the OS sandbox cannot run on this machine; no step ran | 1 |

After a stop with exit 1, read `rite run <cycle> --log`, repair, and run again: the run resumes from
the state.

## What a step may not decide

A step has nobody to ask. Its session is told
([`rite_lib/run_rules.md`](../rite_lib/run_rules.md)) to take a recommended option only where the
choice affects that run alone, listing it as `assumed:`, and to **queue** what is yours: deferring a
fix, a gap becoming a task, a guarded path, later work pulled ahead, anything that deletes, moves or
overwrites, a permission it was denied. The item waits, blocked on the decision
([decision queue](CONCEPTS.md#decision-queue)); the rest goes on.

The driver itself queues one decision: a fix more than `[run].max_fix_rounds` deep in fixes on fixes
is not retried. Its repairs keep needing repair; you choose between going on, deferring it, and
fixing it by hand.

## Rounds of fixes that end

A limit of rounds bounds the loss; these keep the loop from starting a round that cannot help. Each
hands the fix to you as a decision, already named:

| Kind | When |
|---|---|
| `rounds` | a fix more than `max_fix_rounds` deep in fixes on fixes — or, for a `medium` or `low` one, more than `max_minor_rounds`: after the first round only `critical` and `high` are retried alone |
| `stalled` | two rounds of `fix-all` in a row left a task with as many open fixes as before |
| `regression` | the same closed fix turned red a second time: repairs are undoing each other |
| `unstable` | the Evidence of a fix just opened gave different exit codes over `stability_runs` runs |

A decision of kind `rounds` or `stalled` carries the chain of earlier repairs with their commits.
`rite context` gives a fix that is a repair of a repair the same chain, so the next try reads what was
tried. `[run].model_escalate` names a stronger model for a fix step once such a fix is open.

## What it costs

- `rite run --dry-run` prices the steps ahead: `low` if no review finds anything, `high` with one
  round of fixes per phase, by the median of what each kind of step cost in this repository — or, before
  any ran here, by a measurement on a small example, which a real repository exceeds.
- It times them too, approximately: each step's items (the tasks a phase still has, those awaiting
  review, the open fixes) times the median seconds per item that kind of step took here (`low_s`,
  `high_s`; older journals, which did not count items, give the median per step). A kind this cycle
  never ran takes the times of the repository's other cycles; with no step run here at all there is no
  time, rather than an invented one. The driver says how long each step usually takes as it starts it,
  and the board shows the time left of the step under way and of the run to its next stop.
- Limits: `budget_usd` for the run, `phase_budget_usd` for a phase (past runs included),
  `step_budget_usd` for one session, `max_steps`. A step several times dearer than its kind stops the
  run (`anomaly`).
- `[run].notify` runs a command when the run stops, so it does not wait hours for you unnoticed:
  `notify = 'notify-send "rite $RITE_RUN_CYCLE" "$RITE_RUN_STOP: $RITE_RUN_DETAIL"'`.
- Waiting costs nothing: the driver is a plain process, and a run stopped on decisions holds no session.
- `rite stats` counts what the runs of a cycle spent and wasted.

What runs cost, measured (December 2026, Claude Code 2.1.336):

| Where | One phase, execute to phase review | Dearest step |
| --- | --- | --- |
| `examples/node-minimal` (2 tasks, Sonnet) | $1.30 | — |
| a C++ game (4 tasks, the default model, builds and runs the game in every review) | about $30 | `review-all`, about $4.40 per task |

A review that builds and tests is the dearest step: each task's reviewer rebuilds and reruns what the
task claimed. Size `--budget` on the first phase, then let `--dry-run` price the rest from this
repository's own steps.

## Criteria that measure nothing

A reviewer reruns a task's done criteria; a criterion that would have passed with nothing done
approves anything. After a step that closes tasks, the driver runs each one's criteria at the commit
before its work, in an exported copy (`rite control`, no model). One that exits 0 there with the same
output it gives after is `weak`; the run goes on, and lists the task as **worth a look** when it
stops, so the gate of a phase points you at the few tasks to read. `rite check` warns, before the
work, of a criterion that names no command or file at all. `[run].control = false` turns this off.

## Where to look, and what reviews let through

A run stops at the gate of a phase with a short list, not with "read everything":

- **worth a look** — the done tasks `rite risk` scores 3 or more, with the reasons: lines changed,
  files outside the declared list, repairs on repairs, fixes found after the task's review, criteria
  green before the work, a large change its review found nothing in. Counted from git and the state;
  it ranks, it does not judge.
- **dropped findings** — what a step left out for lack of runnable evidence, recorded with
  `rite run <cycle> --note … --kind dropped` instead of vanishing with the session.
- `[run].second_review = true` gives each task worth a look one more review, told to look where the
  first did not; what it finds is opened as fixes and repaired before the phase is reviewed.

`rite stats` gives the number that says whether the automatic reviews can be trusted: **escapes**,
the fixes opened on a task after its review, over the reviews measured. Start with
`phase_gate = "human"`; relax it when that rate stays low.

## Repairs that did not hold

A fix closed as `done` is not taken at its word. After a step that closes fixes, the driver runs the
Verification of every closed fix that goes back to the same task (`rite verify`, no model). One that
is red is a repair that did not hold, or one a later repair undid: it gets a fix of its own —
`<FIX> is red again: its verification fails at HEAD` — with the commands and their output as
Evidence, and the repair that broke it as origin, so `max_fix_rounds` counts it. The second time the
same fix turns red, repairs are undoing each other: the new fix waits on your decision (go on, defer,
by hand, or the criteria contradict each other). The verification of the repair of a repair failing is
the first fix red once more, never a second problem. `[run].verify = false` turns this off.

A Verification with no command gives no verdict (`none`): write one in every fix.

A result written after the command on its own line (`$ make check   ->  5 passed`) is read as a note,
not as part of the command. Files those commands leave behind (a cache, an output file) are stashed in
that repository — `git stash list` shows them as `rite run: left by …` — so the next step starts from
a clean tree and nothing is deleted.

Never done by a run: closing the cycle, a retro, a push (`[commit].push = "after-each-item"` is
ignored inside a step), a deletion.

## Permissions

A headless session cannot show a permission prompt: what is not allowed is denied. By default a step
runs with `--permission-mode acceptEdits` and three allow lists: the project's own settings
(`.claude/settings.json`), `[run].allowed_tools`, and the rules Rite generates from what the
repository declares (`[run].auto_allow`). `rite permissions <cycle>` prints the generated ones:

- Rite's own CLI;
- the git a cycle uses — `status`, `diff`, `log`, `add`, `commit`, `stash` and other reads; never
  `push`, `reset`, `clean`, `checkout`, `rebase`;
- read-only tools a command line is piped through (`grep`, `head`, `cat`, `ls`, …);
- every `[gates].global` command;
- the commands the open items name: `$ ` lines of their fences, and the first code span of a bullet.

A denied command comes back as a queued decision, or as the stop `permission` when the step could do
nothing without it. The allow list grows by your answer, not by the session's need.

What a real run showed (`examples/python-minimal`, 2026-12-04): the generated list carries the main
thread of a step, but workers and reviewers also run commands nobody wrote down beforehand — a `cd`
into an exported copy, a pipe through a tool not listed — and are denied those. The run degrades
without breaking (a task done in the main thread, a finding dropped for lack of output, a decision
queued), but a review is thinner than one with Bash allowed. For full reviews, give steps Bash with
`[run].bash` (below).

Measured again on `examples/node-minimal` with Claude Code 2.1.336 (2026-12-06), the generated
list alone (`bash = "off"`, nothing in `allowed_tools`) drove the cycle to `done` for $1.42,
the planted defect found and repaired. Of 16 denied calls, all were Bash lines a reviewer wrote on
its own: several commands joined by `;` or `&&`, a `cd` into the checkout first, a criterion's
command with other arguments. The step's rules tell the main thread to run one command per call;
subagents do not see them. Before the generators of `[[guards.generated]]` were allowed, the same run
stopped on its first task. `python tests/e2e/run_driver.py --bash off` repeats this run.

The same run measured cost: a step started with the user's MCP servers cost $1.41; the same kind of
step without them, $0.54. `[run].claude_args` defaults to `["--strict-mcp-config"]` for that reason;
set it to `[]` when a step needs a server.

`[run].skip_permissions = true` passes `--dangerously-skip-permissions`. Use it only on a machine you
can throw away (a container, a VM): the audit below reports damage, it does not prevent it.

### Bash: ask once, then three modes

Whether a step may run every Bash command is asked once, before the first step: `/rite:run` asks
after its dry run when `[run].bash` is empty, and `rite run` asks in a terminal (never from cron or a
pipe, where an empty `bash` acts as `off`). The answer is good for this run, or — `--remember` —
written to `[run].bash` of `rite.toml` and committed (`chore(rite): run bash = …`).
`rite run --bash {sandbox,open,off}` answers without the question.

| `[run].bash` | What a step gets |
| --- | --- |
| `"sandbox"` (recommended) | a checkout of its own, every Bash command, confined by Claude Code's OS sandbox: writes only in the run's checkouts, their git directories, the temp folder and `[run].sandbox_write`; no network but `[run].sandbox_network`; no Unix sockets but `[run].sandbox_sockets`; `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.config/gh`, `~/.netrc`, `~/.git-credentials` and the protected paths unreadable |
| `"open"` | a checkout of its own and every Bash command, with the guards below but no sandbox |
| `"off"` | only the generated rules above |
| `""` | not decided yet: asked when it can be, `off` otherwise (`worktree_bash = true` with `worktree = true` keeps meaning `open`, as before) |

`sandbox` and `open` turn on `worktree` by themselves; `--no-worktree` with either is refused. The
sandbox is started with `failIfUnavailable`: a step never runs unconfined when `sandbox` was asked.
Before the first step, the driver checks what Linux needs (`bwrap`, `socat`, and a user namespace
inside another one) and stops with `sandbox` when one is missing, naming it. Some distributions
forbid the nested namespace through an AppArmor profile for `bwrap`; on such a machine the sandbox
cannot run until that profile is changed, which is the machine owner's call: choose `open` or `off`
meanwhile. macOS needs nothing; Windows has no sandbox.

Whenever a step has every Bash command (`sandbox` or `open`), these hold as well:

- **denied outright** (`--disallowedTools`, which wins over any allow rule): `git push`,
  `git reset --hard`, `git clean`, `git checkout --`, `git restore`, `git branch -D`,
  `git worktree remove`, `git filter-branch`, `git update-ref -d`, `git reflog expire`,
  `git gc --prune`, `sudo`, `doas`, `rm -rf /`, `rm -rf ~`, `chmod -R`, `chown -R`, `mkfs`, `dd`, and
  what `[run].denied_tools` adds. A rule is matched per part of a compound command, but `sh -c` gets
  past it: the layers below do not rely on it;
- **no credentials**: the step's environment loses `SSH_AUTH_SOCK`, `SSH_AGENT_PID`, `GIT_ASKPASS`,
  `SSH_ASKPASS`, `GPG_AGENT_INFO` and inherited `GIT_CONFIG*`, besides the secrets of `env_strip`;
- **git without network**: `protocol.allow=never` (local paths stay allowed) through `GIT_CONFIG_*`,
  so a push, fetch or clone to a remote fails in git itself; the driver, outside the session, still
  compares branches;
- **a ref before every step**: `refs/rite/before/<run>/<n>` holds each repository's HEAD before the
  step (the last five runs are kept); when the audit finds history rewritten it names the
  `git reset --keep` that goes back;
- **a hook on Bash** (`hooks/guard_bash.py`, in every session the plugin is loaded in, not only a
  run's): a command that would delete, move, truncate or overwrite (`rm`, `mv`, `shred`, `truncate`,
  `find -delete`, `git clean`, `dd of=`, `>`) a path under a protected path is refused. Inside a run
  (`RITE_RUN=1`) it also refuses such a command on a path outside the run's checkouts, the temp folder
  and `sandbox_write`, `pkill`/`killall`, and `kill` of a process the step did not start. It reads the
  command's text: it catches accidents, not a step bent on getting past it.

Protected paths are the user's, for every project: `~/.config/rite/guards.toml` (or
`$XDG_CONFIG_HOME/rite/guards.toml`) holds `protected = ["~/ROMs", "~/Documents"]`; a project adds
its own in `[guards].protected`. The edit hook refuses an edit or a write there too.

The run's `start` in the journal records the mode (`bash`), whether the sandbox is on and the denied
rules; the board shows the mode beside the run (`Bash: open` in yellow).

### A checkout of its own

`[run].worktree = true` (or `rite run --worktree`) makes the run work in a git worktree, on the branch
`rite/run-<cycle>`, under `~/.cache/rite/worktrees/`. Your working tree and your branch do not move
while it runs; `rite run <cycle> --land` brings its commits here, by fast-forward or not at all.
Answer decisions after landing: the next run fast-forwards its branch to yours. When both moved, the
run refuses to start and says so. It needs a clean tree here (it starts from HEAD). With `[repos]`,
each named repository gets a checkout of its own on the same branch, the steps find them through
`RITE_REPOS` (which overrides the paths of `rite.toml` for that run), and `--land` moves every
repository or none. A workspace (`rite.toml` outside git) has nothing to branch: run without it.

There, with `bash = "sandbox"` or `"open"`, a step may run any Bash command: workers and reviewers
run what nobody listed beforehand, and a review without Bash is a thin one. `open` keeps your tree
and branch out of reach and the guards above in force, not the whole machine: for code you do not
trust, use `sandbox`, or a container.

A step is started with `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` (unless the variable is already
set): a session with no terminal waits only a few minutes for subagents started in the background
and then stops them, so a wave of reviewers that build and test would never report. Should a session
still end over its subagents, the run stops (`step-failed`) and names them.

After every step the driver checks, without a model: nothing uncommitted is left in any repository
of the project, no history was rewritten, and no commit of the step touched a read-only path of
`[guards]` — a path written from the shell, which the edit hook cannot see, is caught here. A
generated path in a commit is judged by its entry's `check`, run in the path's repository: a build
that runs the generator changes its output, and that is no fault. An entry with no `check` cannot
tell the generator from a hand: the change is noted in the step's record (`generated`) and the run
goes on.

The board (`/rite:board`) shows the last run of a cycle as it happens: the step that runs now and
for how long (the journal gets a `step-start` before each session), what was spent against the
budget, the steps against `max_steps`, the step's time against `step_timeout_s`; each finished step
with the items it closed, the fixes it opened, its turns and tokens, what it was denied, what the
audit found and what the driver did after it (verifications, weak criteria, dropped findings,
stashes); why the run stopped with one line on what lets it go on; the tasks worth a look; the
runs before it; and the decisions that wait. The list of cycles marks the ones being driven.

While a step runs, its session is read as it prints (`[run].live`, on by default: the step is started
with `--output-format stream-json`). The board shows the step's last actions — the command a Bash call
runs, the file an edit touches, which subagent did it —, the subagents at work, turns and tokens, the
commits made so far, and warns when the session has printed nothing for five minutes. Only the run
is fetched again as it moves, not the whole cycle. What a step runs may quote the project: a board
bound to another address than this machine (`--host`) serves the counters only, unless started with
`--show-activity`. Each step's raw stream is kept beside the journal, in `run-<cycle>/<run>-<n>.jsonl`,
for the last five runs. Past `step_timeout_s` the session is killed with everything it started; with `0` it is never killed
for time, and the board shows how long it has run.

Around the step: the phase's rail (execute → review → fix → phase review, with where the run is),
what the steps left would cost by this repository's own history, and — once stopped — the step a new
start would run. A run in a checkout of its own (`--worktree`) is shown from there until it lands,
with a line saying so: this checkout's items do not move before `--land`. It is shown from there as
well while the cycle's files there have changes not committed yet — a task or fix a step started —,
which a `--land` would not bring. The tab's title carries
the run's state (▶ running, ■ stopped on a problem, ❓ a decision waits), and `notify me` asks the
browser for a notification when the run stops or queues a question.

## Stopping a run

`rite run <cycle> --stop` (`/rite:stop-run`) stops the run going on the cycle now: the driver kills the
step under way and writes its stop; one that does not answer in 15 s is killed with its step (the
journal keeps the step's pid). The step's work is cut wherever it was.

`--stop --safe` lets the step under way end and stops before the next one (`stopped`). A step still
going after `--wait` seconds (default 600) is cut as above. Then, and also when no run is going (a run
killed by hand), it keeps what the run left, in the run's checkout when it had one:

- the cycle's own files a step changed and did not commit (an item marked in progress) are committed
  as bookkeeping (`salvage`);
- a file an item in progress declares in its `files` is committed as that item's work in progress
  (`wip: …`, with its `Refs:`), and its Execution Log says so (**Interrupted**). The item stays in
  progress, and the next run resumes it first, on top of that work; at close the commit is listed as
  an earlier commit of the item;
- anything else is listed (`unknown`), never committed or discarded: yours to keep or drop.

A run started after one that was cut during a step, with files still uncommitted, is refused before
its first step and names `--stop --safe`; in a checkout of its own, so is the run's checkout.

## Unattended, on a schedule

`rite run` is a plain program: anything that starts a command can start it, and it resumes from the
state. A cron line that drives a cycle every night, in its own checkout, within a budget, and tells
you why it stopped:

```sh
0 2 * * *  cd ~/code/project && rite run my-cycle --worktree --budget 5 >> ~/.cache/rite/my-cycle.log 2>&1
```

with `[run].notify` set to whatever reaches you (`notify-send`, a mail command, a webhook). In the
morning: `rite run my-cycle --log`, `/rite:decide` for what waits, `rite run my-cycle --land` to take
the work. One driver per cycle: a second start while one runs is refused. The session it starts needs
Claude Code signed in for that user; nothing here runs in a cloud, and a run started from a hosted
scheduler is the same command on that machine.

## The run's own files

The journal (`run-<cycle>.jsonl`: each step's command, seconds, cost, whether it changed anything,
and each stop), the lock that keeps one driver per cycle, a stop request (`run-<cycle>.stop`) and the
answers given while a step ran (`answers-<cycle>.json`) live in `.git/rite/`: never tracked,
never in the way of a clean tree. `rite run <cycle> --log [--tail N] [--json]` reads the journal.

## Settings

`[run]` in `rite.toml` — see [CONFIG.md](CONFIG.md#run). `--gate`, `--max-steps` and `--budget`
override one run.
