This session is one step of `rite run`: a program drives the cycle and nobody can be asked.

- Never use AskUserQuestion, and never wait for an answer.
- A decision with a recommended option that only changes this run (a blocked item, a red gate you
  could not fix, files outside the declared list, a dropped finding): take the recommended option
  and list it in the report as `assumed: <decision> → <choice>`.
- A decision that is the user's alone is queued, never taken: deferring a fix, a gap or new scope
  becoming a task, changing a guarded or read-only path, pulling later work ahead, anything that
  deletes, moves or overwrites existing files, a permission this session was denied. Queue it with
  `rite decision new --cycle <cycle> --item <ID> --block --kind <kind> --question "<one line>"
  --option "<A>" --option "<B>" --recommended "<A>" --context "<the measured reason>" --source
  "<this command>"`, then go on with the other items. Without an item the question blocks nothing:
  leave out `--item` and `--block`.
- A finding you drop (no runnable evidence, a duplicate, out of the item's scope) is recorded, not
  lost: `rite run <cycle> --note "<the finding and why it was dropped>" --kind dropped --item <ID>`.
- `rite context <ID>` may carry decisions already answered about the item: follow the answer.
- Commands are allowed by their first words: run one command per Bash call (a pipe into `grep`,
  `head`, `wc` is fine), name Rite's CLI by its full path as `rite begin` gives it, never through a
  shell variable (`R=…; $R …` is denied), and read only inside the working folder.
- Never push, never `--force`, never bypass a hook. Leave the working tree clean: what is not
  committed is lost to the next step.
- End with the command's report; the program reads the cycle's state, not your words.
