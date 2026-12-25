# Rite

A Claude Code plugin for working through long backlogs with discipline:
**execute → review → fix**, one unit per invocation, independent reviews that *measure instead of read*,
and fixes that reproduce their evidence before touching code. Bookkeeping (status, dates, commits,
progress tables) is done by a deterministic CLI, never by hand.

Rite is agnostic of language, build tool and folder layout: each repository declares its own structure
and naming in `rite.toml`.

> Status: **0.46.0 released.** CLI, core rite, batches, lifecycle, migration, per-cycle tickets, local
> cycles, workspaces, section titles in any language, an inline triage that never marks stale by mistake
> and a `--plan` that takes no item and writes no item state. See [CHANGELOG.md](CHANGELOG.md) and the [Roadmap](#roadmap).

## Install

```text
/plugin marketplace add aguilasa/rite
/plugin install rite@rite
```

For local development: `claude --plugin-dir /path/to/rite`.

Requires Python 3.11+ on PATH (stdlib only) and git.

## Walkthrough: from a plan to a closed cycle

The example below is the harder setup: a **workspace** (a plain folder holding several git
repositories, one plan spanning two of them) and a **JIRA ticket** on every commit. In a single
repository the steps are the same, minus everything about `repo`.

```text
C:\work\                 ← not a git repository; rite.toml goes here
├── api\                 ← git repository
├── web\                 ← git repository
└── docs\plans\plan-name.md
```

### 0. Once per machine

1. Install, or update an existing install:
   ```text
   /plugin marketplace add aguilasa/rite      # first time only
   /plugin install rite@rite                  # first time only
   /plugin marketplace update rite
   /plugin update rite@rite
   ```
2. `/reload-plugins`, or start a new session.

   Once installed, `/rite:update-plugin` does the update, and `/rite:clear-cache` deletes the cached
   versions neither running nor installed.

### 1. Once per folder

3. Open Claude Code in the folder (`C:\work`).
4. `/rite:init` — detects the workspace and its repositories, asks at most four questions, writes
   `rite.toml`.
5. Adjust `rite.toml` if needed ([docs/CONFIG.md](docs/CONFIG.md)):
   ```toml
   [commit]
   co_author_footer = false             # no co-author footer on work commits
   ticket_format = "Refs: {ticket}"     # or "{ticket} {subject}" when a JIRA hook wants the key first

   [gates]                              # optional; run from the folder, so name the repository
   global = ["cd api && <test command>", "cd web && <test command>"]
   ```

### 2. Once per plan (a cycle)

6. Create the cycle with its ticket:
   ```text
   /rite:new-cycle my-cycle --plan docs/plans/plan-name.md --ticket PROJ-123
   /rite:new-cycle my-cycle --plan ~/drafts/plan.md --copy-plan   # a plan outside the repository
   ```
   Confirm the suggested prefix (e.g. `MY`). Without `--ticket` the command asks for one. In a single
   repository it also asks whether the cycle is **local** (its documents stay out of git); in a
   workspace every cycle is local.
7. Preview the breakdown, then write it:
   ```text
   /rite:plan-to-tasks docs/plans/plan-name.md my-cycle --dry-run
   /rite:plan-to-tasks docs/plans/plan-name.md my-cycle
   ```
   Check that every task names one `repo` — work touching both repositories becomes two tasks,
   linked by `depends_on` when order matters. It ends with `rite check` clean.
8. `/rite:status my-cycle` — the first task and the command to run.

### 3. The loop (repeat)

9. `/rite:execute my-cycle` — one task: works and commits **inside the task's repository**, with
   `Refs: PROJ-123` in the message; `rite close` records `done_commit` and queues the task for review.
10. `/rite:review my-cycle` — a clean-context review of the oldest task awaiting it; whatever fails
    becomes a fix (`FIX-MY-001`, …) in the same repository.
11. `/rite:fix my-cycle` — the most severe fix: reproduce, repair, verify, commit.
12. `/rite:status my-cycle` — always tells you which of the three comes next.

Faster: `/rite:execute-batch my-cycle 2` (tasks in different repositories never conflict) and
`/rite:fix-all my-cycle`.

### 4. Push

13. Push each repository yourself (`git -C api push`); Rite never pushes unless
    `[commit].push = "after-each-item"`, where `rite finish` pushes after every task or fix.
14. Squashed or rebased before merging? `rite check` warns that `done_commit` left HEAD's history;
    repoint it with `rite rebind MY-TASK-03 --sha <new sha>`.

### 5. Close the cycle

15. `/rite:close-cycle my-cycle` — needs every task done and reviewed and no open fix; archives the
    cycle.
16. `/rite:retro my-cycle` — groups fixes by root cause and proposes the pitfalls to keep for the next
    cycle. In a long cycle, `/rite:retro my-cycle --phase 2` (or `--since-last`) after a phase review
    keeps what that phase taught for the phases still to run; the final retro reads it.

Keep in mind:

- In a workspace (or a local cycle) the cycle's documents live only on your disk — back them up.
- One task, one repository: if `/rite:execute` finds it must change the other one, it stops and reports.
- A surprising next task? `/rite:status` says why; `rite check --cycle my-cycle` names what is
  inconsistent.

Concepts behind these choices: [local cycles](docs/CONCEPTS.md#local-cycles),
[workspaces](docs/CONCEPTS.md#workspaces). Rite's documents in a repository of their own, apart from
the product's: [split layout](docs/CONCEPTS.md#split-layout).

## Concepts

| Layer | Lives in | Holds |
| --- | --- | --- |
| **Rite** | this plugin | the generic procedure |
| **Repo config** | `rite.toml` | folders, naming, languages, commit policy, guarded paths, generators, gates |
| **Cycle profile** | `<profiles_dir>/<cycle>.md` | confirmed decisions, gates, hot files, phase-specific checks |
| **Item** | task / fix file | scope, `source_of_truth`, done criteria, execution log |

- A **cycle** is a folder with a `progress.json`. Tasks and fixes are one markdown file each (prose
  and `id`); **`progress.json` and `fixes.json` are the only state**, written by the CLI alone.
  `progress.md` / `fixes.md` hold a table rendered from the JSON (between `<!-- rite:begin … -->` and
  `<!-- rite:end -->`) plus free notes; `rite_lib/render_md.py` rebuilds them standalone.
- Finishing an item takes **two commits**: the work (`feat: …`), then `rite.py close <ID>`, which reads
  that commit and records status, date, SHA and file list in `chore(rite): close <ID>`.

## Commands

| Command | Does |
| --- | --- |
| `/rite:init` | adopt Rite: detect conventions, write `rite.toml` |
| `/rite:new-cycle <name>` | create a cycle: folder, views, profile, pitfalls |
| `/rite:plan-to-tasks <plan>` | break a plan into tasks with anchored sources of truth and verifiable criteria |
| `/rite:status [cycle]` | where things stand; the next command to run |
| `/rite:phase [cycle] [phase]` | what a phase delivered, finished or in progress |
| `/rite:execute [cycle] [ID]` | one task, two commits |
| `/rite:execute-batch [cycle] [N]` | N tasks in conflict-free waves |
| `/rite:execute-phase <cycle> <phase>` | every remaining task of a phase in waves, the closing task last |
| `/rite:review [cycle] [ID]` | independent review by the `rite-reviewer` agent; opens fixes |
| `/rite:review-all [cycle]` | every task awaiting review, reviewers in parallel waves |
| `/rite:review-phase <cycle> <phase>` | a finished phase as a whole: regressions, contradictions, plan left out; opens fixes and tasks |
| `/rite:fix [cycle] [ID]` | reproduce evidence, repair, sweep |
| `/rite:fix-all [cycle]` | inline triage (agents only for the residue), then repairs in waves |
| `/rite:run [cycle] [--phase P]` | drive the cycle in the background, one headless session per step; brings you only the decisions |
| `/rite:stop-run [cycle] [--safe]` | stop the run; with `--safe`, between two steps, keeping what it did for the next run |
| `/rite:decide [cycle]` | answer the questions a run queued for the user; unblocks their items |
| `/rite:board [--restart]` | live board of the cycles in the browser, where queued decisions can also be answered; one per repository, replaced when an older rite serves it |
| `/rite:delete [cycle] <ID>` | remove a task or fix created by mistake (never worked on); its ID is not reused |
| `/rite:close-cycle <cycle>` | check preconditions, archive with links rewritten |
| `/rite:retro <cycle> [--phase P \| --since-last]` | root-cause groups; keep, promote, report, prune — of the cycle, or of finished phases of an open one |
| `/rite:update-plugin` | update the installed plugin to its latest version; then `/reload-plugins` |
| `/rite:clear-cache [--yes]` | delete cached plugin versions neither running nor installed, after confirming |

Details: [docs/COMMANDS.md](docs/COMMANDS.md) · concepts: [docs/CONCEPTS.md](docs/CONCEPTS.md).

### A cycle driven for you

`rite run <cycle>` (the CLI, from a terminal; `/rite:run` from a session) runs that loop without you typing each command:
per phase, execute, review, fix until nothing is left, then the phase as a whole — one fresh
headless session per step. It stops when a phase is finished and reviewed, when the only thing
left is a question for you (`/rite:decide`), or when a step leaves something wrong.
`rite run <cycle> --dry-run` shows the first step without running it. Details, limits and
permissions: [docs/RUN.md](docs/RUN.md).

## CLI

Commands never touch state by hand; they call a stdlib-only CLI:

```sh
sh bin/rite <subcommand> [--cycle C] [--root R] [--json]     # finds Python 3.11+ (RITE_PYTHON overrides)
python3 bin/rite.py <subcommand> ...                          # direct
```

`begin`, `context`, `gates`, `sweep`, `finish` (the composites a command uses), plus `resolve-cycle`,
`next`, `new-task`, `new-fix`, `commit-new`, `commit-refs`, `close`, `rebind`, `mark`,
`mark-reviewed`, `mark-stale`, `defer`, `sync`, `check`, `status`, `batch-plan`, `new-cycle`, `archive`,
`publish`, `anchors`, `stats`, `phase`, `relink`, `migrate`, `guard`, `tokens` — see [docs/COMMANDS.md](docs/COMMANDS.md#cli). Exit codes: `0` ok, `1` failure / nothing
selected, `3` no `rite.toml`.

## Configuration

See [docs/CONFIG.md](docs/CONFIG.md). A commented default file is in [templates/rite.toml](templates/rite.toml).
Adopting an existing backlog: [docs/MIGRATING.md](docs/MIGRATING.md). Where the tokens go, subagents
included: [docs/TOKENS.md](docs/TOKENS.md).

## Issues

Report bugs, design gaps and requests through the issue forms, or from the terminal with `gh`:
[docs/ISSUES.md](docs/ISSUES.md) lists the labels and gives an example for each kind of issue.

## Development

```sh
python -m unittest discover tests
```

Tests build throw-away git repositories in three layouts (sub-folder cycles, flat, and a legacy
Portuguese layout) and run the CLI against them, including planted defects that `check` must catch.
`tests/test_rite_is_agnostic.py` fails if a command names a concrete project, tool or absolute path.

### Releasing

Changes go into `CHANGELOG.md` under `## [Unreleased]` as they land. To release, run the **Release**
workflow on `main` from the Actions tab (or `gh workflow run release.yml -f bump=minor`, or `/release`
in Claude Code, which also waits for it and reports the published release) with `patch`,
`minor`, `major` or an explicit `X.Y.Z`. It runs the tests, bumps the version in every file that
carries it, renames `[Unreleased]` to the new version and date, commits `chore(release): X.Y.Z`, tags
`vX.Y.Z` and publishes the GitHub release with that section as its notes. The bump alone runs locally
with `python tools/release.py bump <patch|minor|major|X.Y.Z>`; pushing a `vX.Y.Z` tag publishes the
release of a version already committed.

## Examples

| Example | Stack | Gate | Generated artifact |
| --- | --- | --- | --- |
| [examples/python-minimal](examples/python-minimal) | Python, stdlib only | `python -m unittest discover -s tests` | — |
| [examples/node-minimal](examples/node-minimal) | Node 20+, no dependencies | `npm test` (`node --test`) | `src/index.mjs` from `tools/gen-exports.mjs` |

Each example carries an `e2e.json` manifest (cycle, prefix, plan, gate, a read-only path to probe and
a declarative defect). `tests/test_examples.py` keeps every example green under `rite check` and its
manifest honest — the end-to-end runs read the manifest, so they name no project, path or tool.

End to end, with a real headless Claude Code (costs tokens). Both runs take `--example`
(default `python-minimal`) and work on a throw-away copy:

```sh
python tests/e2e/run_loop.py --example node-minimal --model sonnet
```

Execute → planted defect → review (must open a fix) → fix → write to the read-only path (must be
blocked by the hook).

```sh
python tests/e2e/run_driver.py --example python-minimal --model sonnet --budget 3
```

`rite run` in a worktree: the first step, land, a planted defect, then the run until the reviews find
it, a fix repairs it, its Verification runs green and the phase is reviewed (about $1.30 with sonnet).

```sh
python tests/e2e/run_lifecycle.py --example node-minimal --model sonnet
```

From zero (the example stripped of its `rite.toml` and cycle): init → new-cycle → plan-to-tasks →
execute-batch → planted defect → an autopilot that runs whatever `rite status` suggests
(execute-batch / execute / review / fix-all) → close-cycle → retro, asserting `rite check` and one
close commit per done item after every step.

## Guards

`hooks/hooks.json` registers a `PreToolUse` hook on Edit/Write/MultiEdit/NotebookEdit that blocks
paths listed in `[guards].read_only` and `[[guards.generated]]` (pointing at the generator instead).
It is inert in repositories without `rite.toml`. Shell writes are not visible to hooks; the rite
forbids them in prose.

## Roadmap

| Phase | Delivers | State |
| --- | --- | --- |
| 0 | plugin skeleton, templates, config schema, `/rite:status` | done |
| 1 | `rite.py` CLI + tests | done |
| 2 | rule parts, `execute` / `review` / `fix`, agents, guard hook | done; e2e loop passes on both examples |
| 3 | `execute-batch`, `fix-all`, `batch-plan` | done; e2e lifecycle passes on both examples |
| 4 | `init`, `new-cycle`, `plan-to-tasks`, `close-cycle`, `retro`, `archive` | done; e2e lifecycle passes on both examples |
| 5 | migration guide, `rite.py migrate --from we2002`, `relink` | done; measured on a clone of the source repository (no delta against the old tables) |
| 6 | release: changelog, version tag | done — 0.1.0 |

## License

MIT
