# Concepts

## The loop

```
plan ──/rite:plan-to-tasks──► tasks (one file each) + progress.md + profile
                                   │
   /rite:execute ─► 1 task ─► work commit ─► rite close (bookkeeping commit) ─► reviewed_on: pending
   /rite:execute-batch N ─► N tasks in conflict-free waves
                                   │
   /rite:review ─► rite-reviewer agent measures (does not read) the oldest task awaiting review
                   ─► fixes + reviewed_on: <date>, one commit
   /rite:review-all ─► the whole queue, one reviewer per task, in parallel waves
   /rite:review-phase ─► a finished phase as a whole ─► fixes, and tasks for what the plan still lacks
   /rite:retro --phase P ─► (optional) its lessons into the pitfalls file, for the phases still to run
                                   │
   /rite:fix ─► reproduce evidence ─► repair ─► sweep ─► close        (or: stale, symptom gone)
   /rite:fix-all ─► inline triage, agents for the residue, then waves
                                   │
   /rite:close-cycle ─► archive ─► /rite:retro ─► pitfalls kept, rules promoted, rite issues reported
```

With `[decisions] recommend = true`, every execute, review and fix command ends by asking the
decisions it leaves open — the recommended option first, with its measured reason
([DECISIONS.md](DECISIONS.md)). Off by default.

## Four layers

Each layer knows only what is its own. The rite never names a project, a path, a tool or an ID.

| Layer | Where | Holds |
| --- | --- | --- |
| **Rite** | the plugin: `commands/` (assembled from `parts/`), `agents/` | the generic procedure: selection, order, evidence, commits |
| **Repo config** | `rite.toml` | folders, naming, languages, commit policy, guarded paths, generators, global gates, serialized resources |
| **Cycle profile** | `<profiles_dir>/<cycle>.md` + pitfalls file | confirmed decisions, sources of truth, cycle gates, hot files, pull-ahead precedents, phase-specific checks; dated pitfalls live in the pitfalls file, searched on demand |
| **Item** | task / fix file | scope, `source_of_truth`, done criteria, execution log |

## Cycles

A **cycle** is a folder holding a progress file. Its tasks and fixes live in it, one file per item.
`depends_on` never crosses cycles. A cycle's `prefix` is in every ID it allocates. Tasks run in ID
order, or in the order the progress file's `order:` lists. Closed cycles move to the archive folder and
keep their history (`git mv`).

## State

- **The JSON is the only state.** Each cycle holds `progress.json` — its meta (`cycle`, `prefix`,
  `plan`, `ticket`, `local`, `order`, `seq`, …) and one entry per task — and `fixes.json`, one entry
  per fix. An entry holds the item's fields (`title`, `type`, `phase`, `depends_on`, `source_of_truth`,
  `files`, `resources`, `repo`, `status`, `done_on`, `done_commit`, `reviewed_on`, `review_commit`,
  `origin`, `severity`, `unblocked_by`, and any key of your own) and `file`, its markdown file relative
  to the cycle. The arrays are kept in execution order.
- **Cycles have an order.** `seq` (1 runs first) is set by `new-cycle` after every cycle, live or
  archived, and moves with the cycle when it is archived; `status`, `check`, the board and
  `retro-suggest` follow it. A cycle without one (made before 0.27) sorts last, by name, until
  `rite migrate --from cycle-order` numbers it; `rite set-cycle --seq N` moves one.
- **Item files are prose.** A task or fix file keeps its body and `id:` in its frontmatter, nothing
  else; `check` reports a field written back into it, an item file no entry lists, an entry whose
  file is gone.
- **Only the CLI writes the JSON.** `status`, dates and SHAs through `close`, `mark*`, `rebind`; the
  planning fields through `rite set <ID> --files … --resources … --depends-on …`; the cycle's
  `order`, `ticket`, `plan`, `pitfalls` through `rite set-cycle`. The guard hook refuses an edit of the JSON by hand.
- **Tables are views.** `progress.md` and `fixes.md` contain a generated region between
  `<!-- rite:begin … -->` and `<!-- rite:end -->`; the rest is free text. `rite sync` regenerates the
  region; `rite check` fails when it is stale. The rendering is `rite_lib/render_md.py`, standalone
  (stdlib only): `python render_md.py <cycle folder> [--check]` rebuilds the views without Rite.
- **The dependency graph is a view too.** The progress file's `<!-- rite:begin graph -->` region is a
  mermaid flowchart of each task's `depends_on`, one subgraph per phase — nothing else is stored for
  it. It is rendered only where its marker is: new cycles have it, older ones get it from
  `rite migrate --from graph`. Prose explaining the order goes below the region.
- **Links in the JSON resolve as they did in frontmatter**: a cycle's `plan`, `profile`, `pitfalls`
  from its progress file, an item's `source_of_truth` from its own file.
- **Vocabulary is closed**: task status `pending | in-progress | done | blocked | skipped`; fix status
  `pending | in-progress | done | blocked | stale | deferred`; severity `critical | high | medium | low`;
  `reviewed_on` is `null` (not reviewable), `pending`, or a date.
  The progress view's **Review** column (and the board's) is derived from these, never stored:
  `awaiting` (done, `reviewed_on: pending`), `in review` (`rite begin review` set `review_started_at`),
  `changes` (reviewed, a fix going back to the task — fixes of fixes too — is open), `approved`
  (reviewed, none open), `—` before the task is done.
- **Deleting is for mistakes; giving up is `skipped` / `stale` / `deferred`.** A `deferred` fix is real
  and still there, left out of the cycle by the user's decision (`rite defer`): closed, with its reason
  and `tracked_in` — where the problem lives on — and no commit. `rite delete` removes an item never
  worked on (a duplicate, one created by mistake) and keeps its ID under `deleted` in the state file,
  so no later item gets that number and `git log --grep <ID>` stays one item's history. An item with
  a work commit is given up instead: its record stays.
- **Time spent is active time.** The CLI stamps each transition (ISO 8601 with offset): `started_at`
  is the first move to `in-progress`, `active_since` the period running now, `active_s` the seconds
  of the closed periods — a pause (`blocked`, back to `pending`) does not count — and `finished_at`
  its end: the work commit's time for `close` (in a batch the `finish` calls come later), the call's
  for `mark-stale` and `--no-repo`. A task's `review_started_at` is set by `rite begin review` (each
  attempt restarts it: a review cut short is redone from scratch) and `mark-reviewed` writes `review_s`.
  An item older than these fields gets nothing invented; `rite stats` counts only what was measured.
- **A blocked task waits on another task; a blocked fix waits on the environment** (an emulator, a
  credential, hardware), which Rite does not know. So a blocked fix names in `unblocked_by` the
  command that passes once the environment is there: `rite mark <FIX> blocked --reason "<what is
  missing>" --unblocked-by "<command>"`. `next fix` skips it and names that command, `reproduce
  --all` runs it in place of the evidence, and `/rite:fix-all` returns the fix to the queue when it
  passes. A block with no exit test is refused: nothing would ever re-check it.

## Two commits per item

The work commit (`feat: …`, `fix: …`) carries code, docs and the item's prose. Then `rite close <ID>`
reads that commit and writes `done_on` (the commit's date), `done_commit`, and the file list from git,
and commits that as `chore(rite): close <ID>`. A commit cannot contain its own SHA, so the record is
a second commit — and it is always consistent with the first. With
`[commit].push = "after-each-item"`, `rite finish` pushes both right after.

Work commits name what they belong to with trailers from `rite commit-refs <ID>`: `Refs: <ID>`, and
the cycle's `ticket` if it has one (see `[commit].ticket_format`). With `[commit].co_author_footer =
false` they carry no `Co-Authored-By` trailer.

A squash or rebase rewrites the work commit and leaves `done_commit` pointing at a commit outside
HEAD's history; `rite check` warns (errors once the old commit is gone) and `rite rebind <ID> --sha
<commit>` repoints it without reopening the item or its review.

Some items have no work commit: their only artifact is a document outside git, such as a workspace
document. `rite close <ID> --no-repo --reason "…"` (or `finish`) records `done_commit: none`, dates the
item today and puts the reason in its Execution Log; `check` accepts the sentinel instead of resolving
it. Never borrow HEAD for such an item, and never write the fields by hand. If a work commit turns up
later, `rebind` attaches it.

## Local cycles

Some work is planned only for yourself: the code goes to the repository, the tasks never do.
`"local": true` in the cycle's `progress.json` (`rite new-cycle --local`) makes such a cycle:

- **State is unchanged.** Status, dates and `done_commit` are in the JSON state as always, and
  `next`, `status`, review and fix selection read them the same way. The CLI never took state from git.
- **No bookkeeping commits.** `close`, `mark-reviewed`, `mark-stale`, `mark --commit`, `commit-new`,
  `new-cycle --commit` and `archive` write the files and commit nothing (`"commit": null,
  "local": true`). `close` still reads the work commit — that is code, and it is in the repository.
- **No `Refs: <ID>`** in work commits: the ID would name a file nobody else has. The ticket, if any,
  stays — the tracker is outside the repository.
- **Keep the documents ignored.** Add the cycle folder, its profile and pitfalls file (and the archive
  folder) to `.gitignore`; `rite check` warns when a local cycle is not ignored, and when an ignored
  one is not local (its bookkeeping commits would fail).
- **No backup.** The documents live only on your disk; losing them loses the cycle's history, not the
  code. `rite publish <cycle>` turns a local cycle into a tracked one — `local: false` and one commit
  with its documents — once you have removed its `.gitignore` lines.

## Workspaces

`rite.toml` may sit in a plain folder that holds several git repositories — one plan for two
projects, say. Rite detects it (the root is not a git repository) and runs in workspace mode:

- **Every item names its repository** in `repo:` — `rite new-task --repo api`; a fix inherits its
  origin's. `check` reports an item without one and lists the repositories found.
- `close`, `rebind`, `mark-reviewed` and `mark-stale` read commits and HEAD in that repository;
  `check` resolves each `done_commit` there. Commit the work inside it (`git -C api commit`).
- **Every cycle is local**: the documents live in the workspace folder, outside every repository, and
  no bookkeeping commit is made. There is nothing to `publish` to.
- **One item, one repository.** Work spanning two becomes two items; `/rite:plan-to-tasks` splits it.
- `batch-plan` reads `files:` relative to each item's repository, so the same path in two
  repositories is not a conflict.

## Split layout

When Rite's documents may not enter the product's repository but still need a history, give them a
repository of their own and name the product's in `[repos]`:

```toml
# rite.toml, at the root of the documents' repository
[paths]
default_repo = "product"
[repos]
product = "../../github/product"   # absolute, ~, or relative to this folder
```

- **Cycles are tracked** in the documents' repository: every bookkeeping commit lands there, never in
  the product's.
- **The work lands in the item's repository**: `new-task` writes `repo: product` (the default) into
  the item, so a later change of `default_repo` does not move what it recorded; `--repo .` is a task
  whose work is a document of the root's own repository. `close`, `gates`, `reproduce`, `review` and
  `rebind` read commits and run commands there; `rite begin` gives its folder as `commit.repo_dir`.
- **No `Refs: <ID>`** in a work commit of an external repository: the ID names a document that
  repository does not have. The cycle's ticket still goes in. The link from item to commit is the
  item's `done_commit` and Execution Log (`git -C ../../github/product show …`).
- **Guards** match a path inside a `[repos]` repository relative to that repository, so
  `read_only = ["vendor/**"]` guards the product's `vendor/` — and the root's, if it has one.
- **Start sessions in the documents' folder** with the product added: `claude --add-dir
  ../../github/product`. A session that `cd`s into the product keeps its guards through
  `$CLAUDE_PROJECT_DIR`.
- `after-each-item` pushes both repositories. `check` reports a `[repos]` path that is missing or no git
  repository, a `default_repo` that names none, and the documents' folder sitting inside the product's
  repository (worse when it tracks them).
- Evidence and gates run in the product's repository: a path they cite is read from there.

## Decision queue

A command run with nobody to ask cannot stop for a question, and some questions are the user's alone:
deferring a fix, turning a gap into a task, touching a guarded path. Guessing them is worse than
waiting. Such a run queues the question instead — `rite decision new`, with its options and the one
it would take — and, when an item cannot go on without the answer, blocks that item on it. The rest of
the cycle goes on.

The queue is `decisions.json`, next to the cycle's state and written the same way. `rite status` lists
what waits and suggests `/rite:decide` once nothing else can be picked; `/rite:decide` asks the queue
in one go. An answer is recorded once, puts the blocked item back to `pending`, and reaches whoever
works that item next through `rite context`. A cycle does not close over an unanswered decision.

This is not `[decisions] recommend` ([DECISIONS.md](DECISIONS.md)), which asks at the end of a run that
has someone to ask.

## Engineering disciplines

- **Measure, do not read.** Logs and ticked boxes are leads; only commands run now count.
- **A phase check is due when its phase is.** One that fails on what a task of its phase still pending
  is to deliver is reported `PENDING`, not filed; the review of the phase's closing task, which depends
  on the whole phase, makes any check still red a fix.
- **Every number has a tool** versioned in the repository.
- **Control before test**: show a checker can fail before trusting it.
- **Reproduce before fixing**; a fix whose symptom is gone is **stale**, not fixed.
- **Fix the generator, not the generated.** The guard hook enforces it.
- **Negative results are results.**
- **Discrepancy sweep** after every item: grep what you changed across docs, config and other items.

## Batches

A batch relaxes one rule — more than one item per invocation — and nothing else. Items share a wave
only when they share no file, no serialized resource and no dependency; when the dependency graph and
the conflict matrix disagree, the matrix wins. Workers (subagents) edit; the main thread commits, one
item at a time. Default size 2; never "all" for tasks — except `/rite:execute-phase`, which runs one
phase whole: the phase is where review catches up.

Gates are measured twice. Once on the combined tree, to abort a wave that breaks the build. Then per
item, with the later items' files stashed, right before its commit: that tree is the commit, so the gate
result an item records reproduces there. The item's criterion (or Verification) commands are rerun on
that same tree, and their output is the only measured output its Notes record. A worker's own runs are
only a check — other workers are editing the same tree — so it writes no counts. A wave of n items runs
its gates n + 1 times.

## Delegation cost

A subagent is a fresh context: it pays for reading its payload again, but not for the main thread's
history. Everything here is in tokens; where two sides are compared the unit is
`effective = billed + 0.1 × cache read` — the weight is the rate of a cache read relative to an input
token, not a price. Measured on `node-minimal` with Sonnet 5 (`tools/experiment.py`, report in
[tokens/2026-09-23-fixall-as-is.md](tokens/2026-09-23-fixall-as-is.md)), one more fix in `/rite:fix-all`
adds:

| | Billed tokens |
| --- | ---: |
| main thread | 9,912 |
| **subagents (the floor)** | **7,122** |
| `rite-reproducer` | 2,367 |
| `rite-worker` | 4,756 |
| all | 17,034 |

A `/rite:review` (the control) spends 12,686 billed tokens in its reviewer.

**The rule: delegate work that would cost the main thread more than a fresh context does.** A fresh
context is paid per call; a main-thread turn is paid on a context that keeps growing, but one turn
can serve many items.

Applied to the `/rite:fix-all` triage — reproducers per batch against **one** main-thread turn that
runs `rite reproduce --all` and holds its output (effective tokens, medians of two repetitions,
[tokens/2026-09-24-fixall-as-is-vs-inline.md](tokens/2026-09-24-fixall-as-is-vs-inline.md)):

| N | reproducers (agent) | inline (1 turn per batch) | effective agent | effective inline |
| ---: | --- | --- | ---: | ---: |
| 1 | 5,376 billed + 8,561 cache read | 2,699 billed + 46,356 cache read | 6,232 | 7,335 |
| 2 | 6,272 + 21,750 | 2,487 + 50,073 | 8,447 | **7,494** |
| 4 | 12,240 + 43,236 | 3,221 + 58,061 | 16,563 | **9,027** |

**Inline wins from N = 2 up, and the gap grows with the batch**: one turn serves the whole batch while
the agents multiply a fresh context per fix. At N = 1 the agent is ahead, but within the dispersion
between repetitions, so the rule is stated from N = 2. What the main thread holds is the output: past
7 KB per fix (7.5 KB at N = 2, 7.0 KB at N = 4), holding it costs more than that fix's reproducer,
hence `[limits].inline_triage_max_output_kb = 7`. So the triage is **inline by default, at any batch size;
an agent only for the residue** — no command (`why` other than `ok`), output over the limit, a
`shell_error`, `CANNOT RUN`, or an output that does not decide. None of those is ever *stale*: only an
output measured under `why: ok` that contradicts the recorded Evidence closes a fix unrepaired.

The 7 KB is the example's, not a constant: **the cost of a subagent grows with the size of the
repository, so does the cost of an inline turn, and it is the ratio between the two that decides.**
On a real repository a reproducer cost 20× the example's and the break-even was 72 KB
([tokens/2026-09-25-inline-triage-limit.md](tokens/2026-09-25-inline-triage-limit.md)). So the limit
is measured, not inherited: `rite tokens --suggest-limits` gives the repository's own.

Confirmed by a run: twelve `/rite:fix-all` invocations, the 0.5.0 tree against inline triage
([tokens/2026-09-24-fixall-as-is-vs-inline.md](tokens/2026-09-24-fixall-as-is-vs-inline.md)). The whole
invocation costs 32%, 15% and 36% less at N = 1, 2 and 4, with fewer main-thread turns, not more.

`rite tokens` (`tools/token_report.py`) reports the agent side apart, per agent type. With the agent
fields in a baseline, `--check` fails on one agent more than the baseline, whatever the tolerance, so
a new agent in the rite shows up in the gate.
