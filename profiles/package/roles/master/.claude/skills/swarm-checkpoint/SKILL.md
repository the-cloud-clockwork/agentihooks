---
name: swarm-checkpoint
description: Creates, reads, updates, resolves and maintains a swarm master's checkpoints and runs the status report flow the single word "checkpoint" triggers. A checkpoint is the semantic or logical diff between one master-operator interaction and the next, so the operator can see what changed since the last interaction (or any earlier one) and keep the mental thread of the progress, naming items newly resolved with evidence, items newly opened with an owner, items whose owner changed, decisions added or reversed, and items unchanged and still open. Use when the operator types "checkpoint" alone in the master pane, or says "give me a checkpoint", "what changed since last time", "record this as a checkpoint", "show me the diff since the last checkpoint", or when a master-operator interaction is ending and the interaction needs a recorded checkpoint.
---

# Swarm Checkpoint

`SLUG` is the master's ledger. Every checkpoint belongs to the swarm and the master seat
(`agentihooks swarm SLUG checkpoint ...`), stored the same way as seat learned notes. The operator's own words,
9 December: "Check point are semantic diff or logicals diff between masters and operators interactions, so the
operator can know what changed since a last interaction or previous interactions and keep the mental thread of
the progress." `checkpoint show` and this skill's status report default to the diff against the previous
checkpoint; `--since N` compares against any earlier one.

## Steps

1. **Read.** Run `agentihooks swarm SLUG checkpoint list` to see every checkpoint, newest first. Run
   `agentihooks swarm SLUG checkpoint show` (no number) for the diff of the newest checkpoint against the one
   before it: `newly_resolved` (with evidence), `newly_opened` (with owner), `changed` (owner changed),
   `unchanged_open`, `decisions_added`, `decisions_reversed`. Pass `--since N` to diff against an earlier
   checkpoint instead of the immediate previous one.

2. **Report.** On the trigger word "checkpoint", or when the operator asks what changed, give the status report
   from that diff in plain words: what got resolved and its evidence, what opened since then and who owns it,
   what changed owner, what decisions were made or reversed, and what is still open and unchanged. Never invent
   an item the diff did not name.

3. **Record.** At the end of an operator interaction in the master pane, record a new checkpoint:

   ```
   agentihooks swarm SLUG checkpoint add --asked "THE OPERATOR'S WORDS VERBATIM" \
     --decision "decision text" \
     --open "open item text|owner" \
     --resolved "resolved item text|evidence" \
     --next "next action text"
   ```

   `--asked` is the operator's words verbatim, not a paraphrase. `--open` restates the full current open-item
   snapshot (carried-forward items plus anything new), each `TEXT|OWNER`. `--resolved` lists only items resolved
   this round, each `TEXT|EVIDENCE` (a run id, a merged pull request, a command's output). Repeat any flag for
   more than one item. Omit an item from `--open` once it is resolved; the diff then shows it as
   `newly_resolved`.

4. **Extend or correct.** `agentihooks swarm SLUG checkpoint update NUMBER ...` appends more decisions, open
   items, resolved items or next actions to an existing checkpoint instead of making a new one. An item resolved
   after the fact, without a new checkpoint, is closed directly on the checkpoint that opened it:

   ```
   agentihooks swarm SLUG checkpoint resolve NUMBER ITEM --evidence "the evidence"
   ```

   `NUMBER` is the checkpoint's position from `checkpoint list`; `ITEM` is the open item's 1 based position in
   that checkpoint. This marks the item resolved with a link back to the checkpoint it was closed in, so a later
   diff against that checkpoint still shows it as resolved.

5. **Maintain.** `checkpoint show` and `checkpoint list` are read only and available to any seat; `add`,
   `update` and `resolve` are the master's or the operator's only. Keep `--asked` short enough to read in one
   line; put detail in `--decision`, `--open`, `--resolved` and `--next` instead.
