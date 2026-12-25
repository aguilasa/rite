# Changelog

All notable changes to this project are documented here. Versions follow [SemVer](https://semver.org/).

## [0.46.0] — 2026-12-25

### Added

- **How long a run has left, approximately**: each step is timed by the items it has in hand (the
  journal now counts them, `units`) and the median seconds per item of its kind here, or of the
  repository's other cycles for a kind this one never ran; nothing is shown before any step ran.
  `rite run --dry-run` says about how long to the next stop (`estimate.low_s`/`high_s`), the driver
  how long each step usually takes as it starts it, and the board the time left of the step under way
  and of the run, beside its cost.

## [0.45.0] — 2026-12-21

### Added

- **`/rite:stop-run [cycle] [--safe]`** (`rite run <cycle> --stop [--safe] [--wait S]`): stops the run
  going on a cycle. Plain, now: the step under way is killed (the driver, or, when it does not answer,
  the step's process group, whose pid the journal now keeps). With `--safe` the step under way ends
  first and the run stops before the next one (stop `stopped`, exit 0); past `--wait` it is cut. Then
  what the run left is kept for the next one, in the run's own checkout when it had one: the cycle's
  uncommitted state as bookkeeping, a declared file of an item in progress as that item's `wip` commit
  (with its `Refs:`, an **Interrupted** line in its log; the next run resumes it first), and anything
  else listed, never discarded.

### Changed

- **A run started after one cut during a step is refused before it pays for a step** when that run
  left files uncommitted, and names `rite run <cycle> --stop --safe`; so does the run's own checkout.
  `/rite:run` names `/rite:stop-run` to stop a run, never `kill`.

## [0.44.0] — 2026-12-20

### Changed

- **A decision a run queued in its own checkout is answered without landing first**: from the board or
  `/rite:decide` (`rite decision list/answer/check` now see the run's checkout). The answer is recorded
  there, on the run's branch, or, while a step runs there, kept in a queue that the run applies when the
  step ends. The board no longer refuses with "land it first", and shows a queued answer until it is
  applied.

## [0.43.0] — 2026-12-20

### Added

- **The board's run panel collapses**: a click on its header hides the bars, steps and earlier runs,
  keeping the run's state, spend and running step in one line, so the Tasks and Fixes tabs come up; the
  browser remembers the choice.

## [0.42.0] — 2026-12-19

### Added

- **`rite retitle <ID> --title "…" [--reason "…"]`**: a task or fix gets a new title in its state, its
  `# <ID> — <title>` heading and the views, recorded in its Execution Log. A decision that moves part
  of a task's scope no longer leaves the old title promising it; the file keeps its name (#41).

### Changed

- **The board's filters list every value**: Type (the project's `[vocab].task_types`, in order),
  Status and Review of the tasks, Severity and Status of the fixes show every value they can take,
  not only those some item of the cycle has; a value no item has shows 0, dimmed. Task and fix
  statuses are told apart: the task filter no longer offers `stale` or `deferred`.

### Fixed

- **`finish` no longer claims another item's commits as its earlier commits**: an item that finished
  while another item on the same files was still in progress listed that item's WIP commits as its own.
  A `Refs:` trailer now decides when a commit has one; with none (a repository outside the root gets
  none), a commit made while another item declaring a file it touches was in progress goes on its own
  line, **Commit on the same files while … was in progress**, and into `shared_commits`.
  `rite rebind <ID> --sha <done_commit> --relog` rewrites those lines of an item already finished (#40).

## [0.41.0] — 2026-12-10

### Added

- **Decisions are answered on the board**: each open decision shows its options (the recommended
  one first), a field for the user's own words and a note. The answer is recorded and committed as
  `rite decision answer` does, and the item it blocked goes back to pending. Only on a board bound
  to loopback, from its own page (a per-process token; `Host` and `Origin` checked).

## [0.40.2] — 2026-12-10

### Fixed

- **`finish` records the earlier commits of the same work**: a WIP commit left by an interrupted
  step, followed by the commit that completes the work, left the first commit's files out of the
  Execution Log. The commits since the item was started that touch its declared `files` are now
  listed too, each with its files, and returned in `earlier_commits` (#39).
- **A Verification that checks an absence with a bare `grep -c` is no longer red again**: `grep -c`
  prints 0 and exits 1 when nothing matches, so `verify` judged a correct fix red and `rite run`
  reopened it. Such a block is now `undecided`, `check` warns on it, and the fix template shows the
  `test "$(… | grep -c …)" -eq 0` form (#38).

## [0.40.1] — 2026-12-09

### Fixed

- **A work commit `finish` finds in Rite's own repository is quoted where it is**: the Execution
  Log listed its files with `git -C <the item's old repository>`, where the commit does not exist;
  it is now `git show` (#37).

## [0.40.0] — 2026-12-09

### Added

- **`rite rebind --repo` moves an item's work commit to another repository**: `done_commit` recorded
  in the wrong repository of a split layout could not be corrected. `--repo` names where the commit is
  (`.` Rite's own); without it, a SHA the item's repository lacks is looked up in Rite's, as `finish`
  does, and the item's `repo` follows. A commit that touches none of the item's `files` is warned
  about (#36).

### Fixed

- **`rite finish` without `--sha` no longer records a commit older than the work**: it took HEAD of
  the item's repository unchecked, an unrelated product commit for a fix made in Rite's documents. A
  HEAD older than the item's `active_since` is now refused, asking for the work commit (#36).

## [0.39.1] — 2026-12-07

### Fixed

- **A Verification or Evidence block that runs `rite verify` no longer runs itself without end**: a
  block running `rite verify`, `reproduce`, `gates` or `control` is not run (`undecided`,
  `cannot_decide`), those subcommands refuse to start from inside a block, and `rite check` warns
  about such a block. One such Verification, closed in a run, grew to thousands of processes (#35).
- **`rite run` stopped by a signal leaves nothing running**: on SIGTERM or SIGHUP it kills the step
  and the block under way and writes `stop interrupted`; a command killed by a signal no longer
  outlives the check that started it (#35).
- **Temp folders of blocks killed before their cleanup are removed after a day** (#35).

## [0.39.0] — 2026-12-07

### Added

- **A step of `rite run` may run without a time limit**: `[run].step_timeout_s = 0` (or `-1`) never
  kills a step for time, as `0` means no limit for the budgets; for steps that legitimately run for
  hours. The board then shows only how long the step has run (#33).

### Changed

- **`rite retro-suggest` tells a proof from a shared path**: a `promote` entry lists the fixes its
  pitfall names (`proven_by`) apart from the fixes that only touch its paths (`path_matches`), and is
  `confirmed` only when the named ones span two cycles; `/rite:retro` promotes an unconfirmed entry
  only once those fixes share its root cause (#32).

### Fixed

- **The board shows what a run's step started before it commits**: a task or fix started in the
  run's own checkout kept its old state on the board while the run's branch was not ahead; the board
  now reads that checkout whenever the cycle's files there are uncommitted, and says that `--land`
  does not bring them yet (#34).
- **`rite retro-suggest` finds a pitfall's paths in every repository**: in a split layout, an entry
  whose paths exist only in a `[repos]` repository was proposed for pruning (#32).
- **`rite check` says where a fix's commands run**: an Evidence or `unblocked_by` path that exists in
  Rite's repository but not in the fix's is named as such, since the commands run from the fix's
  repository (#32).
- **`step_timeout_s = 0` no longer kills a step the moment it starts**: it passed validation and
  waited zero seconds; it now means no limit, and negative values other than `-1` are refused (#33).

## [0.38.0] — 2026-12-06

### Added

- **`rite run` asks once whether steps may run every Bash command, and guards them when they may**:
  `[run].bash` is `sandbox` (recommended: a checkout of its own, Claude Code's OS sandbox with writes
  confined to the run's checkouts, no network, credential folders unreadable, `failIfUnavailable`),
  `open` (the same without the sandbox) or `off` (the generated rules only). `/rite:run`, `/rite:init`
  and `rite run` in a terminal ask when it is empty; `--bash` answers, `--remember` writes the answer
  to `rite.toml`. With every Bash command, a step is denied `git push`, `git reset --hard`, `sudo`,
  `rm -rf ~` and the like (`[run].denied_tools` adds), loses SSH agent and askpass variables, has git
  without network, and each step leaves `refs/rite/before/<run>/<n>` to go back to. A machine where
  the sandbox cannot run stops the run before its first step (`sandbox`), naming what is missing.
- **Protected paths**: `~/.config/rite/guards.toml` (`protected = [...]`, every project) and
  `[guards].protected` name folders no edit and no Bash command may delete, move or overwrite; a new
  Bash hook refuses such commands in every session, and inside a run also destructive commands
  outside the run's checkouts and `kill` of processes the step did not start.
- **The board places a run in its phase and follows it into its own checkout**: a rail (execute →
  review → fix → phase review) marks where the run is; the steps left are priced by the repository's
  own history; a stopped run names the step a new start would run. A run with `--worktree` is shown
  from its checkout until it lands — this checkout's items do not move before `--land`, and the page
  showed nothing happening. The tab's title carries the run's state and `notify me` asks the browser
  to say when the run stops or queues a decision.
- **The board shows what a running step is doing**: `rite run` starts each session with
  `--output-format stream-json` and reads it as it prints (`[run].live`, on by default). A cycle's
  page shows the step's last actions (the command, the file, which subagent), the subagents at work,
  turns and tokens, the commits made so far, and warns after five minutes without output; only the
  run is fetched as it moves (`/api/run`, its own event). Each step's raw stream is kept beside the
  journal for the last five runs. A board bound to another address serves the counters only, unless
  started with `rite serve --show-activity`.
- **A step past `step_timeout_s` is killed with everything it started**, not only abandoned.
- **The board shows a run while it runs**: the journal of `rite run` gets a `step-start` before each
  session and its `start` carries the limits in force, so a cycle's page shows the step under way and
  for how long, spending against the budget, steps against `max_steps` and the step's time against
  its timeout — where it showed `0 step(s)` for the hour a first step can take. Each finished step
  opens to the items it closed, the fixes it opened, turns, tokens, denials, audit findings and what
  the driver did after it; a stopped run says what lets it go on (`next:`, also in the terminal),
  lists the tasks worth a look and the findings dropped, and earlier runs are kept below. The list of
  cycles marks the ones being driven and the ones with decisions waiting. Design in
  [docs/BOARD_RUN.md](docs/BOARD_RUN.md).
- **`rite status --json` says its suggestion without prose**: besides `command` and `reason`, the
  `suggestion` carries `id` (the item the command acts on, or null), `phase` (that item's; a fix's
  is its root task's) and `args` (what the `/rite:` command takes: the cycle, or the blocked task to
  re-check). A program driving a cycle no longer reads the blocked task out of the reason's text.
- **`rite status --json` counts the repairs a task keeps needing**: `fix_load` gives, per task with
  fixes still open, how many fixes go back to it (`total`), how many are `open`, and the `depth` of
  fixes opened on fixes. A repair that keeps needing repair shows as a number.
- **Decision queue**: a question only the user answers no longer has to stop a run that has nobody to
  ask. `rite decision new` queues it in the cycle's `decisions.json` with its options and the
  recommended one, and with `--block` marks the item it is about `blocked` until the answer; `rite
  decision answer` records the answer, puts the item back to `pending` and commits; `rite decision
  list` and `check` read the queue. `rite status` lists `open_decisions` and suggests the new
  `/rite:decide`, which asks the whole queue together, once nothing else can be picked. `rite context`
  carries the decisions about an item, `rite check` validates the file, the guard refuses hand edits
  of it, and a cycle does not close over an open decision.

- **A closed fix is verified, and one repair may not undo another**: `rite verify` runs the
  Verification of fixes closed as `done` and says which are `red`. `rite run` does it after every step
  that closes fixes, for all closed fixes of the same task (`[run].verify`): a red one gets a fix of its
  own, with the output as Evidence and the repair that broke it as origin; the second time the same
  fix turns red the new fix waits on the user's decision.
  A Verification written as a fence with no `$ ` prompt is read as its commands.
- **`rite run` ends rounds of fixes that cannot help**: a `medium` or `low` repair of a repair is the
  user's to decide (`[run].max_minor_rounds`); two rounds that leave a task with as many open fixes stop
  the retries (`stalled`); a new fix whose Evidence gives different exit codes over
  `[run].stability_runs` runs waits on the user (`unstable`). `rite context` gives a repair of a repair
  the chain of earlier ones; `[run].model_escalate` names its model.
- **`rite run` says and bounds what it costs**: `--dry-run` prices the steps ahead from the
  repository's own history; `[run].phase_budget_usd`; a step several times dearer than its kind stops
  the run (`anomaly`, `[run].anomaly_factor`); `[run].notify` runs a command when the run stops.
- **A step's environment**: variables that look like secrets are not passed to a step
  (`[run].env_strip`, `env_keep`); `[run].sandbox` starts it with Claude Code's Bash sandbox.
- **`rite run --worktree` with `[repos]`**: each named repository gets its own checkout on the run's
  branch; `RITE_REPOS` (JSON, name to folder) overrides `[repos]` paths for the run; `--land` moves
  every repository or none.
- **The board shows the run and the queue**: a cycle's page carries its last `rite run` (running or
  why it stopped, each step with its time and cost) and the decisions that wait, updated as a step ends.
- **`rite risk [cycle]`**: the done tasks ordered by what makes a review miss — lines changed, files
  outside the declared list, repairs on repairs, fixes found after the review, criteria green before
  the work. `rite run` lists the ones scoring 3 or more as worth a look when it stops, with the findings
  its steps dropped (`rite run --note … --kind dropped`), and with `[run].second_review` gives each one
  more review before the phase is reviewed.
- **`rite stats` counts escapes and what runs cost**: `escapes` — fixes opened on a task after its
  review, over the reviews measured (new fixes record `opened_at`, reviews `reviewed_at`); `runs` —
  steps, cost, cost per closed item, and what bought nothing (unchanged steps, failed steps, rounds of
  fixes past a phase's first).
- **`rite control <task>`**: runs a done task's criteria at the commit before its work and at the
  work commit, each in an exported copy. A criterion green before the work with the same output is
  `weak`: it would have passed with nothing done. `rite run` does it for every task a step closes
  (`[run].control`) and lists those tasks as worth a look when it stops. `rite check` warns of a done
  criterion, on a task not yet done, that names no command or file. `[sections].done_criteria` names
  the section.
- **`rite run --worktree`** (`[run].worktree`): the run works in a git worktree on the branch
  `rite/run-<cycle>`, where a step may run any Bash command (`[run].worktree_bash`); the user's tree and
  branch do not move until `rite run --land` fast-forwards them. The journal and the lock are shared.
- **`rite permissions`**: the Bash rules a step of `rite run` is given, generated from the repository —
  Rite's CLI, non-destructive git, the gates, the commands the open items name. `rite run` passes them
  by default (`[run].auto_allow`); a step denied a call that changed nothing stops the run as
  `permission`, naming the call. `[run].claude_args` defaults to `--strict-mcp-config`: a step without
  the user's MCP servers was measured at well under half the cost.
- **`/rite:run`**: starts `rite run` in the background from a session, asks the queued decisions when
  the run stops on them and starts it again; a finished phase, a finished cycle and a failed step are
  reported, never acted on. `rite run --dry-run --json` gives the `limits` in force.
- **`rite run <cycle>` drives a cycle**: per phase, `execute-phase`, `review-all`, `fix-all` while
  fixes remain, then `review-phase` — each in a headless session of its own, the state read again
  between steps ([docs/RUN.md](docs/RUN.md)). It stops when a phase is finished and reviewed
  (`[run].phase_gate`), when only queued decisions are left, or when a step leaves something wrong:
  inconsistent bookkeeping, uncommitted files, a guarded path committed, nothing changed, a limit of
  steps or cost. A step is told to queue what is the user's to decide instead of asking; a fix more
  than `[run].max_fix_rounds` deep in fixes on fixes is queued too. A step never pushes. One driver
  per cycle; `rite run <cycle> --log` reads its journal. New `[run]` section in `rite.toml`.

### Fixed

- **`rite permissions` no longer makes rules of spans that are not commands**: a bullet's first code
  span was taken as its command whenever it had a space, so `[Graphics] RacingLine=off` and `require
  … >0` became `Bash(…)` rules. It is one only when it starts with a program name and carries no
  placeholder.
- **`rite serve --restart` no longer stops the shell that started it**: a board started before boards
  announced themselves is found by its process, and any command line containing `bin/rite.py serve`
  counted — the shell running `nohup … rite.py serve --restart &` included. Only a process whose
  program is the launcher, or the interpreter running it, is a board.
- **A step may run the generators the repository declares**: with the default permissions (no
  `Bash` in `[run].allowed_tools`) the first step of `examples/node-minimal` was denied
  `node tools/gen-exports.mjs` and blocked its first task. The rules generated for a step now carry
  each `[[guards.generated]]` `check` and, when it ends in `--check` or `--verify`, the generator's
  own command line. The step's rules also say how commands are matched: one per call, Rite's CLI by
  its path, no shell variables.
- **`rite run` says which Claude Code runs its steps**: `claude --version` goes into the journal's
  `start`, and a version other than the one the driver was proven with (2.1.336) is said when the
  run starts — a step depends on its `stream-json` output and on `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`.
  `docs/RUN.md` marks the run experimental, with measured costs and the platforms it ran on.
- **An answered decision is carried out as answered**: a fix blocked on a decision asked about no
  item did not see the answer in `rite context`, and a step did the work its own way where the user
  had chosen a new task. `context` now lists every decision the item's document names, and the
  commands say an answer is followed as written, or asked again — never replaced.
- **A fix repaired in Rite's own documents closes on their commit**: in a split layout a fix inherits
  its task's repository, and one that only corrects the plan or a script of the cycle was refused at
  `finish --sha` ("not a commit in gt3") and had to close with `--no-repo`. A commit found in the
  documents' repository instead is accepted and the fix's `repo` becomes `.`, said in its log.
- **`rite reproduce` runs a wait on a decision where `rite.toml` is**: a blocked fix's
  `decision check` ran in the fix's repository, found no `rite.toml` and exited 3 whether or not the
  user had answered.
- **`rite run` stops at a decision a blocked fix waits on**: a fix a step blocked with
  `rite decision check DEC-…` as its exit test, on a decision asked without `--item`, was taken for
  a fix waiting on the environment, and a session was started to re-run a test that fails until the
  user answers. The run now stops with `decisions`.
- **A step of `rite run` no longer loses its subagents**: a headless session started its reviewers
  in the background, ended its turn, and Claude Code stopped them after ten minutes — a review wave
  that builds and tests was paid for and recorded nothing. Steps now run with
  `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`, so a subagent is awaited like any tool call, and a
  session that still ends over its subagents stops the run (`step-failed`) naming them. Found by the
  first real review wave on a product.
- **`rite run` no longer stops because a build regenerated a file**: a `[[guards.generated]]` path
  changed by a step's commit was reported as a guarded path, also when the generator itself wrote it
  (a build that runs it on every configure). The entry's `check` now decides — the run stops only
  when it fails — and an entry without one is noted in the step's record (`generated`) and on the
  board. Read-only paths stop the run as before. Found by the first real run on a product.
- **A result noted after a Verification command is not run as part of it**: `$ make check   ->  5
  passed` used to reach the shell with its `->`, which redirected the output into a file named after
  the note and gave a red verdict to a repair that worked. What follows two spaces and an arrow (`->`,
  `=>`, `→`, `⇒`) on a command line is now a note. Found by the new `tests/e2e/run_driver.py`, which
  drives `rite run` with a real headless session through a planted defect.
- **Files left by the commands `rite run` itself runs no longer stop the run**: what a Verification
  or an Evidence writes into a clean tree is stashed (`rite run: left by …`), never deleted, and the
  step's record lists the repositories under `stashed`.
- **A lock left by a crashed `rite` no longer stops every later command**: the lock on a state file
  records the PID that holds it, and one whose process is gone is cleared instead of timing out with
  "delete it" (Linux and macOS; elsewhere the message stands).
- **`rite close` / `finish` can be run again after its bookkeeping commit failed**: the state was
  written before the commit, so a held index lock or a refusing hook left the item `done` with
  uncommitted files, and closing again was refused. The same close — same work commit — now commits
  what was left (`resumed: true`).

## [0.37.2] — 2026-12-02

### Fixed

- **Execution order respects `depends_on`**: a task added late that others depend on ran, in every
  list, after them — the order was the cycle's `order`, then the number, and dependencies played no
  part. Tasks are now in a stable topological order: `order`, then the number, but never before a
  task they depend on. Selection, the progress view, `phase` and the board follow it, and `check`
  warns when `order` asks the opposite. A cycle whose tasks move reads "out of sync" in `check` once:
  `rite sync` puts its `progress.json` in the new order.

## [0.37.1] — 2026-12-02

### Changed

- **The board's Tasks tab orders a phase as it runs**: sorted by phase, tasks follow the execution
  order — the cycle's `order`, then the number — instead of their ID, so a task split late shows
  where it runs; phases follow the order rite runs them in, text phases included. The arrow flips
  the phases only.

## [0.37.0] — 2026-12-01

### Changed

- **The board sorts its tables**: tasks by phase, then ID; fixes by origin, then ID, ascending, with
  numbers compared as numbers (`TASK-2` before `TASK-10`). A click on the Phase / ID or Origin / ID
  header sorts by that column, and a second click flips its direction.

## [0.36.0] — 2026-11-30

### Added

- **`rite defer`** closes a fix as `deferred`: a real problem, still there, left out of the cycle by
  the user's decision, with its reason and where it is tracked (`--tracked-in`), and no commit
  borrowed. `close-cycle` no longer waits on it; `status`, `stats` and the retro show it apart, and
  `/rite:fix` and `/rite:fix-all` ask before deferring a fix out of scope (#31).

## [0.35.0] — 2026-11-24

### Added

- **`/rite:board --restart`** stops the board serving the repository and starts it again, on the
  same port, so open pages reconnect. `rite serve` takes `--restart` and `--if-stale`.
- **`rite board-status`** lists the boards serving a repository — pid, URL, rite version and
  install, current or stale — from a registry each board now writes and its `GET /api/info`, and on
  Linux/macOS from the running processes, which finds boards started by an older rite too.

### Changed

- **`/rite:board` keeps one board per repository**: a board this rite already serves is reused
  instead of a second one on the next port, and a board an older install started — still serving
  the old code after an update — is replaced by one of the current version.

## [0.34.1] — 2026-11-23

### Changed

- **`[decisions] recommend = true` asks only the decisions a run leaves to the user**: the next
  `/rite:` command is no longer a question (it stays the report's `next:` line), and the `options`
  field of `rite status`, `next`, `finish` and `phase` is gone.

## [0.34.0] — 2026-11-23

### Added

- **`/rite:update-plugin`** updates the installed plugin to its latest version — the marketplace
  refresh and the update that `rite plugin-info` names — and ends telling the user to run
  `/reload-plugins`, a built-in command no plugin can run. It deletes nothing.
- **`/rite:clear-cache`** deletes, after a confirmation, the cached plugin versions that are neither
  the one this session runs nor the one installed; `--yes` deletes nothing.
- **`rite plugin-info`** and **`rite clear-cache [--dry-run]`**, which need no `rite.toml`: the rite
  running, installed and latest, the update state, every cached version and what may go.

## [0.33.0] — 2026-11-23

### Added

- **`rite check` warns about a generated artifact `rite.toml` does not guard**: a line of the
  profile's Generated artifacts section (`output -> generator -> check`) that no
  `[[guards.generated]]` entry covers, since the profile is prose and only `rite.toml` blocks the
  edit. The profile template says so. (#29)

### Fixed

- **`rite reproduce` runs the commands of one Evidence block in one shell**, under `set -u`. Each
  line ran in a shell of its own, so `S=$(mktemp -d)` then `cd "$S"` ran `cd ""` and wrote into the
  real tree. Now a line sees what the lines before it set; an unset variable is a `shell_error`; a
  command after one that ended the block is `not_run` and the fix `cannot_decide`, never stale.
  Each command keeps its own output and exit code. `--scratch` stays opt-in. (#28)
- **An installed version's CLI path no longer reaches a fix file**: Claude Code expands
  `${CLAUDE_PLUGIN_ROOT}` when a command loads, so Evidence copied `…/plugins/cache/…/rite/<version>/bin/rite`,
  which the next update removes. Every bookkeeping commit now rewrites it in the item files it carries
  to `sh "$RITE_HOME/bin/rite"` (`unpinned` in the JSON), and the rule is in every command that
  writes Evidence, `fix` and `fix-all` included. (#30)

## [0.32.0] — 2026-11-23

### Added

- **`[decisions] recommend = true`** makes `execute`, `execute-batch`, `execute-phase`, `review`,
  `review-all`, `review-phase`, `fix` and `fix-all` end by asking each decision they leave open that
  has two or more viable paths: one final question, the recommended option first with its measured
  reason, two marked when the evidence supports both, and Other for the user's own instruction.
  Local decisions (blocked, red gate, files outside the scope, a dropped finding…) are applied; the
  next command is reported, not run. The rules are in `docs/DECISIONS.md`, read only with the flag
  on. Absent or `false` — the default — nothing changes.
- **`options`** in `rite status`, `next`, `finish` and `phase`, only with that flag: every next step
  that applies with its reason, the suggestion first; urgent fixes and a long or aged review queue
  are recommended too. `begin` and `resolve-cycle` report `decisions.recommend`.

## [0.31.0] — 2026-11-23

### Added

- **`/rite:retro <cycle> --phase P …` or `--since-last`** is a partial retro of an open cycle: what
  its finished phases taught reaches the pitfalls file now, and `rite context` hands it to the tasks
  still to run. Every phase must be `reviewable`, as for a phase review; one without a phase review
  is only a warning. It writes `retro-phase-<p>.md` (`retro-phases-<p>-<q>.md`) with a `Phases:`
  line. The whole-cycle retro reads the partial ones and does not propose again what they decided.
- **`rite retro-scope NAME --phase P … | --since-last`** resolves that scope: the phases (named,
  repeated or comma-separated, or every reviewable phase no partial retro covered yet), whether each
  is ready and what is left in it, the file to write and the partial retros already written. Exit 1
  when a phase is not ready.
- **`rite stats` and `rite retro-suggest` take `--phase`**: only the tasks of those phases and the
  fixes whose root task is one of them; `scope` in the JSON. `retro-suggest` also lists `partials`.

### Fixed

- **`rite archive`** rewrites the old folder in partial retros (`retro-phase*.md`) and phase reviews
  (`phase-*-review.md`) too; only `retro.md` was rewritten.

## [0.30.0] — 2026-11-17

### Added

- **`rite phase` says whether the phase can be reviewed as a whole**: `unreviewed` (done tasks
  awaiting review), `open_fixes` and `reviewable` — every task done or skipped and reviewed, no fix
  going back to them open.
- **`/rite:review-phase <cycle> <phase>`** reviews a finished phase as a whole. A fresh
  `rite-phase-reviewer` agent reruns every task's done criteria, the phase checks and the closed
  fixes' verification at HEAD, and looks for contradictions between tasks and for parts of the plan
  no task delivered. Each finding becomes a fix; each gap becomes a task of the same phase only when
  the user chooses it. The run leaves `phase-<phase>-review.md` in the cycle folder, also when
  nothing was found; a phase that is not `reviewable` is refused with what is left.

## [0.29.0] — 2026-11-11

### Added

- **`rite batch-plan --phase P`** plans every remaining task of a phase: pending or in-progress, each
  of whose `depends_on` is met or in the plan, so a task waiting on a blocked one drops out with it.
  An unknown phase is refused with the cycle's phases.
- **`/rite:execute-phase <cycle> <phase>`** runs every remaining task of a phase in conflict-free
  waves, planning again after each so a task gone blocked or stale drops out with its dependents; the
  closing task runs last, alone. Same workers, gates and two commits per item as
  `/rite:execute-batch`, without its count: the phase is where review catches up.

## [0.28.0] — 2026-11-10

### Changed

- **`/rite:retro` recommends**: each proposal gets an ID (`K1`, `P1`, `R1`, `X1`) and a verdict,
  recommended or optional, with its reason, written in `retro.md`; the closing question offers the
  recommended ones first, marked `(Recommended)`, so accepting them is one choice. `## Applied`
  lists every ID as applied or declined.

## [0.27.1] — 2026-10-30

### Fixed

- **`push = "after-each-item"` skips a repository with no remote**: a deliberately local documents
  repository no longer fails its push on every item; it is reported as `skipped: "no remote"`, and
  only a repository that has a remote can fail (#27).

## [0.27.0] — 2026-10-29

### Added

- **`rite archive --rewrite-bare`**: rewrites the bare paths, comments and code lines outside the
  archived folder that `unrewritten` lists; `--dry-run` now previews them, and `/rite:close-cycle`
  asks once whether to rewrite them (#26).
- **Cycles keep their order in `seq`**: a positive integer in each cycle's `progress.json`, set by
  `rite new-cycle` to one more than every cycle's, live or archived, and moved with the cycle when it
  is archived. `status`, `check`, the board (which shows it as `#N`) and `retro-suggest` (the previous
  cycle) follow it instead of folder names; `rite set-cycle --seq N` moves a cycle. A cycle without
  one sorts last, by name, and `rite check` warns about it and about two cycles sharing a `seq`.
- **`rite migrate --from cycle-order`** numbers the cycles of a project started before `seq`: by the
  first commit of each progress file (archived ones followed through their move), else the first
  `done_on`, else the name; `--order a,b,c` takes the order the plan states. Dry run by default,
  `--write --commit` for one commit (see `docs/MIGRATING.md`).

### Changed

- **`rite archive` rewrites the old folder in the cycle's own files**: its profile, its pitfalls file
  and `retro.md`, which Rite wrote, now point at the archived folder, comments and code blocks
  included, and are listed in `bare_rewritten` (#26).

## [0.26.1] — 2026-10-29

### Changed

- **A phase check waiting on a task still pending in its phase is reported, not filed**: the reviewer
  marks it `PENDING <TASK-ID>` when the failure is something that task is to deliver; the review of
  the phase's closing task, which depends on the whole phase, turns any check still red into a fix
  (#25).

## [0.26.0] — 2026-10-27

### Added

- **`rite retro-suggest <cycle>`**: deterministic Keep / Promote / Prune candidates and carry-over
  warnings for a retro, each with its evidence — a fix's paths and the pitfalls they match, entries
  proven in two or more cycles, entries whose paths are gone, a profile over `[profile].max_kb`,
  profile sections the previous cycle filled and this one left empty. `/rite:retro` starts from it
  and marks each proposal `(retro-suggest)` or `(added)` (#24).

## [0.25.2] — 2026-10-26

### Added

- **`rite finish` and `rite close` take `--amend-files`**: paths of the work commit outside the
  declared `files` are added to them in the same bookkeeping commit, logged as **Files amended** and
  returned in `amended_files`, so a divergence the item's Notes justify no longer costs a
  bookkeeping-only fix. `/rite:execute` and `/rite:fix` use it; the reviewer judges amended paths
  against the Scope only (#23).

## [0.25.1] — 2026-10-23

### Changed

- **The board shows Review before Reviewed on**: the status first, the date after; the filter bar
  follows the same order. The progress view keeps its columns.

## [0.25.0] — 2026-10-23

### Added

- **A Review column for tasks, in the progress view and the board**: where each task stands in review,
  derived from `reviewed_on`, `review_started_at` and the fixes that go back to it — `awaiting` once
  `close` puts it in the queue, `in review` after `rite begin review`, `changes` while a fix it got (or
  a fix of that fix) is open, `approved` when none is, `—` before the task is done. Nothing new is
  stored. The board shows it as a badge and filters by it (`review=` in the URL).

### Changed

- **Progress views gain a column**: existing `progress.md` tables are out of sync until the next state
  change in their cycle rewrites them, and `rite check` says so; `rite sync --all` (with
  `--include-archived` for closed cycles) refreshes them at once. Closing a fix now also rewrites the
  progress view, since its task's Review changes.

## [0.24.1] — 2026-10-20

### Changed

- **`rite close` warns about a task that declares no `files`**: with no scope declared, every path of
  its work commit (but its own document and the cycle's files) is listed under "No files declared" and
  returned in `outside_files`. A fix without `files` still gets no warning: fixes rarely declare any
  (#20).

### Fixed

- **The board (`rite serve`) opens on the list of cycles again**: 0.24.0 left the root URL and an
  item's page blank — the filters read the active tab, which only the cycle view had (#22).
- **`rite close` no longer lists the cycle's own files as outside the declared ones**: the progress
  and fixes state and their views, which `rite set` and the other subcommands write during the work,
  are exempt like the item's own document (#21).

## [0.24.0] — 2026-10-20

### Added

- **Filters in the board (`/rite:board`)**: the Tasks tab filters by phase, type, status, done on and
  reviewed on, the Fixes tab by severity, status and done on. Values are chips with their counts
  (several per field: any of them; across fields: all), dates take a from–to range and *has a date* /
  *empty* — reviewed on also *pending review*, the review queue. The filters live in the URL, so a
  link or a reload keeps them, and they stay applied while the page updates itself.

## [0.23.0] — 2026-10-20

### Added

- **`rite serve` and `/rite:board`, a live read-only board of the cycles in the browser**: a local
  HTTP server on the first free port from 3000 (3001, 3002… when taken) that opens the system's
  browser once it listens. Open and closed cycles; per cycle a Tasks and a Fixes tab with the columns
  of the markdown views; an item opens its markdown, rendered, in a new tab. A watcher polls the state
  and item files and pushes Server-Sent Events, so open pages follow `finish`, `mark`, `archive` or
  `new-cycle` run elsewhere without a reload. Nothing is written; the page loads Vue, Bootstrap,
  marked and DOMPurify from cdn.jsdelivr.net. `/rite:board` starts the server in the background and
  reports its URL.

## [0.22.0] — 2026-10-19

### Added

- **`rite delete` and `/rite:delete` remove items created by mistake**: a task or fix never worked on
  (`pending`, `blocked` or `skipped`, no work commit) goes with its file, its JSON entry and its place
  in `order`, in one commit `chore(rite): delete <ID> (<reason>)`. `--detach` drops it from other
  items' `depends_on`; a fix with it as `origin` or a document linking to its file blocks the
  deletion, listed by `--dry-run`. The ID is kept under `deleted` in the state file and never handed
  out again; `rite check` flags a deleted ID that is an item again. The command confirms every
  deletion with the user. Started or finished work is still given up with `skipped` / `stale`.

## [0.21.0] — 2026-10-18

### Added

- **Time spent on each item, in the cycle's JSON**: tasks and fixes record `started_at`,
  `active_s` and `finished_at` — active time, the periods spent `in-progress`, so a pause while
  blocked does not count; `close` ends it at the work commit's time. Tasks also record
  `review_started_at` (set by `rite begin review`, which `/rite:review-all` now calls per task) and
  `review_s` (written by `mark-reviewed`). `rite stats` adds `durations` (median, max, total) for
  task and fix execution and task review; `rite check` flags malformed time fields and a period left
  open on an item no longer in progress. Items older than these fields are not estimated.

## [0.20.1] — 2026-10-18

### Fixed

- **`new-cycle --pitfalls-from` titles the copy with the new cycle** (#19): the copy kept the source
  cycle's `# …` heading, so the new pitfalls file named the old cycle. The template's heading now
  replaces it, and the entries are copied as before.

## [0.20.0] — 2026-10-15

### Added

- **`/rite:review-all` reviews the whole queue of a cycle**: every task awaiting review when it is
  called gets its own fresh `rite-reviewer`, in parallel waves; findings are screened as in
  `/rite:review`, one fix is opened per root cause across reviews, and each task gets its own review
  commit. Reviewers edit nothing, so only a shared serialized resource sends two of them to different
  waves; `[limits].review_parallel` (default `4`, `1` = one at a time) caps a wave.
  `rite batch-plan --kind review` builds those waves, and `all` now applies to reviews too.

## [0.19.0] — 2026-10-14

### Added

- **`rite archive` reports the references it left to the old folder** (#18): it rewrites markdown links
  only, so bare paths, HTML comments and code that named the old cycle folder kept pointing at it,
  unreported. `archive` now lists every tracked line that still names that folder as
  `unrewritten: [{path, line, text}]` (`--json`) and in its text output; `/rite:close-cycle` reports
  them. Nothing outside links is rewritten.

### Fixed

- **Criterion counts recorded in a batch reproduce at the item's commit** (#17): the #12 fix remeasured
  gates only, so a worker still wrote a done-criterion count measured while other workers edited the
  tree (`333 of 333` recorded, `330` at the commit). The main thread now reruns each item's criterion
  (or Verification) commands on the item's own tree, right before its commit, and records that output;
  workers write no command output into the item.

- **Heading slugs keep code-span text; `check` resolves the plan's links** (#16): `rite anchors` and
  `check` dropped inline code from headings (`i-escritas-em` where GitHub gives `i-escritas-em-2007`),
  while `rite context` kept it, so `check` rejected a correct anchor that `context` resolved. Slugs now
  also keep underscores inside words (`rite_lib`), as GitHub does. `check` now validates a live cycle's
  `plan` link and every link and anchor inside the plan; a plan with a stale link fails `check` until
  it is fixed.

## [0.18.0] — 2026-10-13

### Added

- **`[project].session_language`: the language commands reply in** (#14) — reports, questions and
  summaries. Unset (the default) keeps the language the session already uses; item files, commits and
  identifiers keep following `docs_language`, `commit_language` and `code_language`. `rite begin`
  (`config.languages`), `rite resolve-cycle` and `rite status --json` carry it, so every command reads
  it from the call it already makes. `/rite:init` writes it commented out.
- **`/rite:phase [cycle] [phase]`: an account of one phase** (#15) — read-only, at most 15 lines:
  what each task delivered, taken from its Execution Log rather than re-told from the plan, the fixes
  opened against the phase, the last gate result the logs record (`no gate recorded` otherwise), and,
  in progress, what is pending or blocked with the next command. Built on `rite phase`.
- **`rite phase`: what one phase of a cycle delivered** (#15) — finished or in progress (default: the
  last phase with a task done). Its tasks with status, work commit and the tail of their Execution Log,
  the fixes that go back to them (fixes of fixes counted against the root task, as `rite stats` does),
  what is pending or blocked and on what, and the suggested next command. Gate results are not stored
  as data, so they are read from the logs, never invented.
- **Release workflow** — the Actions workflow `Release`, run on `main` with `patch`, `minor`, `major`
  or `X.Y.Z`, runs the tests, bumps the version everywhere it is written, dates the `[Unreleased]`
  section, commits `chore(release): X.Y.Z`, tags it and publishes the GitHub release with that section
  as notes. `tools/release.py` does the bump and extracts the notes; pushing a `vX.Y.Z` tag publishes
  the release of a version already committed.

## [0.17.0] — 2026-10-12

### Added

- **Split layout: Rite's documents in a repository of their own** — for projects whose repository may
  not hold Rite's artifacts. `[repos]` names git repositories anywhere on disk (absolute, `~` or
  relative to `rite.toml`) and `[paths].default_repo` the one an item without `repo:` works in;
  `new-task` and `new-fix` write it into the item. With the root a git repository, cycles stay tracked
  there and every bookkeeping commit lands there, while work commits, `close`, `gates`, `reproduce`,
  `rebind`, reviews and `after-each-item` pushes use the item's repository. `repo: .` is work in the
  root's own repository. Work commits in an external repository carry no `Refs: <ID>` (the cycle's
  ticket stays). `rite begin` and `resolve-cycle` report `repo_dirs`, `split` and the item's
  `repo_dir`, which the commands and agents run their git in. Guards match paths inside `[repos]`
  repositories relative to them, and the hooks fall back to `$CLAUDE_PROJECT_DIR` when the session
  `cd`s out of the documents' folder. `check` reports a missing or non-git `[repos]` path, a
  `default_repo` naming nothing, and the documents' folder sitting inside the product's repository.
  `/rite:init` detects a documents-only repository and asks for the product's path. Single-repository
  and workspace layouts behave as before (pinned by `tests/test_regression_layouts.py`); a workspace
  now also reports `commit.repo_dir`.

## [0.16.3] — 2026-10-11

### Fixed

- **Gate results recorded in a batch reproduce at the item's commit** (#12): workers ran the gates on
  the tree the whole wave shares and wrote the counts into their item, so a task recorded `90 passed`
  where its own commit gives `30`. The main thread now measures each item's gates right before its
  commit, with the later items' files stashed (`git stash push -u -- <files>`), and that is the only
  result the item records; a red item stops the commits. Workers still run the gates, as a check, but
  write no counts. A wave of n items runs its gates n + 1 times.

- **Work that needs a read-only path changed blocks the item until it is** (#13): a fix that needed the
  plan amended (a `[guards].read_only` path only the user may commit) was closed on a note, and nothing
  made sure the plan was amended before the cycle closed. The guards rule now has the item marked
  `blocked`, and a fix gets `--unblocked-by "! git diff --quiet <HEAD now> HEAD -- <path>"`: `rite
  archive` refuses the cycle until a commit changes the path, and `/rite:fix-all` reopens the fix then.
  The reviewer says in a finding when the change belongs to a read-only path.

## [0.16.2] — 2026-10-08

### Fixed

- **`[commit].co_author_footer = false` drops the co-author trailer** (#11): the key was documented
  but read by nothing, so work commits kept the agent's `Co-Authored-By` trailer. `rite begin` and
  `rite commit-refs` now carry it in their `commit` block, and the commands write no such trailer when
  it is `false`; a value other than `true` or `false` is a config error.

## [0.16.1] — 2026-10-07

### Fixed

- **The closing-task warning no longer asks for what `rite set` refuses** (#9): it named a task that
  itself waits on the closing task (added after it, `depends_on` the closing task), so the suggested
  `rite set` would close a loop; and it warned about a closing task already done, whose dependencies
  `rite set` will not change. Neither case is warned about now.
- **A command continued on lines without `$ ` is not run as half a command** (#8): Evidence that
  wrote `$ R=…` and then `comm -13 \` without a prompt ran only the assignment — exit 0, no output,
  `why: ok`, which a triage reads as a symptom gone and a real fix as stale. A line without `$ ` that
  ends in a backslash is now a command, not output: `rite reproduce` reports `why: unprompted` with
  those lines and runs nothing (cannot run, never stale), and `rite check` warns about it.
- **Evidence that pins the plugin's versioned path survives an upgrade** (#10): fixes written by a
  review carried `~/.claude/plugins/cache/rite/rite/0.15.0/bin/rite`, gone after the upgrade to
  0.16.0. `rite reproduce` now swaps an installed version's path that is no longer on disk for the
  running CLI and says so in `rewritten`; it sets `RITE_HOME` for the commands it runs, so Evidence
  can call `sh "$RITE_HOME/bin/rite"`, which the review and the reviewer are told to write; and `rite
  check` warns about a pinned path.

## [0.16.0] — 2026-10-06

### Added

- **`rite set <ID> --depends-on <IDs>`** (#7): `depends_on` is a planning field, like `files`. A
  closing task created up front now takes the tasks a discovery phase adds later. The list is
  replaced, `''` empties it; an ID outside the cycle, the item itself, a loop in the graph and a done
  or stale item are refused. `rite sync` redraws the dependency graph — the option the 0.15.0 entry
  below already named.
- **`rite set-cycle --pitfalls <file>`** (#6) points a cycle at an existing pitfalls file, written as a
  link in `[paths].link_style`; `''` goes back to `[naming].pitfalls_file`. No hand edit of
  `progress.json` for it any more.
- **`rite new-cycle --pitfalls-from <cycle|file>`** (#6) starts the new cycle's pitfalls file as a copy
  of another cycle's (live or archived) or of a file, and reports it in `pitfalls_copied_from`.

### Fixed

- **`rite check` warns when a closing task leaves out a task of its phase** (#7), directly or through
  another task, and prints the `rite set` line that covers it.
- **Kept pitfalls reach the next cycle** (#6): `/rite:retro` wrote **Keep** for a next cycle that did
  not exist yet, and `/rite:new-cycle` always opened an empty pitfalls file, so what a retro kept was
  lost. The retro now writes it to the closing cycle's file, and `/rite:new-cycle` proposes starting
  from a copy of the last cycle's file that has entries. `rite check` warns when a cycle's `pitfalls`
  points at a file that does not exist.

## [0.15.1] — 2026-10-06

### Fixed

- **`rite close` and `rite finish` compare the work commit with the declared `files`** (#4): they
  listed the commit's paths in the Execution Log but never checked them against the item's scope, so
  only the review caught a commit that edited another task's document. Each path no declared entry
  covers (exact, folder or glob; a rename by its new path; the item's own document exempt) is now
  listed under **Outside declared files** in the Execution Log and returned in `outside_files`. A
  warning, not a refusal: the scope was a prediction, and the review judges the departure.
- **`rite stats` reports every status, zero included, and the retro asks only for what it counts**
  (#5): a status no item had was missing, so a retro could not read "stale 0" from it, and
  `templates/retro.md` asked for bookkeeping-only fixes, a count the CLI never had. Tasks and fixes now
  list each status; the template's Numbers come from `rite stats` alone, and the bookkeeping and
  engineering totals are the sums of the root-cause groups.

## [0.15.0] — 2026-10-02

### Changed

- **The dependency graph is generated from `depends_on`**: the progress file's mermaid graph was
  drawn by hand by `/rite:plan-to-tasks`, a second copy of the dependencies that went stale on the
  first `rite set --depends-on`. It is now a view like the tasks table — a `<!-- rite:begin graph
  -->` region, one subgraph per phase, rewritten by `rite sync` and stale under `rite check`. Nothing
  new in the JSON. Rendered only where its marker is; new cycles carry it.

### Added

- **`rite migrate --from graph`** swaps a hand-drawn graph for the generated region, keeps the prose
  around it, and reports each edge the drawing has and `depends_on` lacks instead of adding it.
- **`[sections].dependency_graph`** (default `"Dependency graph"`) names that section.

## [0.14.1] — 2026-10-02

### Fixed

- **`rite commit-new` pushes under `[commit].push = "after-each-item"`** (#3): it opened items with a
  bookkeeping commit and never pushed, leaving a clean tree silently ahead of origin. It now pushes
  the bookkeeping repository like `rite finish` and reports it in `pushed`; a failed push is
  reported, not fatal.
- **Evidence citing a missing path is `cannot_decide`, never a verdict** (#2): a command over a file
  of a reviewer's scratch copy fails the same before and after a repair, and read as `NOT
  REPRODUCED` it got the fix marked stale. `rite reproduce` lists those paths in `missing_path` (per
  command and per fix) and flags the fix `cannot_decide`; `rite check` warns when a reading command
  (`grep`, `cat`, `diff`, `head`, `tail`, `wc`, `cmp`) cites a file the repository does not hold.
- **`rite reproduce` cannot hang silent** (#1): output goes to a file, never a pipe a background
  child can hold open; a command past `[limits].reproduce_timeout_s` (default 300, `--timeout`
  overrides) is killed with its children and reported `timed_out` (`cannot_decide`); every command
  reports its `seconds`, and each fix prints one line to stderr as soon as it is measured — stdout
  unchanged.

## [0.14.0] — 2026-10-01

State lived in every item's frontmatter and in the progress file's: one field to read meant opening
every file of a cycle, a hand edit anywhere could change an item's fate, and nothing guarded it.

### Changed

- **The state moves to JSON**: each cycle holds `progress.json` (its meta and one entry per task) and
  `fixes.json` (one entry per fix). Item files keep their prose and their `id`; the progress and fixes
  files keep their prose and a view rendered from the JSON. Every reader (`next`, `status`, `check`,
  `batch-plan`, `context`, …) reads the JSON; every transition writes it under a lock, atomically.
  New `[naming].progress_state` / `fixes_state` name the files. **Breaking**: a cycle from before
  stops every command until `rite migrate --from frontmatter`.
- `check` reports an item file no entry lists, an entry whose file is gone, a field written back into
  an item's frontmatter, and a JSON array out of execution order.

### Added

- **`rite migrate --from frontmatter [--write] [--commit]`**: moves every cycle (archived and nested
  ones included) to the JSON state, keeping keys of your own (`category`, …) and every body byte for
  byte. Before writing it reads each cycle back from the JSON and compares it, field by field, with
  the cycle read from frontmatter; one difference and nothing is written. `--from we2002` ends there.
- **`rite set <ID> --files … --resources …`** and **`rite set-cycle --order … --ticket … --plan …`**:
  the fields a model or a person still writes, now through the CLI.
- **`rite_lib/render_md.py`** (and `bin/rite-render`): renders the views from the JSON, standalone,
  stdlib only; `--check` reports a stale view. `rite sync` uses it.
- The guard hook refuses an Edit/Write of `progress.json` / `fixes.json`.

### Fixed

- A frontmatter list followed by a comment (`files: []  # …`, as the task template writes it) was read
  as `null`.

## [0.13.0] — 2026-09-30

Every finished item stayed local until someone remembered to push, so a long batch could sit on one
machine for hours.

### Added

- **`[commit].push = "after-each-item"`**: `rite finish` runs a plain `git push` (the branch's
  upstream, never forced) in the work repository and the bookkeeping one after closing a task or a
  fix. `--json` reports `pushed: [{repo, ok, error}]`; a failed push is reported and does not fail
  the command. `rite begin` now lists `push` in its config digest. The default stays `on-request`.

## [0.12.0] — 2026-09-25

Starting a cycle from a plan written elsewhere took a manual step: `mkdir docs/plans` and copy the
plan there before `/rite:new-cycle --plan`. Skipping it failed in confusing ways: an absolute path
surfaced as `rite: '...' is not in the subpath of '...'` (a `ValueError` from the link), and with
`link_style = "relative"` the cycle silently stored a `../../..` link that left the repository.

### Added

- **`rite new-cycle --copy-plan`**: copies the whole plan into `[paths].plans_dir` (created when
  missing) and links the copy; the copy joins the `chore(rite): new cycle` commit. An identical file
  already there is reused; a different one is never overwritten. `--plan` now also takes an absolute
  or `~` path. `--json` reports `plan` and `plan_copied_from`. `/rite:new-cycle` asks whether to copy
  a plan outside `plans_dir` (default yes when it is outside the repository).

### Fixed

- A plan outside the repository is refused with a message naming `--copy-plan`, instead of the
  `ValueError` or an escaping relative link. A plan inside the repository behaves as before.

## [0.11.0] — 2026-09-25

`[limits].inline_triage_max_output_kb = 7` came from a small example. Measured on a real repository,
a reproducer costs twenty times what it costs there, and the break-even is 72 KB, not 7: the limit
is the repository's, not the plugin's. Now the repository measures it.

### Added

- **`rite tokens --suggest-limits`**: from the window's `/rite:fix-all` runs, a reproducer against a
  main-thread turn of the same project, the limit per batch size (N = 1, 2, 4) and the value to put in
  `rite.toml`, with the inputs, how many invocations and agents back them, the formula and the weight.
  Fewer than 3 measured reproducers, or no `/rite:fix-all`, give `insufficient data` naming what is
  missing (exit 2). It states its scope and honours `--project`, `--since`, `--until`, `--latest`;
  `--json` has the raw numbers.

### Changed

- The default stays 7, but `templates/rite.toml`, `docs/CONFIG.md` and the config comment say what it
  is — the break-even of a small example — and point to `--suggest-limits`. Triage itself is unchanged.
- Measurement recorded in `docs/tokens/2026-09-25-inline-triage-limit.md`.

## [0.10.1] — 2026-09-25

A blocked fix is waiting, not gone. The first run with the new state showed the rest of Rite
treating it as out of the backlog: `check` stopped verifying its Evidence — hiding a broken one for
exactly as long as there was time to fix it — and `status` counted three waiting fixes as zero.

### Fixed

- **One definition of an open fix**: `pending`, `in-progress` or `blocked` (`OPEN_FIX_STATUSES`);
  `done` and `stale` are closed. `check` verifies the sections and Evidence of every open fix,
  blocked included, and stays silent on closed ones.
- **`status` counts blocked fixes** in `open_fixes` by severity and apart in `open_fixes_blocked`;
  the text line reads ``blocked: N — <ID> until `<command>` passes, …``. A blocked critical or high
  fix does not suggest `/rite:fix`: there is nothing to pick.
- **Counting is not picking**: `next fix` and `batch-plan` leave blocked fixes out where they pick.
- **`mark-stale` on a blocked fix** says why not: stale needs the symptom measured, so mark it
  pending once `unblocked_by` passes and reproduce. `archive` still refuses a cycle holding one.

## [0.10.0] — 2026-09-25

A fix the environment would not let finish — an emulator, a credential, hardware missing — had no
state: `mark … blocked` was refused for a fix, so it stayed `in-progress` with nobody on it, or went
back to `pending` and the next run tripped on the same block. A blocked fix now names the command
that unblocks it, and Rite runs that command to re-evaluate the block.

### Added

- **`rite mark <FIX> blocked --reason "…" --unblocked-by "<command>"`.** The command goes to the
  fix's `unblocked_by`; without it the mark is refused — a block with no exit test is a lost item.
  Leaving `blocked` clears it.
- **`next fix` skips a blocked fix** and names the command that unblocks it, with a pick or without.
- **`reproduce --all` includes blocked fixes**: their `unblocked_by` runs in place of the evidence,
  reported under `unblock`. `/rite:fix-all` triage marks a fix `pending` when it passes.
- **`check`**: error on a blocked fix without `unblocked_by`; warning when the command runs a script
  that is not in the repository. `status` lists blocked fixes; `archive` refuses a cycle holding one.

### Changed

- **Partial work is blocked, not pending** (`parts/state.md`): commit what is coherent, `mark blocked`
  with the missing part and the partial SHA in the reason. `/rite:fix` and the batch rules pass
  `--unblocked-by`, which they needed and the CLI refused.
- **`migrate`** does not invent a command: a legacy blocked fix becomes `pending`, with a warning.

## [0.9.3] — 2026-09-25

`rite tokens --check` compared a baseline of one measurement against every run a glob matched — 27
e2e runs of many versions, 109 invocations against 18. The gate was red on history, not on a
regression. A measurement now carries its scope, and the check compares it before any number.

### Fixed

- **`--check` compares scope before numbers.** A measurement records in `window` how many sessions
  and project folders it spans. When it spans more than the baseline, the check fails with a scope
  line naming both sides — `SCOPE this measurement spans 109 invocation(s) in 109 session(s) across
  27 project folder(s); the baseline 14 in 14 across 1 — not a regression` — and exits 3, not 1. A
  baseline without scope is named, not trusted blindly.
- **A `--dir` that does not exist** is nothing measured (exit 2), not a traceback.

### Added

- **`rite tokens --latest`** keeps only the project folder written last among those matched: the run
  just made, not the sum of every run. For a baseline, measure one run: `--dir` of its folder, or
  `--latest`.
- **The e2e runs check their own tokens.** `run_loop.py` and `run_lifecycle.py` end with a check of
  that run's transcripts against its baseline. It reports, it does not fail the run: tokens vary
  between runs of the same model, and the run's verdict is behaviour.

### Changed

- **One baseline per e2e script:** `tests/baselines/<example>.loop.json` and
  `<example>.lifecycle.json`, each one run. The old files each summed a loop run and a lifecycle run.
  Re-recorded from the same 0.6.0 transcripts: each pair reproduces the old file number for number,
  so only the scope is new.

## [0.9.2] — 2026-09-25

`rite tokens` saw a command only when it was typed. A command entered through the `Skill` tool — a
pasted instruction, a model-invoked skill — fell into `(no command)`, so a real `/rite:fix-all` run
was missing from the report. Both doors now count, under the same name.

### Fixed

- **`rite tokens` counts commands invoked through the `Skill` tool.** An invocation opened only on
  `<command-name>`, the marker of a typed slash command. A `Skill` call now opens one too, named as
  the typed door (`rite:fix-all` is `/rite:fix-all`); a `Skill` call naming the invocation already
  open continues it, so a typed command is never counted twice. The invocation starts at the turn of
  the call: in a pasted instruction, the turns spent reading it stay in `(no command)`. The baselines
  are unchanged — both e2e transcript sets report the same numbers before and after.

## [0.9.1] — 2026-09-25

What 0.9.0 left behind. `/rite:fix-all --plan` still ran a triage that could close a fix, the
pinned-revision warning flagged `git log <sha>..HEAD`, and the 8 KB command cap had started to decide
the wording of rules. `--plan` now measures and reports without writing item state, an open range is
not a pinned revision, and the cap is 10 KB.

### Changed

- **The command cap is 10 KB.** The 8 KB cap was a guess, not a measure, and it had started to decide
  the wording: `fix-all.md` sat at 8191 bytes and 0.9.0 condensed the `cli`, `commit` and `evidence`
  parts to fit. A command is read whole on every invocation; 10 KB is about 2.8k tokens, 0.6k more.
  Past it, prose moves to a shared part or to `docs/CONCEPTS.md` — the cap does not go up again. The
  condensed lines are restored where they had lost a rule: every state read and change goes through
  the CLI, the trailers exist so `git log --grep` finds an item's commits, and a red gate is reported
  with its output.

### Fixed

- **`--plan` measures and reports, never writes item state.** `/rite:fix-all --plan` ran the whole
  inline triage before it stopped, and the triage runs `rite mark-stale` — it closes a fix and commits
  — and pastes output into the Execution Log: a planning run could take a fix out of the backlog. With
  `--plan` the triage is now dry: each verdict is reported, inline or residue, with no `mark-stale`, no
  Execution Log and no reproducer agent; the plan covers every fix but the `NOT REPRODUCED` ones.
  `/rite:execute-batch --plan` no longer moves a `blocked` task whose cause is gone back to `pending`;
  it reports it. The batch rule says it in one sentence: with `--plan`, only planning fields (`files:`,
  `resources:`) are written; status, dates, SHAs and the Execution Log never are.
- **An open range is not a pinned revision.** The 0.9.0 warning took any hash in a `git log` or
  `git diff` for a fixed revision, so `git log <sha>..HEAD` — legitimate evidence that a change is not
  in yet, and whose output moves with HEAD — was flagged. A range is fixed only between two hashes;
  one with `HEAD`, a branch, a tag or an empty side (`<sha>..HEAD`, `<sha>...main`, `<sha>..`) is not.

## [0.9.0] — 2026-09-25

What the first real `/rite:fix-all --plan` exposed. A planning run marked its first fix `in-progress`
and so chose what the next run resumed; a file cited as `grep -n` prints it (`docs/x.md:512`) slipped
past the conflict matrix, and two fixes editing it shared a wave; and Evidence that reads a pinned git
revision reproduced forever. `--plan` now takes no item, a location suffix is dropped before a path
is compared, and `rite check` warns on a command that can never turn green.

### Fixed

- **`--plan` takes no item.** `/rite:fix-all --plan` and `/rite:execute-batch --plan` called `rite
  begin` before they knew they would only plan, and `begin` marked the first item `in-progress` — a
  read-only run then decided what the next run resumed first (`in-progress fix resumes first`).
  `rite begin --no-claim` resolves cycle, item, paths and config without marking; both bodies pass it
  under `--plan`.
- **A path cited at a line still conflicts.** `batch-plan` inferred `docs/x.md:512` (a code span) as
  that string and dropped a bare `- docs/x.md:512`, so two fixes naming one file, one of them as
  `grep -n` prints it, shared a wave. `paths_in` now drops `:12`, `:12:7`, `#L12` and `#L12-L20` before
  it tests the path, and returns each file once.

### Added

- **`rite check` warns on Evidence that can never turn green.** A command that reads a commit named by
  its hash (`git show <sha>`, `git log <sha>`, `git ls-tree <sha>`, `git diff <sha> <sha>`, a `for rev
  in <sha> …` loop) prints the same before and after the repair, so the triage reads `REPRODUCED`
  forever. The warning names the fix and the command; `git diff <sha>` alone compares with the working
  tree and is not flagged. `parts/evidence.md` says Evidence must pass once fixed, and `/rite:review`
  keeps a finding only when one of its commands runs on the working tree. To stay under the 8 KB per
  command, `parts/cli.md`, `commit.md` and `state.md` say the same in fewer words.

## [0.8.0] — 2026-09-24

The triage cannot close a fix by mistake. `mark-stale` is its one destructive outcome, and until now
nothing said which results never lead there: a missing heading, no command, a shell that could not
run the command. Now only an output measured under `why: ok` that contradicts the recorded Evidence
marks a fix stale; everything else goes to the residue. The inline limit is the number the
2026-09-24 run measured, 7 KB, and the lifecycle e2e checks that the triage stays inline and sends
only the residue to an agent.

### Added

- **The lifecycle e2e asserts the triage, not only that it ran.** Every autopilot `/rite:fix-all`
  must triage the example's small evidence with no `rite-reproducer`, and a new step plants the
  manifest's `residue_defect`, whose evidence prints past `[limits].inline_triage_max_output_kb`, and
  expects exactly one. A unit test checks, without a model, that the planted fix is over the limit.
- `rite reproduce` tests for a quoted path with a space and a leading `VAR=x`: a missing path or
  command is exit 127 with `shell_error` set.

### Changed

- **`[limits].inline_triage_max_output_kb` defaults to 7**, the break-even the 2026-09-24 run measured
  (7.5 KB at N = 2, 7.0 KB at N = 4). The default was 6, from the 2026-09-23 matrix, while
  `docs/CONFIG.md` said "about 7 KB": two numbers, one citation out of date. The template, the config
  defaults, `docs/CONFIG.md` and `docs/CONCEPTS.md` now cite the 2026-09-24 report; a test pins the
  default to what that matrix computes.
- **Only a measured contradiction marks a fix stale.** `mark-stale` closes a fix without repairing
  anything, and nothing said what does not authorize it. Now the evidence rules, `/rite:fix`,
  `/rite:fix-all` and `rite-reproducer` agree: `NOT REPRODUCED` needs `why: ok` and an output that
  contradicts the recorded Evidence; `no_section`, `no_command`, `unterminated`, a `shell_error` or a
  missing command or path is `CANNOT RUN`, never stale. The `/rite:fix-all` report lists the fixes
  without a command as a finding against the review that opened them.

## [0.7.0] — 2026-09-24

Section titles are configurable, all of them. In a pt-BR repository `rite reproduce` returned six
open fixes as "no command" though each had `$ ` lines under `## Evidência`: the heading was looked for
in English only, it did not match, and the empty result read like a clean fix. The inline triage of
0.6.0 never ran there, and nothing said why. Now every title comes from `[sections]`, a repository can
have its own proposed from its files, and a missing title is reported instead of silent.

### Added

- **`[sections]` names every section Rite reads**: `evidence`, `verification`, `files`, `scope`,
  `gates`, `serialized_resources`, `confirmed_decisions` and `generated_artifacts` join
  `execution_log`, `phase_checks` and `phase_label`, with English defaults — a 0.6.0 `rite.toml` is
  valid unchanged. Each value may be a list: the first title is the one Rite writes, all are read.
- **`rite sections [--all] [--write]`** proposes the block from the titles items and profiles already
  use, recognising each section by what it holds, never by its words; every guess carries its
  evidence, a key nothing matches reliably comes out commented with its candidates, and `--write`
  merges only what matched, keeping comments and order. `/rite:init` uses it on an existing backlog.
- `rite reproduce` gives each fix `why`: `ok`, `no_section` (with `looked_for`, and `near`: headings
  that begin with a title without naming it), `no_command` or `unterminated`, and `heading`, the
  title it found.

### Changed

- `rite check` warns about an open fix with neither an evidence nor a verification title, and about a
  live profile with no gates title.
- `batch-plan` reads a files section listing bare paths (`- src/a.py (the parser)`) when the path
  exists. Gates stay bullets only: the one gates table measured was a catalogue of sixty tools, some
  starting an emulator, and every item runs its gates before closing. `rite sections` shows such a
  table as a commented candidate.
- **A heading with a separated suffix names its section**: `Evidência — e as três vezes`, `Log de
  Execução *(preenchido após execução)*`. An exact heading wins; a plain space is not a separator, so
  `Evidência de que não é artefato` stays another section, and `check` names it as a near miss.
- `rite sections` lets `files` and `scope` share a title, and leaves a key commented when the title
  Rite would write holds in under a tenth of the files.
- **Evidence must run from the repository as written.** The reviewer agent may still experiment in a
  scratch copy, but a `$` line may cite only versioned files, and a script it wrote goes whole into a
  heredoc. A fix opened by a review cited `python run.py` from a copy that no longer existed, and a
  heredoc holding its output instead of its script; neither could ever be reproduced. `rite check`
  now warns about both in an open fix: a script the repository does not have, and a `python -`
  heredoc that is not Python.
- `migrate --from we2002` writes the pt-BR titles in the `rite.toml` it generates.
- The plugin templates write the canonical titles, so a new fix in a pt-BR repository gets
  `## Evidência`.

### Fixed

- **Multi-line evidence runs whole.** A `$ ` line ending in a backslash goes on over the next one,
  and a heredoc takes its body up to its delimiter. Run line by line, `python - <<'EOF'` got no body
  and waited on stdin until killed, and exit 2 read like a reproduced symptom. A heredoc never closed
  runs nothing (`why: unterminated`). Evidence and gates run with stdin closed.
- **A bold line is not a bullet.** Gates and the verification fallback took any line opening with a
  star as a list item, so `**But `ctest` is reachable**` under a gates title became a gate.

## [0.6.0] — 2026-09-24

Tokens, not money, and the triage decided. The report stops pricing and counts: four kinds of token
apart, one cache-weighted number to compare, and every use of Claude Code, not only the rite's. With
the triage judged per batch instead of per fix, `/rite:fix-all` now triages inline and starts a
reproducer only for what inline cannot decide — and a run against 0.5.0 confirms it: the whole
invocation costs 15–36% less, with fewer main-thread turns.

### Changed

- **`rite cost` is now `rite tokens`**, and it counts, never prices. The `[cost]` table is gone (a
  `[cost]` section is now an unknown section); `docs/cost/` is `docs/tokens/`, `docs/COST.md` is
  [docs/TOKENS.md](docs/TOKENS.md). The measured matrices lost only their dollar fields; every token
  count is unchanged.
- **The unit.** Input, cache writes, cache reads and output are printed apart, with `billed` and
  turns. Comparisons use `effective = billed + w × cache_read`, `w = --cache-weight` (default 0.1),
  printed beside every effective number: a ratio of rates, not a price.
- **`/rite:fix-all` triages inline.** `rite reproduce --all` runs the whole batch's evidence in one
  call and the main thread writes each verdict. A `rite-reproducer` starts only for the residue: no
  command, output over `[limits].inline_triage_max_output_kb`, `CANNOT RUN`, or an output that does
  not decide. `/rite:fix` reproduces with `rite reproduce <FIX>`. The three verdict tokens live in
  `parts/evidence.md`, shared by inline triage and the agent.
- **Gates run in bash** — Git Bash on Windows, where `rite gates` used cmd.exe and a gate with POSIX
  quoting (`test "$(…)" = '…'`, `CI=1 npm test`) was red there and green in the model's own shell.
  `[gates].shell = "system"` keeps cmd.exe for gates written for it. The e2e harness checks symptoms
  in the same shell.
- The triage verdict of `tools/experiment.py` is judged per batch, in effective tokens: one
  main-thread turn serves the whole batch. It reports the turn-over N and the output one fix may hold
  inline, never a cap on the number of fixes. With several labels, its report compares them on the
  whole invocation.

### Added

- **`rite tokens` covers all of Claude Code.** A plain prompt is the row `(no command)`; other
  plugins' commands and skills keep their names. `--by command|session|day|project|agent`,
  `--since/--until` (UTC days), `--project` (`--glob` kept), `--markdown FILE` (deterministic),
  and a **Totals** block with the subagent and ceremony shares.
- **`rite reproduce <FIX>|--all [--tail N] [--scratch]`**: runs the `$ ` commands of a fix's fenced
  Evidence (else its Verification) in the gates' shell, and reports commands, exit codes, output, the
  recorded Evidence, `runnable` and `over_limit`. It measures and never judges.
- `[limits].inline_triage_max_output_kb = 6` and `[gates].shell = "bash"`.

### Fixed

- **A batch no longer loops on a gate that was red before it.** A wave whose gate is red aborts and
  leaves its items in progress; when the defect was already in HEAD, `rite status` resumed the same
  task and the next batch hit the same gate — the e2e lifecycle of both examples ran
  `/rite:execute-batch` until it was out of steps (a rule of 0.4.0, unnoticed since the baselines were
  from 0.3.0). The main thread now reruns the gates with the wave's edits stashed; still red, the
  defect is opened as a `high` fix with the gate output as Evidence, and `/rite:fix-all` repairs it
  before the wave resumes.
- **`/rite:close-cycle --yes` archives.** "Never choose an option that moves files" under `--yes` was
  read as forbidding the move the command exists for; the invocation is the confirmation.

### Measured

- **Inline triage wins from N = 2 up**, recomputed in effective tokens from the 0.5.0 matrix
  ([docs/tokens/2026-09-23-fixall-as-is.md](docs/tokens/2026-09-23-fixall-as-is.md)): reproducers
  against one main-thread turn per batch, 6,183 vs 7,570 at N = 1 (within the dispersion), 8,215 vs
  7,535 at N = 2, 16,416 vs 9,266 at N = 4. The gap grows with the batch, so there is no fix-count
  limit. Past about 7 KB of output per fix (6.8 KB at N = 4, 7.1 KB at N = 2), holding it inline costs
  more than that fix's reproducer: hence 6 KB.
- **Confirmed by a run against 0.5.0**: twelve runs of `/rite:fix-all` on `node-minimal` with Sonnet 5,
  N = 1, 2, 4, two repetitions each; every run valid, every symptom repaired. The whole invocation, in
  effective tokens, drops by 32%, 15% and 36%; main-thread turns drop too (12 → 10, 16 → 13.5,
  17 → 11.5), and no reproducer was started
  ([docs/tokens/2026-09-24-fixall-as-is-vs-inline.md](docs/tokens/2026-09-24-fixall-as-is-vs-inline.md)).
- **Baselines** of both examples re-recorded from a passing `run_loop` and `run_lifecycle` each; against
  the 0.3.0 ones, every command is 37–70% lower in billed tokens.

## [0.5.0] — 2026-09-23

Measuring what delegation costs. Until now the token report counted only the main thread, so every
command that hands work to a subagent looked cheaper than it is. It now counts the subagents, and a
seeded experiment turns their cost into a number: what one more fix costs a `/rite:fix-all`, with the
main thread and each agent type reported apart.

### Added

- `close`/`finish --no-repo --reason "…"`: close an item that has no work commit — its only artifact
  is a document outside git, as in a workspace. `done_commit` records the sentinel `none`, which `check`
  accepts; before, the item either borrowed an unrelated HEAD or had its frontmatter edited by hand and
  left `check` red.
- **`rite cost`** (`tools/token_report.py`) counts the subagents. Their turns sit next to the session,
  in `subagents/agent-<id>.jsonl`, and the report used to drop them, so delegating commands looked
  cheaper than they are. Each command now reports `agents` and `agent` (billed, cache reads, turns,
  per agent type) apart from the main thread. It adds USD when a `[cost]` table is declared. An agent
  call with no trace is `"unknown"`, never 0. `--check` fails on one agent more than the baseline.
  Only metrics are kept ([docs/COST.md](docs/COST.md)).
- **`tools/experiment.py`** measures what one more fix costs a `/rite:fix-all`. Each run starts from a
  fresh copy of an example with its tasks finished from a reference solution and N fixes opened
  through the CLI, so only the command under measurement calls the model. It fits a line (intercept =
  fixed ceremony, slope = cost per fix) and writes a deterministic report to `docs/cost/`.

### Measured

- **The subagent floor**: 7,122 billed tokens, $0.036, per fix in `/rite:fix-all`, split into a
  `rite-reproducer` at 2,367 tokens ($0.010) and a `rite-worker` at 4,756 ($0.026). The main thread
  adds 9,912 per fix on a fixed ceremony of 19,373. Run on `node-minimal` with Sonnet 5, N = 1, 2, 4,
  two repetitions each ([docs/cost/2026-09-23-fixall-as-is.md](docs/cost/2026-09-23-fixall-as-is.md)).
  An agent call costs about half a main-thread turn to one, so **delegate work that would cost the
  main thread more than about one turn**.
- **Inline triage for `/rite:fix-all`: inconclusive.** Holding the reproduction output inline is
  nearly free, but a reproducer costs only 0.49–0.90 main-thread turns per fix. Inline triage wins
  only if it adds fewer turns than that, which only a run with inline triage can count.

## [0.4.0] — 2026-09-22

Cutting what an invocation costs. The measurement came first: `tools/token_report.py` reads Claude
Code's transcripts and reports, per command, the median billed tokens, cache reads, turns and the tool
calls behind them. On the 0.3.0 runs of the examples it found the three generators — ceremony in
separate turns (8 fragment reads plus 8 CLI calls around one trivial task), whole documents read (a
84 KB profile, a 191 KB plan), and untruncated command output.

### Added

- **Composite subcommands**, each answering a whole step instead of a part of it: `begin` (resolve,
  select, take, config digest, commit template — idempotent), `context` (the item, its anchored
  source-of-truth section, the profile rules that apply and the matching pitfalls, capped by
  `[output].context_kb`), `gates` (global and profile gates, truncated unless red), `sweep` and
  `finish` (close + check + next).
- `tools/token_report.py` and `tests/baselines/*.json`: the 0.3.0 measurement, with `--check` failing
  when a command regresses beyond a tolerance.
- `tools/build_commands.py`: commands are assembled from `commands/_<name>.body.md` plus the rules in
  `parts/`, each rule written once. `--check` (in the test suite) fails when a command on disk differs.
- `[output].context_kb`, `[limits].read_kb`, `[limits].delegate_above_kb`, `[limits].sweep_hits`.

### Changed

- **Commands carry their rules**: `shared/` is gone and no command sends the reader to another file.
  Each stays under 8 KB, enforced by a test.
- The work commands run `begin → context → work → gates → sweep → commit → finish`: **5 CLI calls and
  no fragment reads**, against 8 reads plus 8 calls in 0.3.0.
- Reading rules are explicit: never open a document above `[limits].read_kb` whole, never read one
  twice, and reports stop at 15 lines. The reviewer, worker and reproducer agents are handed the
  `rite context` payload and may not reopen what it contains.
- `/rite:execute` delegates the implementation to a worker when the repository is above
  `[limits].delegate_above_kb` — the pattern that made `review` cost three times less.
- The CLI is found by `${CLAUDE_PLUGIN_ROOT}`, then `RITE_HOME`, then `PATH`; no command searches the
  disk for it.

### Measured, on the two repositories that use Rite

| | 0.3.0 | 0.4.0 |
| --- | --: | --: |
| Ceremony per `/rite:execute` (fragment reads + CLI calls) | 16 | 5 |
| Documents loaded for `LOOKS-TASK-39` (84 KB profile + 191 KB plan + item) | 277 KB | 33 KB (24 KB context + the 8 KB command) |
| `context` for `TOOL-TASK-04` (12-task cycle, `mastersystem`) | — | 4 KB |

The end-to-end token comparison per command was not re-measured: the examples' e2e runs were replaced
by exercising the new CLI against both real repositories (`begin`, `context`, `gates`, `sweep`,
`finish`, `check`), which is where the budget-sharing defect below was found.

### Fixed

- `context` shares its budget smallest-first instead of filling it in order: a 26 KB item file used to
  leave the plan section and the profile rules at zero bytes.

## [0.3.0] — 2026-09-21

### Added

- **Workspace mode.** `rite.toml` may live in a plain folder whose sub-folders are git repositories.
  Each task and fix names its repository in `repo:` (`new-task --repo`; a fix inherits its origin's);
  `close`, `rebind`, `mark-reviewed`, `mark-stale` and `check` read commits there, and every cycle is
  local. `resolve-cycle` reports `workspace` and `repos`; `commit-refs` reports the item's `repo`;
  `batch-plan` compares `files:` only within one repository. New `shared/workspace.md` tells the
  commands and agents to work and commit inside the item's repository.

## [0.2.0] — 2026-09-21

### Added

- **Ticket per cycle.** `ticket: PROJ-123` in a progress file (`new-cycle --ticket`) puts the key in
  every commit of the cycle, work and bookkeeping alike; `[commit].ticket_format` chooses a trailer
  (default `Refs: {ticket}`) or a subject template (`{ticket} {subject}`).
- **Local cycles.** `local: true` (`new-cycle --local`) keeps a cycle's documents out of git: the CLI
  writes state to the item files and makes no bookkeeping commit, and work commits carry no
  `Refs: <ID>`. `check` warns when `local` and `.gitignore` disagree. `publish <cycle>` turns a local
  cycle into a tracked one in one commit.
- `commit-refs <ID>`: the subject template and trailers an item's work commit must carry; commands take
  references from it instead of writing `Refs: <ID>` themselves.
- `rebind <ID> --sha <commit>`: repoint `done_commit` after a squash or rebase, keeping the review.
- `check` warns when a `done_commit` is not in HEAD's history, and its errors for a missing commit
  suggest `rebind`.

### Fixed

- `close` recognises a bookkeeping commit at HEAD when a ticket precedes its subject.

## [0.1.1] — 2026-09-21

### Added

- `order:` in a progress file's frontmatter sets the execution order of its tasks (listed IDs
  first, the rest by number); `next`, `batch-plan` and the generated table follow it. `migrate` writes it
  when a legacy table's row order was not the ID order.

### Fixed

- `check` reads phase ranges in a profile's phase-checks section ("Phase 4-5", "Fase 6–7") as covering
  every phase in them; single phases were the only form it recognised.

## [0.1.0] — 2026-09-21

First release.

### Added

- `rite.py` CLI (Python 3.11+, stdlib only): `resolve-cycle`, `next`, `new-task`, `new-fix`, `commit-new`,
  `close`, `mark`, `mark-reviewed`, `mark-stale`, `sync`, `check`, `status`, `batch-plan`, `new-cycle`,
  `archive`, `relink`, `anchors`, `stats`, `guard`, `migrate --from we2002`.
- Commands: `/rite:init`, `/rite:new-cycle`, `/rite:plan-to-tasks`, `/rite:status`, `/rite:execute`,
  `/rite:execute-batch`, `/rite:review`, `/rite:fix`, `/rite:fix-all`, `/rite:close-cycle`, `/rite:retro`.
- Agents: `rite-reviewer`, `rite-worker`, `rite-reproducer`.
- Hooks: `PreToolUse` guard for read-only and generated paths; optional `Stop` check.
- `rite.toml` repo config with validation; templates for items, views, profiles, plans and retros.
- `[naming]` templates accept a list: the first names new items, the others are read-only shapes kept
  for items an earlier convention named differently.
- `sync`, `check` and `relink` take `--include-archived`.
- Two examples, `python-minimal` and `node-minimal` (Node 20+, `node --test`, a generated entry point
  with a `--check` generator), each with an `e2e.json` manifest.
- Tests: unit and CLI suites over three fixture layouts, every example checked by `rite check`, and two
  end-to-end runs with headless Claude Code (`run_loop`, `run_lifecycle`) driven by `--example`.

### Migration (`migrate --from we2002`)

- Moves legacy state (emoji tables, pt-BR statuses, dates in columns, `§` section references) into
  frontmatter and turns the tables into generated regions — every state table of a file, not just the
  first.
- Records an approximated `done_commit` in the item's Execution Log, not only in the report.
- Never invents an anchor or a phase: it keeps what it can prove and lists, per item, what the operator
  has to decide.
- Measured on the source repository (four cycles, 407 items): every cycle matches its old tables with no
  delta — see `docs/MIGRATING.md`.
