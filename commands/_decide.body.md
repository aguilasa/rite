---
description: Answer the decisions a Rite cycle queued for the user — asked together, recorded, items unblocked
argument-hint: "[cycle]"
allowed-tools: Bash, Read, AskUserQuestion
parts: [cli]
---

# /rite:decide

Arguments: `$ARGUMENTS`

Records the user's answers and nothing else: no code, no item is worked on here. The queue holds
what a run with nobody to ask could not decide alone (`rite decision new`); each answer goes back to
whoever works the item next, through `rite context`.

1. `rite resolve-cycle [cycle] --json`; several live cycles and none named → ask which, never guess.
2. `rite decision list --cycle <c> --json`. `open` is 0 → say so, give `rite status`'s `next`, stop.
3. Ask them, oldest first, with AskUserQuestion: at most 4 questions per call, as many calls as the
   queue needs. Per question: the decision's `question` (its ID and `item` in the header), its
   `options` as written, the `recommended` one first with ` (Recommended)`, and `context` as the
   description. Read the item (`rite context <item>`) only when the context does not let you say
   what each option changes. Never answer for the user, never drop a question.
4. Per answer, in order: `rite decision answer <ID> --cycle <c> --answer "<the option's label, or the
   user's own words>" [--note "<what they added>"] --json`. An unanswered question stays open.
5. `rite check --quick --json`, then `rite status --cycle <c> --json`.

## Report

At most 15 lines: each decision with its answer and the item it put back to `pending` (`unblocked`) ·
the ones left open · `next:` the command `status` suggests.

<!-- rite:parts -->
