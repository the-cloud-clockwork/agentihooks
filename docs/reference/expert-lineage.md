---
title: Expert lineage
parent: Reference
nav_order: 96
---

# Expert lineage

An expert is a swarm agent built for one mission. It always runs Claude Code
on the Fable model, at effort `high` by default. `AGENTIHOOKS_EXPERT_EFFORT_MAX`
sets both the default and ceiling: `medium`, `high` or `xhigh`. Invalid values,
including `max`, print a refusal and use `high`. Stored efforts above the ceiling
are clamped when read, launched, resumed or handed over.
No agent of a swarm, expert lineages included, ever runs at `max`.
It holds a seat, hands off at the context limit and keeps seat notes like
every swarm agent, and it claims no ledger task.

Experts that follow one another on the same seat form a lineage. Each one
works the same saved mission, hands the seat to the next near its context
limit, and the lineage ends when the swarm accepts a mission proof or its expert
reports that it cannot go on. It takes no next mission and has no rest or wake. Use
one for the hardest work a swarm has: a problem that needs one mind on it from
the first reading of the evidence to the deployed proof.

## The mission

The mission is a document saved by the swarm, never text that lives only in a
prompt. Every expert of the lineage reads the same words.

```bash
agentihooks swarm <id> expert template > mission.md
```

The template holds the line `# Mission: <title>` and five sections, each once
and in this order:

| Section | Holds |
|---|---|
| The operator's words | The order as the operator wrote it, word for word. They win over any reading of them. |
| The problem | What is wrong or missing, in plain words. |
| Evidence | What is proven, with its source, and what is not proven yet. |
| What to deliver | The deliverables, numbered from 1 with no gap. |
| How to report | Who hears what, and at which points. |

`expert start` refuses a mission that breaks the template and names each
fault. The saved text is addressed as `mission:<swarm>/<sha256>`; the same
text has the same address on any lineage.

## Start and steer a lineage

Starting and stopping belong to the master of the swarm and the operator.

`AGENTIHOOKS_EXPERT_AGENT_CAP` limits open lineages per swarm, including those
waiting for a session, to two by default. It accepts a whole number from zero;
zero disables new experts. Invalid values print a refusal and use two. Admission
and writing the lineage are one transaction. A refused start names the lineages
holding the places and writes no mission or sequence number. Existing lineages
are served oldest first within the cap. This leaves the swarm's agent cap and
the efforts of masters, slaves and workers unchanged.

| Command | What it does |
|---|---|
| `agentihooks swarm <id> expert start <mission file> [--effort medium\|high\|xhigh] [--handoff <doc>] [--from <session>]` | Names the one hard task or problem in the saved mission and opens a lineage if the cap has room. Its id, `expert-<n>`, is also its seat label. The effort defaults to the environment ceiling and any higher supported effort is clamped to it. `max` and unknown efforts are refused. Each successor and resume keeps that effective effort. With `--handoff`, the first expert continues a session that was not an expert. |
| `agentihooks swarm <id> expert status [<lineage>] [--json]` | One line per running lineage, or the one named: state, effort, the expert on its seat while it runs, mission title, who started it and who ended it. While a running lineage has no expert on its seat, the line also names its last failed launch and why it failed, and what its launch waits for. With `--json`, the result holds `policy` and a `lineages` list even when empty. Every lineage carries `launch_failure`: the time, the expert that did not start and the reason, or an empty object when its last launch did not fail or the lineage ended. It also carries `launch_wait`: the time a pass last found the launch waiting and the reason, or an empty object when nothing holds it. |
| `agentihooks swarm <id> expert mission [<lineage>]` | Prints the mission line and the saved text. An expert reads its own mission and no other. |
| `agentihooks swarm <id> expert stop <lineage> --note "<why>"` | Ends a running lineage by order. The note is kept, and a handoff that waited on its seat is cleared. |
| `agentihooks swarm <id> expert cannot --note "<report>"` | The expert occupying the lineage reports why it cannot go on. Ends the lineage, sends that report to the front door master, clears its handoff and finishes the expert. Its place is free immediately; closing retries after an interrupted report. |
| `agentihooks swarm <id> expert proof <lineage>` | Prints the mission proof a completed lineage ended on. |

## What an expert may do

An expert does the work inside its mission. The swarm command refuses it every
worker verb (`issue`, `pr`, `done`, `block`, `park`, `ready` and the others),
and the ledger refuses it a task add, any task change, a follow up, a task
group and a split. It lands its own worktree with `agentihooks swarm <id> land`
from its own session, while it holds the seat of its running lineage. Run inside
a worktree an earlier expert of the same lineage left, the command lands that
one; the history of the lineage's seat names those experts. It still queues and dequeues its own pull requests with
`agentihooks swarm <id> merge queue|dequeue <url>`, asks the master through the
inbox and declares its waits with `agentihooks swarm <id> wait`.

The expert role profile carries two skills: `swarm-expert`, the loop from
reading the mission to the mission proof, and `expert-handoff`.

## Handing off

Near its context limit an expert writes an expert handoff and submits it with
the same command every agent uses:

```bash
agentihooks swarm <id> handoff <doc>
```

The body is wider than Handoff v2. It opens with the mission line, names every
deliverable once as done or pending, and carries the assumptions, the tests
and the validation, so the next expert continues exactly where this one
stopped. The next expert confirms the first Next action with
`agentihooks swarm <id> confirm-handoff <transfer> --next "<action>"`.

## Ending on a mission proof

A successful lineage ends on an accepted mission proof. Its expert submits the
proof for success and code checks it. An inability report ends it as stopped,
without claiming success:

```bash
agentihooks swarm <id> expert complete <proof file>
```

| The proof must | Otherwise |
|---|---|
| Open with the mission line | The command names the line it expects. |
| Name every deliverable once, by a bullet that starts `D` and its number | Each missing, doubled or unknown number is named. |
| Hold at least one bullet under Validation, Smoke tests, Regression tests, Semgrep rules and Feature map | The empty section is named. |
| Carry evidence on every one of those bullets, with none labelled hypothesis | The bullet is named. |
| Say `None` under Open items | The proof is refused while anything is open. |
| Link only merged pull requests under Deliverables | Each unmerged one is named. |
| Write each pull request under Deliverables as its full link | A `#number`, an issue link or a link in another form is named. |

A refused proof changes nothing: the lineage keeps running and the expert does
the open work. An accepted proof ends the lineage as `complete`, saves the
proof, tells the master, writes the seat recap and finishes the expert. If the
command fails after it accepted the proof, running it again with the same proof
finishes those steps; the master is told once.

## The Stop gate

While its lineage runs, the end of an expert's turn is refused by the
`expert-stop` gate, unless the expert handed its seat off or holds a declared
wait. The refusal names the ways on: keep working, hand off, complete on a
proof, or declare the wait. An expert whose lineage ended on a proof but whose
completion did not finish is refused too and told to run the completion again.
Its default mode is `deny`. It is set like every gate, to one of three modes:
`agentihooks swarm <id> set expert-stop-gate=deny`,
`agentihooks swarm <id> set expert-stop-gate="log only"` (quoted, the name holds a space) or
`agentihooks swarm <id> set expert-stop-gate=skip`.

## How a seat is kept

Nobody launches an expert by hand. Every pass of the swarm tick looks at each
running lineage and keeps its seat:

| The pass finds | It does |
|---|---|
| A running lineage with an empty seat | Reserves the seat and starts the launch of one expert in a process of its own, so a slow launch does not hold the pass. The next pass prints how it ended. The expert's opening names its number in the lineage. |
| A seat that holds an expert, working or not yet retired, or one whose launch still runs | Nothing: one seat never holds two experts. |
| An accepted handoff waiting on the seat | Launches the next expert with that handoff and the transfer it confirms. |
| An expert whose session was lost while its lineage runs | Resumes it in its own conversation and seat, up to three times in a row, unless the handoff on its seat is one it never confirmed. Its mail stays with the seat. |
| An empty seat whose last expert was lost | Leaves the next expert a handoff first. If the lost expert never confirmed the handoff it was given, that handoff is offered again. Otherwise the swarm writes a recovery handoff: every deliverable pending and marked unknown, the mission and the seat recap to read first. |
| An expert whose lineage was stopped | Closes its open mail with the reason, clears the handoff left on the seat and finishes it. |
| A completed lineage whose closing steps are still owed | Runs them from the kept proof, with or without its expert's record: the master is told once, the recap is kept and the handoff left on the seat is cleared, even when the expert's session died right after its proof was accepted and the swarm already dropped it. |
| An expert of a lineage the swarm does not hold | Finishes it and goes on with the other seats. |
| A lineage whose part of the pass is refused by the swarm store or the inbox | Says so in one line that names the lineage and goes on with the others; a completed lineage keeps owing its closing steps until they finish. |

A launch waits, and says why, while the swarm has no session slot, no hive has
room or the lineage is placed elsewhere. In a swarm that places agents on hives,
the room is read live, so an old stored quota decision never holds a launch a
hive has a place for. Only a swarm that starts its agents without hives also
waits while the host room of the last quota decision is spent. The reason is kept
beside the lineage for `expert status` until a launch succeeds or fails.

An expert is never moved to another model. When its account has no recent
reading of its Fable week, the launch reads it again at once. When that account
cannot run Fable, the launch takes the next account that can. When none can, the
start is refused, the reason names the accounts, and the lineage waits fifteen
minutes before the next try. In every other lane a launch may still fall back to
the swarm's model, and the agent's record then holds the swap as `model_swap`.

A waiting expert holds no worker room on a hive or in the swarm. Actual
sessions and launches still count against capacity.

A launch that fails for another reason
is tried again on the next pass, and its error is kept: beside the lineage, as
its last failed launch until a launch succeeds, and on the binding of the
transfer when the expert followed a handoff. The kept text is one line of at
most 300 characters with secrets redacted and the login of any address dropped
(everything up to the last at sign of the address, so an address that holds a
later at sign loses the text before it); the line the next pass prints carries
the same text. Nothing launches while the swarm is
paused, stopping, stopped or in panic. A sleeping swarm still keeps its expert
seats: a lineage waits for no ledger work. The handoff an expert was given stays on
the seat until that expert confirms it. When a lineage is stopped or completes,
mail still open on its seat goes to the master's seat with the reason.

## Starting from a handoff

A session that was not an expert can pass its work to a lineage. It writes a
Handoff v2, and the master or the operator starts the lineage from it:

```bash
agentihooks swarm <id> expert start <mission file> --handoff <doc> --from <session>
```

The document must pass the Handoff v2 check, or nothing starts. The first
expert gets it in its opening with a transfer to confirm, like any successor.
`--from` names the session the document comes from; without it the starter is
recorded as its author.

## Checks

Each part has a live check the Doctor runs on its timer:

| Check | Passes when |
|---|---|
| `python -m scripts.feature_checks.expert_launch_pin` | Every live expert runs Claude Code on Fable at its effective lineage effort, below the environment ceiling. |
| `python -m scripts.feature_checks.expert_policy` | Reads the live swarms and prints cap, places taken, effort ceiling and sources. The registered fresh check `expert-cap-and-effort-by-variable` fails when occupancy exceeds the cap or a live expert exceeds its effective effort. |
| `python -m scripts.feature_checks.expert_missions` | Every running lineage's saved mission matches its address. |
| `python -m scripts.feature_checks.expert_handoffs` | Every handoff a running lineage holds conforms to the expert handoff, and the one a lineage was started from to Handoff v2. |
| `python -m scripts.feature_checks.expert_seats` | No lineage seat is held by two experts, and every expert on a seat belongs to a lineage the swarm started. |
| `python -m scripts.feature_checks.expert_claims` | No ledger task is claimed by an expert. |
| `python -m scripts.feature_checks.expert_proofs` | Every completed lineage holds a proof that conforms. |
| `python -m scripts.feature_checks.expert_stop_gate` | Every running swarm keeps the Stop gate at `deny`. |
| `python -m scripts.feature_checks.expert_role` | The shipped expert role holds its persona, rule, both skills, Stop gate, identity pin and prompt guard. |

## Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| `mission refused` on start | The mission breaks the template | Fix each fault the command lists and start again. |
| `mission proof refused` on complete | Work is still open or not shown | Do the work each fault names, then submit again. |
| An expert's turn does not end | Its lineage runs and it holds no wait | It is working as designed. Stop the lineage with `expert stop` to end it by order. |
| `expert status` shows `no expert yet` | No pass of the tick has looked at the lineage yet | Wait for the next pass; the line then names the expert, or what the launch waits for. |
| `expert status` shows `waits: <reason>` | The swarm is paused, or the launch waits on a session slot, the host or a hive | Clear what the reason names. `expert status --json` holds the time under `launch_wait`. |
| `expert status` shows `last launch as <name> failed: <reason>` | The last launch of the lineage failed for that reason; the swarm tries again on its next pass | Fix what the reason names when it keeps failing. `expert status --json` holds the time under `launch_failure`. |
| `handoff refused` on start | The document given with `--handoff` breaks Handoff v2 | Fix each fault the command lists and start again. |
| `<name> is an expert; an expert works its mission and claims no task` | An expert ran a worker verb | Do the work inside the mission, or ask the master. |
| `<name> lands only from its own session, while it holds the seat of its running lineage` | `land` ran from another session, or the expert lost its seat or its lineage ended | Run `land` as the expert that holds the seat, in its own worktree or in one an earlier expert of the lineage left. |
