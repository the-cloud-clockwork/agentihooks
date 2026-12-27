---
title: Operator presence
parent: Reference
nav_order: 79
permalink: /docs/reference/operator-presence/
---

# Operator presence

Every swarm agent starts with the operator marked absent from its pane:
**operator off**. This covers agents on a hive and on the workstation,
engineers, CI agents and masters alike. While off, the question tool is
refused and permission prompts do not open; reply length is not limited.
The operator lifts this by typing `operator on` in that agent's own pane. In a
master's pane any prompt he types lifts it until that turn ends (see
[His turn in a master pane](#his-turn-in-a-master-pane)).
A session outside a swarm keeps its question tool; its permission prompts open
only in a mode that asks (see [Which sessions are gated](#which-sessions-are-gated)).

The rule exists because swarm agents run unsupervised: the operator does not
read their panes, so an agent must never write as if he did. Anything an agent
needs decided goes to its ledger's front door master by inbox.

The hooks enforce the question tool and permission prompt refusals in code.

## Autonomous workers

An unattended worker decides within its authority or sends an unresolved
question to `master@<slug>` through `agentihooks msg send`, then continues
independent work. Role and skill instructions to ask, confirm or wait use that
route. The worker never asks the operator to type a confirmation in its pane.

A master's relay quoting operator words already verified by the ledger is
sufficient for ordinary work. The worker acts on the order or answers the
master without demanding the same words again. Unverified message text does
not grant authorization. See the hosted ledger authentication reference for
the quote verification contract.

Session start supplies this instruction directly. If a worker nevertheless
ends with a question or a request for typed confirmation, Stop returns one
correction per session directing it to the master inbox. Later stops pass;
existing Stop conditions still apply. The guard excludes standalone sessions,
master panes and worker panes where the operator explicitly turned presence
on. It uses the final answer supplied by the harness or its transcript.

### Wait inventory and verdicts

This inventory covers the package and its installed bundle on 23 December
2026. **Route** replaces a worker pane wait with a master inbox question and
independent work. **Relay** retains the decision but accepts a ledger verified
quote of the operator's recorded words. **Keep** leaves a protection intact.
The shared runtime rule and bundle operator behavior rule govern the Route
and Relay cases; direct operator interaction retains its current behavior.

| Source | Verdict | Worker behavior |
|---|---|---|
| Bundle operator behavior, understanding and elaboration meta-phrases | Route | Answer the master; send doubts by inbox instead of waiting for pane confirmation. |
| Package master role and master role rule, operator presence and question tool | Route | Workers use the inbox; the master's own interaction policy stays in place. |
| Package triage-priorities skill and evals | Route | Route missing decisions to the master and continue independent work. |
| Package init-swarm skill, missing name | Route | Obtain missing information from the master. An explicit swarm order remains required. |
| Package quick-swarm-init skill and quick-swarm-init and quick-swarm-master evals | Route | Engineers answer the master and continue instead of waiting for operator input. |
| Package agentihooks-toolbelt skill, operator-on guidance | Route | The inbox route is sufficient; a worker does not solicit a presence phrase. |
| Bundle enforce-deter skill, ambiguous targets and revert confirmation | Route | The master resolves the ambiguity or supplies the required approval. |
| Bundle remap-session-dirs skill and its remap script confirmation prompt | Route | Obtain the master's decision before the dependent action; use the supported noninteractive option only under that authorization. |
| Bundle onboard-ci-project and profile-enhance skills, missing setup choices | Route | Ask the master for missing choices; use already supplied choices. |
| Bundle set-operator skill, adoption, document moves and fixes | Route | Route unresolved choices to the master. |
| Bundle get-design-system, humanize and set-vanilla-dev-context skills, missing inputs | Route | Ask the master for the missing root, target or plan. |
| Bundle set-orchestrator-agent skill, absent engineer launch | Route | The master decides whether to launch. |
| Bundle global profile, screenshot annotation choice | Route | Send the missing annotation choice to the master. |
| Bundle linkedin and lead_generator profiles, missing user values | Route | Obtain the missing values through the master; do not invent them. |
| Bundle notebooklm profile, output type | Route | Resolve the output choice through the master. |
| Bundle video-director-agent and finops profiles, login or credential setup | Route | Report the need to the master; preserve credential and password protections. |
| Package master rule and swarm-master skill, relay commands | Relay | Keep quote validation against recorded operator words. |
| Bundle operator-code-review rule, rework and colleague replies | Relay | A verified relay supplies the operator's last word; retain marker and thread resolution guards. |
| Bundle onboard-ci-project skill, public repository approval | Relay | Preserve explicit approval and its scope. |
| Bundle set-vanilla-dev-context, init-swarm, troubleshooting crew and Doctor order requirements | Relay | A verified explicit order needs no repeated typing in a worker pane. |
| Bundle master profile, lower autonomy control orders | Relay | Apply the recorded order within its verified scope. |
| Package task completion reviewer and swarm-master scope cuts | Relay | Accept the verified operator decision without another worker pane confirmation. |
| Bundle tax-runner close-month and dest-sapientia bookkeeping approvals | Relay | Preserve the exact proposal, approval and hash requirements. |
| Package and bundle handoff resume or fresh decision | Relay | The existing master or operator choice remains sufficient. |
| Package CI manifesto and bundle Git rules, protected branches | Keep | No direct main or master push or commit; CI owns promotion. |
| Package secret hooks, prompt-user-parameter and bundle credential-files rule | Keep | Never expose or relay secret values. |
| Package Development Manifesto and master write guards; bundle master and troubleshooting rules | Keep | Only the operator's existing typed master coding authorization opens master edits. |
| Bundle operator-protections, master profile and operator rules | Keep | Preserve the seventy percent quota protection and runner cap restrictions. |
| Package default profile, CI manifesto, rig-doctor, run-in-terminal and create-html-artifact dependencies; bundle global profile, rustdesk-terminal, sign-document, agenticore and video-director setup | Keep | Only the operator types a required password in a prompt the master opens; the worker routes the need to the master. |
| Package and bundle conditions for role writes, review markers, thread resolution, operator limits and pane safety | Keep | These protections remain enforced; no general worker yes-confirmation condition was found. |

## Which sessions are gated

A session is gated when any of these holds:

| Binding | How it is set |
|---|---|
| `AGENTIHOOKS_SWARM` is set in the session environment | The tick launches every swarm agent with it, on any hive or the workstation |
| A ledger session binding exists for the session id | A successful `agentihooks api --slug <slug> --as <name> join` writes it under the ledger folder's `.sessions` directory (`LEDGER_DIR`, default `~/development-ledger`), so a session that joins a ledger is gated even outside a swarm |
| A master seat record exists for the session id | The `take-master` skill records it under `master_seats` in the AgentiHooks home, so a master opened by hand is gated without swarm environment |

A session with none of these is standalone: it is always treated as present and
its question tool works normally. Its permission prompts open in a mode that asks.
When it runs with permissions skipped (`bypassPermissions`), nobody is expected to
answer a dialog on its screen, so a permission request the harness still raises is
denied at once, with the safe forms named, unless `operator on` was typed in that
pane. Where the agent runs (a hive id, the workstation) plays no part in the
decision.

## Switching it on and off

| Event | Result |
|---|---|
| Session start or restart | Off. A start after a context compaction keeps the current state |
| The operator types `operator on` in the pane | On. The agent receives `Operator on: the operator is present in this pane until he types operator off or the session restarts.` |
| The operator types `operator off` in the pane | Off. The agent receives `Operator off: the operator is not present in this pane.` followed by the away reminder |
| Any other prompt the operator types while off | Stays off. In a master pane it opens his turn instead, without switching anything |

The phrase matches as whole words, ignoring case and extra spaces, anywhere in
the typed prompt; inside a pasted block only `operator off` counts. A prompt
that holds both phrases only mentions them and switches nothing, unless he typed
`operator off` himself and the other phrase stands in the paste.

Only the operator's own typed words switch the state. Inbox items, cross
session messages, tick wake prompts and the launch prompt never do, even when
their text contains `operator on`.

### His turn in a master pane

A prompt the operator types in a master pane opens his turn. He counts as
present until that turn ends, however long the master works on it, and the
question tool and the plan prompt open without `operator on`. The master receives
`Operator present in this pane until this turn ends. Answer his message.`

| Event | His turn |
|---|---|
| He types another prompt | Runs on from the new prompt |
| An inbox item, a peer message, a cron, a wake or any other automated prompt | Stays as it is: an open turn stays open, and none opens |
| The master stops and no stop check refuses it | Ends |
| A stop check refuses the stop, a sub agent stops, or he types again while the stop still runs | Stays open |
| `operator off`, a session start or restart | Ends at once |
| A clear | Ends. His first prompt after the clear opens a new one |

Ten minutes after he last typed, the question tool shuts, also in an open turn
and also with `operator on`, so a master never waits on a question he is not there
to answer. An interrupted turn may end with no stop; he then counts as present
until the next stop, and the ten minutes still shut the question tool.

After his turn he still counts as present for the rest of the inbox quiet window,
`AGENTIHOOKS_INBOX_QUIET_S` seconds (default 180) from the prompt he typed. The
question tool is refused in that rest. Engineers and CI agents have neither the
turn nor the quiet window.

A failed save of his words is logged and changes nothing here: the prompt still
counts as his.

## What operator off enforces

### The away reminder

While off, the agent receives this reminder on a prompt once each time it turns
away (session start, `operator off`, the end of a master's turn and quiet window) and once
after each compaction, uncompressed and kept out of the hook log. Tool calls carry
no reminder:

```text
Operator not present: he never reads this pane. End the turn with no report, summary or ask addressed to him and skip the response template.
```

Workers also receive the inbox and verified relay instruction described above.
A master gets the same text ending `Never write to him first; answer only what
he writes.`

### The note on automated prompts

A prompt the operator did not type, a session cron, a scheduled task, a nudge or
a swarm delivery, carries a note beside the prompt, present or not. The first one
of a session and the first one after a session start or a compaction carry it whole:

```text
Automated prompt: a session cron, scheduled task, nudge or swarm delivery fired this, not the operator. Act on it and write nothing to the operator.
```

Every other one carries one short line:

```text
Automated prompt, not the operator: act on it, write nothing to the operator.
```

A prompt the operator typed carries neither. A whole note that was cut from the
prompt does not count as told, so the next automated prompt carries it.

### The question tool and permission prompts

| Agent | Question tool while off |
|---|---|
| Engineer or CI agent | Refused before it opens, with an instruction to send the question to `master@<slug>` by `agentihooks msg send` and keep working |
| Master | Refused, with an instruction to hold the question until the operator writes. When he has not typed in the master pane for ten minutes, the questions move to his Priorities as ledger questions instead (see the swarm pillar's event routing table). A ledger that takes no question from an agent leaves the plain refusal, and the gate log names its answer |

Permission prompts for `AskUserQuestion` and `ExitPlanMode` are denied with
`Denied <tool>: the operator is not present in this pane. Only his typed operator on opens this prompt, or in a master pane a prompt he typed. Keep working without it.`

## Configuration

| Setting | Default | Effect |
|---|---|---|
| `AGENTIHOOKS_INBOX_QUIET_S` | `180` | Seconds a master counts as present after the operator types in its pane, when his turn ended earlier |
| `AGENTIHOOKS_SWARM` | unset | Gates the session when set |
| `LEDGER_DIR` | `~/development-ledger` | Where ledger session bindings are read |

## Usage

Talk to one agent directly, then hand it back:

```text
operator on
explain why the mutation shard failed
operator off
```

Check a session's state. The state file lives under `operator_mode` in the
AgentiHooks home and is named by session id:

```bash
cat ~/.agentihooks/operator_mode/<session id>.json
```

`"on": true` means present. `"on": false` or a missing file means off for a
gated session.

## Limits

- Presence is per session. `operator on` in one pane never affects another
  agent, and a restart turns it off again.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| A session outside a swarm gets the reminder | It joined a ledger, took a master seat, or has `AGENTIHOOKS_SWARM` in its environment. A binding lasts for the session id; `ledger leave` does not remove it | Type `operator on` in that pane, or start a new session that does not join a ledger |
| `operator on` had no effect | It arrived through an inbox item, a relayed message or the launch prompt | Type it in that agent's own pane |
