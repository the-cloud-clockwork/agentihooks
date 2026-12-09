---
title: Checkpoints
parent: Reference
---

# Checkpoints

A checkpoint belongs to a swarm and its master seat, stored the same way as seat learned notes (one append-only
Redis list per seat, under `agentihooks:swarm:seat:<master-seat-address>:checkpoints`). It records one
master-operator interaction: the operator's words verbatim, decisions, the full current snapshot of open items
(each with an owner), items resolved this round (each with evidence), and next actions.

## Operator intent

The operator's own words, 9 December: "Check point are semantic diff or logicals diff between masters and
operators interactions, so the operator can know what changed since a last interaction or previous interactions
and keep the mental thread of the progress."

A checkpoint is not a status log entry read on its own; it is one side of a diff. `checkpoint show` and the
"checkpoint" word trigger both default to the diff of the newest checkpoint against the one immediately before
it. A `--since` flag diffs against any earlier checkpoint by number instead. The diff names:

- **newly resolved** — items open in the earlier checkpoint, gone from the later one's open list, with the
  evidence recorded when they were resolved;
- **newly opened** — items in the later checkpoint's open list that were not in the earlier one, with owner;
- **changed** — items open in both, whose owner differs between the two;
- **unchanged, still open** — items open in both with the same owner;
- **decisions added** — decisions in the later checkpoint not present in the earlier one;
- **decisions reversed** — decisions the later checkpoint explicitly marked reversed.

## Commands

```
agentihooks swarm <slug> checkpoint add --asked TEXT [--decision TEXT]... [--reverse-decision TEXT]...
    [--open TEXT|OWNER]... [--resolved TEXT|EVIDENCE]... [--next TEXT]...
agentihooks swarm <slug> checkpoint list
agentihooks swarm <slug> checkpoint show [NUMBER] [--since N]
agentihooks swarm <slug> checkpoint update NUMBER [--decision TEXT]... [--open TEXT|OWNER]... ...
agentihooks swarm <slug> checkpoint resolve NUMBER ITEM --evidence TEXT [--in N]
```

- `add` appends a new checkpoint snapshot and prints its 1 based number; `--asked` is required and holds the
  operator's words verbatim.
- `list` prints every checkpoint, newest first, with its number, time and `--asked` text.
- `show` with no `NUMBER` diffs the newest checkpoint against the one before it; a `NUMBER` picks which
  checkpoint to show, and `--since` names which earlier checkpoint to diff against instead of the immediate
  previous one.
- `update` appends more decisions, open items, resolved items or next actions to an existing checkpoint instead
  of creating a new one.
- `resolve` marks one open item (`ITEM`, its 1 based position in that checkpoint's open list) resolved with
  evidence, and links the resolution back to the checkpoint it closed in (`--in`, defaulting to the checkpoint
  closing it right now).

`add`, `update` and `resolve` are the master seat's or the operator's only, the same gate `learned --prune`
uses. `list` and `show` are read only and open to any seat.

## Trigger

The operator typing the single word `checkpoint`, alone on its line, in a master pane (case insensitive,
whitespace trimmed) injects a directive to run the `swarm-checkpoint` skill: read the latest checkpoints, give
the diff-based status report, then record a new checkpoint for the interaction. The match reuses the same
prompt-word pattern as `allow-master-coding` and `operator on`: it only fires on a prompt the operator actually
typed in a session bound to a master seat.

## Seat brief

A master seat's `agentihooks seat brief` includes a Checkpoints part showing the newest checkpoint's unresolved
open items, each with its owner, clipped to the brief's byte budget like every other part. When it is clipped or
there is no checkpoint yet, the brief names the command that reads the rest: `agentihooks swarm <slug>
checkpoint show <N>` when a checkpoint exists, else `agentihooks swarm <slug> checkpoint list`.
