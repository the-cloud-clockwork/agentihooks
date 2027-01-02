---
title: "Swarm"
parent: The Four Pillars
nav_order: 8
permalink: /docs/pillars/swarm/
---

# Swarm
{: .no_toc }

Run a crew of Claude and Codex agents over the tasks of a swarm ledger, each in its own herdr pane.

1. TOC
{:toc}

---

## What a swarm is

A swarm is a herdr workspace named `<repo>-<code>`, after its repo folder and its swarm code. Its agents work the
tasks of one swarm ledger, read on its page and through `agentihooks ledger`, and every task belongs to a lane:

The ledger page is read only: a presentation layer for the operator. The one write path is the API route code, run
in process by every agent, service and hive client and reachable as `agentihooks api`; `agentihooks ledger` stays
for reads and page or infra operations (`new`, `serve`, `watch`, `chat`, `storage`). Nothing ever writes to the page.

| Lane | Agent |
|---|---|
| `eng` | An engineer working a code task end to end with the dev-cycle skill. |
| `ci` | A CI engineer whose only job is CI speed; it proposes each further bottleneck as a follow up. |
| `review` | Review tasks with reviewer names and numbered seats; see [Review lane](../reference/swarm-review-lane.md) for configuration and limits. |
| `master` | The one agent the operator talks to. It troubleshoots with read only diagnostics, plans with the operator and configures the swarm, the ledger and the operator's environment with him through the agentihooks commands and tools. It works no task and never edits code or config files in a repository, commits or merges. |

Agents run on [hives](hives.md), the machines joined to the swarm; [Deployment modes](../reference/deployment-modes.md)
says where the controller, ledger and Redis run. See [repository matching across machines](hives.md#matching-a-repo-across-machines)
for local checkout paths matched by origin, [workstation fallback](hives.md#workstation-fallback-for-workers) when
a headless worker refuses, and [placement waits](hives.md#placement-waits) for the tick's refusal messages.

## Quick swarm

A quick swarm is the smallest swarm: one herdr tab on the workstation, with no Redis, no ledger server and no
Docker Compose. The session that runs `agentihooks quick up` becomes the master in pane 1. Engineers open in the
panes to its right, ordered left to right: three engineers by default and four at most, so four agents and five
at most with the master (`--agents 2` to `--agents 5`). Every
agent, the master included, gets an equal column. Outside herdr, or with its server down, `quick up` refuses and
says why. An engineer whose agent exits back to a bare shell within 20 seconds of its launch, such as a seat with no
account free, fails `quick up`, which names it and leaves it pending for the next round. Without an authentication
option, an engineer starts on a routed account. Where no account is registered, a seat starts on the ordinary login of
its agent; where one is, a quick seat never falls back to bare Claude, the router reads the operator's token block even
when the shell left in a reused pane never loaded it, and a launch whose agent was not routed fails and leaves the
seat pending instead of ready.

| Piece | Where it lives |
|---|---|
| Seats | `seats.json` in the quick folder under `~/scratchpad/<repo>/quick-<id>/`: position, pane, harness, session name, state, authentication mode and safe account reference |
| Seat notes | `seats/<seat>/` holds `plan.md` (checkbox stages), `notes.md`, `learned.md` and `handoff.md` |
| Culture | `culture.md`, read into every seat's injected block |
| Room | `room/chat.jsonl`, chat between seats that share no native channel |

Every launched seat carries `AGENTIHOOKS_QUICK_SWARM`, `AGENTIHOOKS_QUICK_SEAT` and `AGENTIHOOKS_QUICK_DIR`;
the original master is found by its herdr pane. agentihooks injects a `QUICK SWARM` block (role, seat folder,
plan state, culture) on the first prompt, after compaction, when it changes and every 40 tool calls.

- The master is the operator's front door. It takes work from whatever source the operator names, tells engineers
  at the start to wait for the operator, and tracks each seat folder.
- An engineer is briefed by the operator, writes its plan as checkbox stages, reports it to the master before it
  starts and works one plan at a time.
- The master reaches a Claude engineer with Claude Code's own session messaging, addressed by the session name
  every launched seat gets (`quick-<id>-<seat>`). Every seat reaches the master, the operator's own session, with
  `agentihooks quick send master "<text>"`, and any pair with a Codex seat uses `agentihooks quick send <seat>
  "<text>"`; `agentihooks quick room` reads what was sent.
- At the compaction limit a quick seat writes its Handoff v2 to its seat folder (Read first takes `seat:<seat>`)
  and runs `agentihooks quick handoff`. It checks with a dry run of the real launch that the successor can start; a
  start that cannot work is refused with its reason and the session stays open. At its next stop the session ends
  with its pane kept and the successor opens in the same pane with the seed and the handoff as its opening prompt.
- A live master stays in its seat for 300 seconds after the operator's last typed message, and until the turn that
  message started ends, by the same rule as the master of a ledger swarm. A cron, a delivery, a text of the quick tick
  and an opening prompt never restart the counter. Text he wrote and has not sent holds the master too, see
  [Keep going past the limit](#keep-going-past-the-limit). A handoff given meanwhile is accepted and completes itself; a second
  `quick handoff` is not needed. `--adopt` from the master's own pane takes the handoff back, and so does his
  `keep going`, until he types the handoff word (see [Keep going past the limit](#keep-going-past-the-limit)). `quick relaunch master
  --force` and `quick stop` are refused meanwhile. The close after a quota handoff waits too, and a master past its context limit
  whose handoff is held keeps its tools to answer him. A master that has died is never held, and engineer seats have no hold.
- A successor takes the place of one seat, so its start checks no agent cap and asks no Redis, also where one
  answers. Only a quick swarm started inside a ledger swarm holds that swarm's caps.
- When the start fails after the session ended, the pane shows the reason, the command that starts the seat again and
  the way back to its last session. The start is tried again after 1, 2, 4 and 8 minutes, then by each hourly round.
- A relaunch of a seat whose pane was closed opens a new pane beside a seat that still has one, or in a new tab when
  every pane of the swarm is closed, and records it in the seat.
- A start that was cut off, by a restart of the computer for example, leaves its seat launching. After 15 minutes
  `--force` and `--adopt` accept that seat again, and the hourly round starts it when its pane sits at a bare shell.
- A quick seat runs without the inbox channel, which needs Redis; seats write to each other through the room.
- `agentihooks quick send` tells the receiving seat at once when its pane sits idle with nothing typed; a busy
  seat sees the waiting count in its `QUICK SWARM` block at its next tool call, because the block changes with it.
- Every quick swarm master runs its **Session Root Cron**, a session cron that fires every 30 minutes and reminds it of
  three checks: crew members idle or unresponsive, monitors stale or stuck, and that a crew member not responsive for
  longer than one hour is replaced in place on its pane, with its handoff for the next agent. The operator ordered it on
  31 December 2026 so that no master sits idle while its crew is stuck. Setting it is one of the first five things of
  every master: at the first launch, as a successor, after a relaunch and after taking the seat over by hand.
  `agentihooks quick root-cron` prints the exact call, which is `CronCreate` with `*/30 * * * *`, recurring and the one
  prompt of the package word for word; the master's opening prompt carries it too. A master runs one: a second such
  call is refused while the file of session crons holds the first.
  - Claude Code and Codex write no file of their session crons: Claude Code keeps them in memory until the session
    ends, and Codex has no session cron at all. So the hook writes the file: each `CronCreate`, `CronList` and
    `CronDelete` call is recorded as it returns in `session_crons/agent-<pid>.json` in the agentihooks home, for the
    agent process the timers live and die with.
  - While that file holds no Session Root Cron, the master is told to set it, with the exact call: at its session
    start, with its `QUICK SWARM` block and at each stop, which is refused once and then passes. A master that runs it
    hears nothing, and no other session is ever told: not an engineer, not a sub agent, not a session outside a quick
    swarm.
  - A master on a harness with no session cron is told its harness by name and runs the cron as the durable cron of its
    seat instead: `agentihooks quick root-cron --durable`, which adds it once however often it is run. It counts as
    running while it was added or fired within the last 75 minutes.
  - A master or the operator adds what the quick swarm must be reminded of:
    `agentihooks quick root-cron add "<reminder>"`, and `agentihooks quick root-cron remove <number>` takes one away.
    The reminders are kept in `root-cron.md` in the quick folder, one line each, and follow every firing, so a
    successor that sets the cron receives the same ones.
  - Each firing is also followed by what code measured of every crew member: its last sign of life and what waits
    for it. One hour without a response is measured by code, not judged by the master. Every hook event of a member's
    session is kept as its sign of life in its seat folder (`seen.at`), and a tool call that began stands as open
    (`tools.json`) until it returns. A member is unresponsive when something waits for it, a room message it has not
    read, a nudge that never reached it or a turn that never ended, and it gave no sign of life for over an hour
    since. The five minute check (`agentihooks quick tick --checks`) then replaces it in place: the pane is kept, the
    agent is ended and its successor starts from the seat's handoff, which code writes from the seat's plan when the
    member left none of its own, and the master is told through the room. It happens once, the successor has an hour
    of its own. When the successor does not start, the master is told that instead, with the reason and the command
    that starts it at once, `agentihooks quick relaunch <seat> --folder <folder> --force`, and the seat keeps
    `successor.owed` in its folder: each later five minute check starts the successor once the seat's pane is a bare
    shell, also while herdr still lists the ended agent there, and tells the master when it started. Two failures of
    the same kind in a row end these tries, as in the hourly round. A member nothing waits for is idle however long it
    is quiet. A member the operator types to, one inside
    a tool call of a working agent, one whose pane herdr cannot read and one that never gave a sign of life are never
    replaced.
- Every other recurring session cron of a quick seat is refused, the master's too: it ends with its session. The seat is
  told the command that outlives
  it: `agentihooks cron add --expr "<cron>" --tz UTC --seat <seat>@quick-<id> "<prompt>"`. At each firing the agentihooks
  scheduler of this host posts the text to the room and tells the seat as `agentihooks quick send` does. It needs that
  scheduler and its store, which the rest of a quick swarm does without. An address with no live quick seat is refused.
  After `quick stop` such a cron delivers nothing; end it with `agentihooks cron remove <id>`.
- The quick tick runs inside the hourly safety nudge round (`agentihooks safety-nudge round`, installed by
  `quick up`), because a quick swarm has no Redis for the agentihooks scheduler. It nudges idle engineers whose
  plan has open stages, tells an idle seat of room lines it has not been told about and relaunches a pending seat
  whose pane sits at a bare shell. An engineer whose agent exited, leaving its pane at a bare shell, is started
  again in that pane with its seed; the master never is. An engineer whose idle agent shows Claude's signed-out
  notice (`Not logged in · Run /login` or `Login reached its time limit`) below its input box, with its seat ready
  or pending, is ended with its pane
  kept and its seat held launching, then started again; `agentihooks quick relaunch --force <seat> --folder
  <folder>` does the same for one seat, the master included, from any shell and from the seat's own pane. Both end
  only a session that runs in the pane recorded for the seat: one of the same name in another pane lives on, and
  with none in the seat's pane nothing is ended and the seat starts anew. The quick tick
  never types into a pane at a bare shell, where herdr
  can still report the exited agent idle and the shell would run the text as a command, nor into a busy pane or
  one holding typed text. It never nudges the master and retries a prompt herdr did not take on the next round.
- A second line of the same cron job runs `agentihooks quick tick --checks` every five minutes, for the master alone.
  It tells an idle master of waiting room lines, tells it of a typed time limit at half the time and at the deadline,
  in one message when a short limit ended between two checks, and starts a task completion round when the last one
  began 30 minutes ago. While a seat's handoff waits, both cron lines tell its old session only of a schedule that
  fired and was not told yet, once it is idle, and the successor's opening prompt lists those nobody read.
  A quick swarm started before this line existed gets it with
  `agentihooks safety-nudge install`.
- A task completion round (`agentihooks quick review`) is a process of its own. It gives the lines of the quick folder's
  `completion/list.md` and the last report to a headless session on the master's harness, with the text of the
  `task-completion-reviewer` agent: Claude with the shell write guard of the `reviewer` role, Codex in a sandbox that
  writes only its run and temp folders. The [limits of that guard](../reference/read-only-roles.md#limitations) apply. Every task that is not done or half done goes to the master as one room message with
  what is missing. One that has not moved by the next round, with nobody on it, is held as a passed time limit: the
  master starts no builder until an expert is started or a `quick send` names the held id. The hold ends when somebody
  is on the task, it moves, it is finished or it leaves the list; a hold
  the master drops comes back while the line stands. An empty list is told once and starts no session.
- A time limit the operator types to the master is kept in the quick folder and works as
  [for a ledger master](../reference/cli-commands.md), without Redis. A successor reads the open ones in its brief.
- A relaunched seat's agent records its herdr pane and session id in the seat at its first hook, while the seat
  reads launching, so it stays a member without its seat variables. A relaunch whose agent never records itself
  leaves the seat pending and fails loudly. `agentihooks quick relaunch <seat> --folder <folder> --adopt`, run
  from a live session, records that session and its pane as the seat's occupant; it never takes a seat whose start can
  still run,
  a seat whose recorded pane herdr shows running an agent, or another seat's pane.
- `agentihooks quick stop` removes the room, each seat's place in it and the registry; the seat folders stay.
  While the operator talks to the master it is refused; `--now` stops the swarm at once.

### Names of the crew

`quick up --names marketer,video-director,publisher` gives each engineer its session name in pane order, and
`--master-name orchestrator` names the master's seat. The master that runs the command decides both. The name stands
in `seats.json`, so every handoff, relaunch, forced relaunch and retry starts the agent under the same name: in Claude
Code, in Codex, in herdr and in the address the seats read in their opening prompt. The herdr pane of the running
master takes its name at once, unless the master is an agent of a ledger swarm; its session takes it at its next
start. Seat ids, seat folders and `quick send` keep `master`, `eng-1` and so on. Without the options a session is
named after the quick id and its seat, such as `quick-1a2b3c4d-eng-1`.

A seat of a crew that already runs gets a name with `quick relaunch <seat> --name publisher`, the master's seat
included. The session is ended by its old name, or by its session id when its pane is still busy, as the first
master's session never had the name of its seat. The new one starts under the new name in the same pane, from the
handoff in the same seat folder. The seat takes the name once its pane is a bare shell: a start that then fails
keeps it for the retry, and a session that did not end can still be ended by its old name. Without `--folder` the seat is looked up in the quick
swarm of the session that runs the command. A quick swarm nobody names keeps its names.

These names are refused, by `quick up` before any pane opens and by `quick relaunch` before a session is ended:

- a list that does not hold one name for each engineer
- a name given twice
- a name a live session on this computer has, or one another quick swarm saved for a seat whose pane still stands
- the name of a swarm agent, such as `master@code`
- a name herdr or a folder would change: only lowercase letters, digits and dashes, starting with a letter and ending
  with a letter or digit, at most 32 characters; `api`, `default`, `help`, `status` and `operator` are taken

### Saved local commands

Use `quick up --command` with a JSON argument list for all engineers, or repeat
`--engineer-command` with `N=JSON` to override engineer N. Numbers start at one
and exclude the master. For example, `--harness claude,codex,program` can combine
two native wrappers and a local watcher. A `program` seat requires a command.
The executable is resolved against the selected directory and caller's `PATH`;
spaces and shell characters in arguments remain literal. Credentials belong in
the program's environment or an existing named native authentication reference.

Wrappers retain native authentication, profile setup, opening prompt and session
binding. The wrapper receives its saved argv prefix followed by generated native
CLI arguments, and `AGENTIHOOKS_QUICK_PROMPT_FILE` names its opening prompt file.
It must forward the arguments and environment to the declared native CLI.
Ordinary programs use recorded process identity instead of hook acknowledgements;
the tick never types agent prompts into them. They have no agent hooks or
automatic conversational handoff. Room messages stay stored.

Initial launch, retry and manual or forced relaunch reuse the saved argv and
native authentication choice. Status and master context show safe command
identity and lifecycle capabilities. See [the CLI examples](../reference/cli-commands.md#agentihooks-quick).

### Native quick authentication

`quick up --auth default` starts native engineers on each CLI's ordinary local
login outside automatic quota tiers. `--auth api` starts the plain harness on
the caller's inherited `ANTHROPIC_*` environment, with no account routing and
no native login probe; a master that itself runs unrouted on an inherited API
token, with no account registered to route to, picks it with no `--auth` typed
at all. `--auth named:reference` chooses an existing account suffix or token
environment variable name for that harness. Pass a reference, never a
credential value. A missing or incompatible named reference is refused before
panes are created.

An agent started with `--auth api` gets the `ANTHROPIC_*` endpoint, token or
API key, custom headers and model names of the process that starts it, so they
need to stand only in the master's own shell. They pass through a file only
its owner can read, which the launcher removes before the harness starts; a
failed launch removes it too. A pane whose shell has its own endpoint and
credential keeps them. The automatic retry round holds no such values: it
starts an api seat only when the pane's shell has them. Otherwise
`quick status` shows `api_start`, the command to run in the master's pane.

One choice applies to every engineer. A comma separated list gives one choice
per engineer in pane order, including mixed Claude and Codex seats. Omitted
`--auth` keeps routed behavior, unless the master's own authentication is api
with no account registered. The master keeps its current authentication;
engineer selection changes no global login.

The registry and `quick status` retain the safe `auth` mode and `account`
reference. The master context identifies explicit modes as outside automatic
tiers. Handoff, forced relaunch and automatic retry reuse the saved choice even
when the caller's environment changes. Default and named engineers keep native
sign in and session binding checks; unavailable authentication leaves a seat
pending. Quota driven switching remains active for routed seats.

## Event driven engine

Every swarm runs the `events` engine: the hub offers ready tasks on the NATS JetStream bus and hives pull them.
The `engine` setting takes only `events`, its default; any other value is refused, and every stored swarm reads as
`events`.

```bash
agentihooks swarm <slug> set engine=events
```

### The life of a task

1. **Ledger write.** Every task and phase change goes through the ledger outbox, which relays it within a second as a
   `task.changed`, `task.removed`, `phase.changed` or `phase.removed` event on `swarm.<slug>.task.<id>` or
   `swarm.<slug>.phase.<id>`. All events live in the `AGENTIHOOKS-EVENTS` stream. Each time `claimed_by` changes, the
   task's `claim_generation` goes up by one.
2. **Offer.** The hub's `readiness` reactor offers each claimable task of an `events` swarm on every pass. The
   offer is a `task.ready` event, with id `ready:<slug>:<task>:<generation>`, on the lane work queue
   `swarm.<slug>.ready.<lane>`. The hub offers no event still on the queue, except to move it behind a
   better one, and the bus drops a repeat of the same id that arrives within 120 seconds, so a task whose offer left
   the queue unclaimed is offered again after that window. Each work queue is its own stream on `agentihooks.queue.<name>`.
3. **Pull.** A hive's spoke takes an offer only when it has room. Before it acts, the offer is checked against a
   fresh ledger read: by a master spoke itself, and by the hub when it admits an eng, ci, review or plan offer. The
   hub reads only the task, the rows it names, the running rows, its phase and the ledger overview (the whole
   document for a `plan` task) and the ledger's claim gate verdict for it (see
   [What an admission reads](hives.md#what-an-admission-reads)). A stale offer is terminated: the task is gone,
   claimed, no longer open, on a different generation or lane, or held.
4. **Claim and launch.** The spoke records its claim in the hive buckets and launches the agent. It publishes
   `execution.started` with the claim, the task generation, the hive and the pane, then acknowledges the offer.
5. **Lease.** The claim has no timer of its own. It holds for as long as the hive's presence keeps beating. When the
   hive has not beaten for 150 seconds, the hub treats it as lost and ends the claim.
6. **Redelivery.**
   - An offer that is not acknowledged within 30 seconds comes back, up to 5 deliveries.
   - An offer a hive may not take, pinned to another hive or needing a capability it lacks, goes back to the queue
     after 5 seconds without spending a delivery.
   - A claim conflict, or another live hive holding the claim, sends the offer back for later.
   - A launch that fails after the hub admitted the offer gives the admission back with `reopen`, so the task
     returns to `open` and is offered again; see [When a launch fails](hives.md#when-a-launch-fails).
   - After the last delivery the spoke writes a `dead_lettered` event to `AGENTIHOOKS-DEAD` and reopens the task.
7. **Exit.** When the agent ends, `execution.exited` reaches the hub's `lifecycle` reactor. Only for the claim and
   generation it started, it releases the slot and the claim, then settles the task: `done`, or back to `open` with no
   claimant. A finished agent stays at its prompt and never exits on its own, so the tick's reap step sends its hive
   an execution stop with reason `ended`, and the hive reaps the agent and publishes the exit; see
   [Stopping an agent whose work ended](hives.md#stopping-an-agent-whose-work-ended). An agent whose pane died with
   its work unfinished is first reopened in its own seat and conversation by its hive, up to three times, before its
   task reopens; see [Resuming a dead agent the hub started](hives.md#resuming-a-dead-agent-the-hub-started).
8. **Reopen.** A reopen clears the claimant, which raises the claim generation. The next offer and claim therefore
   carry new ids, and nothing from the old generation can block them.

When a hive disappears its agents end as if they had exited; see
[Pulling work from the hub](hives.md#pulling-work-from-the-hub).

### What the tick still does

For an `events` swarm the tick spawns no lane agent, reaps no lane agent through its own runtime and collects no
acknowledgement: those moved to the hub and the hives. Its reap step still judges every agent the hub admitted. It
sends the execution stop to the hive of an agent whose work ended, and the hive reaps the agent's session (see
[Stopping an agent whose work ended](hives.md#stopping-an-agent-whose-work-ended)). An agent whose work has not
ended and whose pane is live goes through the same idle and revoked seat watch as any other agent. A retirement
from that watch, or from the `verify` step's binding mismatch check, refunds the agent's claim life and sends its
hive the execution stop with the retirement reason (see
[Retiring a hub admitted agent](hives.md#retiring-a-hub-admitted-agent)). The tick still
runs master failover and recovery, the orphan pass that reopens a claimed task whose claimant has no agent record
and no claim, pane evidence, exits, verification, the dispatcher, master
scaling and the promotion and release watches. Master agents are reaped by the tick.

The hub offers eng, ci, review and plan tasks, and the spoke code is the same for every lane. With
`AGENTIHOOKS_DEPLOYMENT=distributed`, a workstation runs the master lane spoke and the eng, ci, review and plan spokes with
`agentihooks swarm spoke`, and every worker hive runs the lane spokes it does not exclude inside
`agentihooks hive run`. The master spoke launches only master offers that carry an execution identity; a lane spoke
launches what the hub admitted (see [Pulling work from the hub](hives.md#pulling-work-from-the-hub)).

## Agent names

Run `agentihooks swarm rename` to rename every live registered swarm's agents and spaces, or
`agentihooks swarm <id> rename` for one swarm. Running it again makes no changes. Running sessions retain
their launch names; durable aliases keep inbox delivery, crew ownership, terminate selection, waits and
heartbeats working under either name. Herdr uses dashes where canonical names use an at sign, as approved
by the operator. For each swarm with agents, a rename takes the swarm's tick lock for up to ten minutes, so no tick
runs beside it, and fails for a swarm whose tick is running or that another hive controls. A rename killed mid run on
the same machine does not hold up the next tick (see
[Tick lock holder record](#tick-lock-holder-record)).

Every swarm agent is named `<type>@<code>-<number>`: `master@a1b2c3-0001`, `engineer@a1b2c3-0002`,
`ci@a1b2c3-0001`, `reviewer@a1b2c3-0001`. The types are `master`, `engineer`, `ci`, `planner`, `dispatcher`,
`reviewer` and `expert`. A reviewer name maps to the `review` lane and its numbered seats, such as
`review-2@<slug>`; see [Review lane](../reference/swarm-review-lane.md#names-and-seats). The code is six lowercase
hex characters minted once when the swarm is created, kept on the swarm record and in a global registry that maps
it to its swarm, ledger and repo; a code another swarm holds is minted again. A swarm created before this scheme
gets its code at its next tick. The number has four digits and counts each type on its own within the swarm, never
reused, so a successor master takes the next master number. A removed swarm's code stays taken; created again, the
swarm gets a new one.

That name is the Claude or Codex session name, the inbox address, the ledger crew name, the `status` row and the
`terminate-agent` target ([one Codex conversation can be stood down alone](../reference/cli-commands.md#stand-down-one-codex-conversation)).
herdr refuses an at sign in agent names, so the herdr agent name carries a dash in its place (`engineer-a1b2c3-0002`). An inbox item left for a retired engineer or ci agent moves to its
seat when its task goes on, else it is withdrawn and its sender told; a master's passes to its successor. `scripts/swarm/naming.py` is the only code that builds or parses an
agent name, and a test walks `scripts/` and `hooks/` to keep it so.

## The master

For Codex executions using `app_server`, herdr is a viewer of the managed
thread. Closing it leaves the execution running. A push master handles inbox
work and ends its turn when idle; it does not run `wait --inbox`. A swarm made
with `swarm create` uses `app_server` unless it sets `codex-inbox-transport=legacy`.
See [Managed Codex terminals](../reference/codex-managed-terminal.md) for
reopening the same thread and handoff behavior, and
[Codex inbox transport](../reference/codex-inbox-transport.md) for the setting,
the canary order and rollback. The Claude inbox channel, the Codex push pump and
broadcast topics are separate paths; that page tells them apart.

Every swarm that is not stopped keeps at least one master, named `master@<code>-<n>`, and adds more as it grows
(see [Master pool](#master-pool)). The tick spawns it when the
swarm starts and recovers it when its execution ends (closing a managed Codex viewer alone leaves it running); it is never nudged or retired for being idle, and it
does not count against the `eng` and `ci` caps. A stopping swarm keeps its master until the last worker leaves.

Its opening prompt makes it join the ledger as orchestrator, with operator writes reaching it as inbox messages
through the recorded transport (a managed Codex master receives them in its live thread), answer every operator chat
message on the page and in its herdr pane, keep phases, follow ups, time left and status comments current, turn
operator requests into tasks with full specs, rewrite task descriptions, set caps, pause or stop the swarm,
talk to agents, and check merged UI work in a real browser, closing the shared browser after.

The master learns what agents do without watching for it: the tick sends it an inbox item for each agent
follow up, question, blocked task and done task, each phase it reopens, and each new health finding
(see [The tick](#the-tick)), and the wake ladder carries every item to it asleep or awake. The phases it ticks are told
together: one information item goes out on the first tick ten minutes after the first of them closed, with their count
and at most ten names. A phase under an operator order or with more than one task is always named, a phase made only to
plan one thin task is not told, and a phase reopened before the item goes out is left out of it.

The master recycles like any agent: at `AGENTIHOOKS_COMPACT_LIMIT` it writes a handoff document and runs
`agentihooks swarm <id> handoff <doc>`. The next tick retires it and spawns the next master with the document,
so one master is always online. A master busy with no tool call past the stall threshold is recycled the same
way without its own document: see [Stalled master recycle](#stalled-master-recycle). `issue`, `pr`, `done` and
`block` refuse the master; `merge queue` refuses it unless a route in
[How the master queues a pull request](#how-the-master-queues-a-pull-request) admits it. The swarm panel on the ledger
page shows the master as the first card.

Before the tick retires a live master that reported its hook, for any reason (a live binding mismatch, a failed
launch check, the idle limit or a stopping swarm), it sends that master an inbox item asking for a Handoff v2 and
waits up to `AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES` (default 5; 0 retires at once). A master that hands off is
retired and its successor starts from the document; one that does not is retired at the deadline. A record field
the tick never held (an empty harness, profile, model, effort or account) is not compared with the live process:
`swarm status` flags it as a live binding finding, and it never retires the agent.

### How the master queues a pull request

The master claims no task, so `agentihooks swarm <id> merge queue URL` refuses its seat by default:

```text
swarm: master@<code>-<n> is the swarm master; the master works no task
```

Sub agents the master launches in its own session carry the master's name in `AGENTIHOOKS_AGENT_NAME` and get the
same answer. A plain GitHub enqueue mutation from any swarm session is refused by the prod lockdown guard with
`BLOCKED [raw enqueuePullRequest in a swarm]`, so every swarm queue entry goes through the command and lands in the
[queue journal](../reference/delivery-tiers.md#the-queue-journal).

`merge queue` admits the master seat through three routes, tried in this order. The first that matches decides:

| Route | Admits the master when | Journal `route` and `task` |
|---|---|---|
| Hotfix window | The operator typed `allow-master-coding` in the master pane, outside a pasted block, and has not typed `deny-master-coding` or `disallow-master-coding` since, in the same session | neither field |
| `spawn stall` | A [spawn stall finding](#spawn-stall-findings) is open, and a task naming the pull request is `urgent`, not done, and inside the open focus or no focus has open work | `spawn stall` and the first such task |
| `focused urgent` | An `urgent`, not done task naming the pull request sits inside the open focus, or no focus has open work; the head branch does not matter | `focused urgent` and the first such task |

A task names a pull request through its `pr_url`, a split half or a pull scope. The hotfix window reads no task and no
head branch: while it is open the master may queue any pull request into `dev` that passes the queue checks listed
below. A route only queues: the master
still claims no task, `issue`, `pr`, `done` and `block` still refuse it, and `merge dequeue` refuses the master on
every route. `merge state` answers any caller.

Every route skips the checks a worker passes for its claimed task: the controller outcome check (`distributed final
mutations require the controller outcome path`), the check that the task names the pull request or the worker's own
branch opened it, and the `intent` gate at queue (`set intent-gate`, see [Commands](#commands)). Every other `queue`
check still runs: the pull request must target `dev`, its required checks must have passed on the current head, a head
whose last merge group run failed needs a new commit, and a staged pair needs its proof.

The routes are for a repository that takes pull requests; in agentihooks and agentihooks-bundle a master's sub agent
pushes its green branch straight to `dev`. Once the required checks pass, `queue` prints the pull request state as JSON
with `"queued": true` and appends a journal record carrying the route and the task to `merge-queue-events.jsonl` under
`$AGENTIHOOKS_HOME` (default `~/.agentihooks`) on the machine that ran the command. List the master's routed queues
there:

```bash
jq -c 'select(.action == "queue" and .route != null) | {at, agent, pull, route, task}' \
  ~/.agentihooks/merge-queue-events.jsonl
```

```text
{"at":"<UTC time>","agent":"master@<code>-<n>","pull":"<url>","route":"focused urgent","task":"<task>"}
```

#### Troubleshooting a master queue refusal

| Answer | Cause and check |
|---|---|
| `swarm: master@<code>-<n> is the swarm master; the master works no task` | No route matched. A task must name the pull request, have rank `urgent` and not be `done`, and sit inside the open focus when one has open work. |
| `swarm: pull request <url> is closed, not open` | A route matched and GitHub reports the pull request closed or merged. A merged pull request needs no queue. |
| `swarm: GitHub does not confirm pull request <url>: <error>` | The branch read failed. Retry once the GitHub API answers. |
| `swarm: required checks on the current pull request head must pass before queueing` | The route matched and a required check has not passed on the current head. Queue again once it passes; a `; failed: <check names>` suffix names the failed checks to fix first. |
| `swarm: the repository's own gate Gate — Required must be green on the current pull request head before merging; <why>` | The branch rules name no required check and the repository declares its own gate, which is not green on the current head. The end of the line says why: the failed checks, a gate still running or not reported, a gate that ended without passing, or checks that could not be read. Queue again once the gate is green. |
| `swarm: head <sha> failed its last merge group run (...); push a new commit before queueing again` | Push a fix from the sub agent's worktree, then queue the new head. |

### Master retire request

The handoff ask and its deadline live in one retire request per master, a field named after the master in the
swarm's Redis hash `<root>:swarm:<slug>:master-retire-requests` (`<root>` is `AGENTIHOOKS_SWARM_KEY_PREFIX`,
default `agentihooks`). Each field holds:

| Field | Value |
|---|---|
| `at` | When the tick sent the ask, in epoch milliseconds; the deadline is `at` plus `AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES` |
| `reason` | Why the tick retires the master, such as `its launch check failed on model` or `the swarm is stopping` |
| `item` | The id of the ask item, sent from `swarm` to the master with ref `master-retire-handoff:<at>`; each ask has its own ref, so the master's seen marks never close a later ask as already shown. The ask stays at the master's own seat while a live slave sits beside it, unlike the swarm's other items for a master seat, because only that master can write its handoff |
| `world` | The inbox the ask was written to: the hive member whose keys hold the master's inbox, or empty for the controller's own inbox |

Every tick that would retire the master reads its request:

| State | Tick action | Journal line |
|---|---|---|
| No request, master live and reported | Sends the ask, writes the request, keeps the master | `asked <name> for a handoff before retiring it: <reason>` |
| Request younger than the wait | Keeps the master | `waiting on <name>'s handoff before retiring it: <reason>` |
| Request at or past the wait | Forgets the request and retires the master | The retire line of the path that asked, such as `retired <name> after its launch check failed on <fields>` |
| Master not live, `finished`, `starting`, not a master, or a wait of 0 | Forgets any request and retires at once | The retire line of that path |

Forgetting a request, whether at the deadline, after a handoff, when a stalled master resumes or when the tick drops
the agent, runs in this order:

1. Delete the request field. From here on `reason` reads empty and the master counts as no longer held.
2. Open the inbox named by `world`. A request written before the field existed has none and uses the tick's own
   inbox.
3. Read the ask and, when it is still open, close it `done` from `swarm` with the reason the work moved, by default
   `the master handed off or was retired`.

The ask is a best effort close. When it is missing (the inbox store answers `no message <id>`), already closed, or
refused for any other inbox error, the request still counts as forgotten and the tick goes on with the pass. A close
that loses a race with another writer (`Contended`) is retried up to three times; after the third loss the ask stays
open and the request is gone all the same, because keeping it would hold the seat for an agent the tick has already
dropped.

This keeps the tick alive on the failed launch path: a master whose launch check fails is asked for a handoff, and at
the deadline the tick forgets the request and retires it even when the ask item no longer exists. Before this, a
missing ask raised `InboxError: no message <id>` out of the failed launch step and the whole controller process exited,
on 20 October restarting the Anton swarm controller container once. Regression tests:
`test_a_failed_launch_retires_a_master_whose_ask_item_is_gone`,
`test_forget_counts_a_missing_ask_item_as_already_forgotten`, `test_a_contended_close_still_clears_the_request`,
`test_a_lost_close_race_is_retried_until_the_ask_is_closed` and
`test_a_close_that_keeps_losing_gives_up_after_its_attempts`.

Check a held master and its ask:

```bash
# The retire request: at, reason, item and world
agentihooks swarm-key agentihooks:swarm:<slug>:master-retire-requests 'master@<code>-<n>'

# The ask item and its state, from the master's inbox
agentihooks msg inbox --of 'master@<code>-<n>'

# Retire at once without asking, for one tick run
AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES=0 agentihooks swarm <slug> tick
```

| Symptom | Cause | Fix |
|---|---|---|
| A retired master's inbox still lists a pending `master-retire-handoff:<at>` ask | Three close attempts lost a race with another writer | None needed: the request is gone and the master is no longer held; only the ask item remains in the inbox |
| The controller exits with `InboxError: no message <id>` while retiring a master | A release older than this behaviour | Upgrade; the tick then counts a missing ask as already forgotten |
| A master stays held past the wait | No tick that would retire it has run since the deadline; a held master keeps its first request and its `at` until it is forgotten | Read `at` and `reason` in the request; the next such tick past `at` plus the wait retires it |

### Stalled master recycle

Each tick checks the live master of a running swarm. A master whose pane reads `working` while it has made no tool
call for `AGENTIHOOKS_HEALTH_STALLED_MINUTES` (default **10**) is stalled: the tick sends it an inbox item asking for
a Handoff v2, waits up to `AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES` (default 5), then recycles it in its seat with a
recovery handoff and the reason `busy with no tool call for <n> minutes`. When the stall ends before the deadline (the
master makes a tool call, its pane leaves `working` or it declares a wait), the request is withdrawn with `the master
resumed work`. A stalled master of a proof swarm whose parent task is blocked stops the proof swarm instead.

The quiet time counts from the master's last finished tool call, or from its session start when that is later.
The check does not count while:

| Condition | Why |
|---|---|
| The pane is not `working` | An idle master is waiting for input, not stalled. |
| The master declared a wait | `swarm <slug> wait` names what it waits on. |
| It started under six minutes ago | Startup grace. |
| It has no recorded tool call, or none has finished since the last one began | It is inside a tool call. |
| A tool call is still open | A long command or a subagent's `Agent` call is running. |

The PreToolUse hook records each call as open under its tool use id, and the hook that ends a call closes it and
writes the finished time. A call denied by an early PreToolUse guard, before the call is recorded, only gets its
finished time. Three events end a call:

| Event | What happened to the call |
|---|---|
| `PostToolUse` | It ran and succeeded. |
| `PostToolUseFailure` | It ran and failed. |
| A PreToolUse hook block | A guard or gate denied it, so it never ran and no post tool event follows. The hook closes it before it returns the block. |

A failed or denied call therefore ends the call for the stall check exactly like a successful one, and a master that
stalls right after one is recycled on time. Before
[pull request 7569](https://github.com/the-cloud-clockwork/agentihooks/pull/7569), a call denied by the PreToolUse
hook stayed open, so a master that stalled right after one read as mid tool and was never recycled. Only a hook
block ends the call there: an error inside the hook itself leaves it open. A call refused at the permission prompt
carries no tool use id; the session's turn end, an unblocked Stop, clears every open call it left.

The records live under `$AGENTIHOOKS_HOME/swarm-activity/<slug>/` (default `~/.agentihooks/swarm-activity`):
`<name>.last` holds the time the last call began, `<name>.done` the time the last call ended, and `<name>.open/` one
entry per call still running. To see why a master is or is not counted as stalled:

```bash
A=~/.agentihooks/swarm-activity/<slug>
cat "$A/master@<code>-<n>.last" "$A/master@<code>-<n>.done"   # millisecond timestamps
ls "$A/master@<code>-<n>.open"                                # empty: no call in flight
agentihooks swarm <slug> status --json                        # the stalled finding and its minutes
```

An entry left in `.open/` while the master sits stalled names the call that never ended; compare it with the
master's last tool call before raising a finding. Change the threshold through the environment of the process that
runs the tick, as described in [Configure the threshold](#configure-the-threshold). The same variable sets the
`stalled` health finding, which counts from the last call start and ignores open calls, so a master inside a long
call can show the finding while the recycle does not fire.

### A live master whose pane is gone

When only the launcher of a master dies, its pane closes and the master process runs on outside it. The live names
list every running agent process that carries a name and never ask for its pane, so nothing else finds that seat
empty. The reap step of each tick asks herdr for the pane of every live master of its own host. A master is held as
gone once herdr has said for `AGENTIHOOKS_MASTER_DOWN_MINUTES` (default 5) that the pane on its record does not exist,
while its process was started in that pane on this herdr server and no other pane shows its name. The tick then ends
the process left over, prints `ended <name>: its process ran on after its pane was gone`, and resumes the master in its
own conversation and seat, as it does for one whose process died.

| Case | What happens |
|---|---|
| The pane is found again, or herdr does not answer | The minutes start again at the next pass that finds it gone. |
| The master is inside a tool call or a declared wait, or the operator talks to it | It is ended at the first pass after that is over. |
| The master is starting or has no pane on its record | This rule does not judge it. |
| Another starter holds the master launch lock | Nothing is ended; the next pass tries again. |
| A process of that name still runs after the end | The seat keeps its master and nothing starts beside it; the next pass tries again. |

A master placed on another hive gets the same minutes. The tick reads from the report of that hive that its process
runs and its pane is gone. Once the minutes are over it sends the hive a resume order and prints
`ordered <name> resumed on its hive: its process ran on after its pane was gone`. That hive then judges the master by
the table above, open tool calls and pane included, ends the process left over and reopens the conversation in the
seat. A hive that does not answer ends nobody, and the seat stays taken while the order is open. When something holds
the master, the hive refuses and is asked again about every two minutes. When it fails for another reason the tick
prints `could not resume <name> on its hive, retrying next tick: <reason>`.

### One seat, one session

Every path of the tick that starts a master takes the swarm's master launch lock first, as `master up` does, and then
reads again whether the seat still needs one:

- Resuming a dead master holds the lock until its session is recorded.
- Filling a numbered master seat, by the tick or by a revive of that seat, holds it until the seat is recorded, so the
  launch that follows never holds up the front door.

While another start holds the lock, the path starts nothing and prints
`the master launch lock of swarm <id> is held by <starter>, so no second master starts`; the next pass tries again.
When the other start took the numbered seat, the fill prints
`master launch skipped in seat master-2@<id>: another start holds the seat`. The lock of a starter that died ends by
itself after five minutes.

### Adopting a live master with no agent record

A master pane can keep running after its agent record is gone, for example when the record was dropped while the
process lived on. Master recovery binds such a pane back into the master seat. It runs on every tick, after the pane
sweep, execution reconciliation and master failover, and again before every forced master launch, so a live master is
adopted before a new one is started.

Recovery does nothing while any lead master record that is not finished names a live process. Otherwise its
candidates are live processes with no master record in the swarm that are either the master seat's current occupant,
named as a master of this swarm (`master@<code>-<n>`), or named with the prefix `<id>-master-`. It takes the seat occupant when it
is a candidate, else the first candidate by name.

| Seat's current execution | Record written for the live master |
|---|---|
| Names the chosen master | That execution: its execution id, generation and start time are kept. |
| Names another master, or the seat has none | A fresh record with no execution id, started at the tick time. The other master's execution row is left unchanged. |

The live pane's placement (pane, harness, account, model, profile) is copied onto that record and it is marked
working. Lead master records whose process is gone are dropped, the seat is occupied by the adopted name when it held
another name or none, and the tick returns the action `adopted live master <name>`, which the tick journal prints as `<id>: adopted live master <name>`.

Before pull request [5335](https://github.com/the-cloud-clockwork/agentihooks/pull/5335), recovery always wrote a fresh
record with the tick time. When the registry already held an execution for that name, it compared the start time and
execution id with the seat's execution, refused the write with `stale or changed execution identity` and counted an
identity conflict, so the master was never adopted and the seat stayed empty.

The registry identity check itself is unchanged. Any later write that changes an immutable field of the adopted
execution (execution id, generation, name, lane, task, seat, start time, runtime backend, transport) is still refused
with the same message and counted. A live master never takes over another master's execution.

To check adoption on a swarm, read the tick journal and the seat's current execution. The second command prints the
swarm's identity conflict count and the master seat's execution name, id, generation and start time; run it with the
Python environment agentihooks is installed in, from its checkout:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1 day" --until now --no-pager \
  | grep -E "adopted live master|stale or changed execution identity"
python -c '
from scripts.swarm.store import connect
s, slug = connect(), "my-swarm"
print(s.execution_identity_conflicts_total(slug))
m = s.execution_occupants(slug).get(f"master@{slug}")
print(m and (m.name, m.execution_id, m.generation, m.started_at))'
```

| Symptom | Check |
|---|---|
| A master pane is live but the seat has no master record and no `adopted live master` line appears | Read the `scripts.swarm.tick._recover_master` step records in the journal. An `outcome` of `error` with `scripts.swarm.store.SwarmError` means a registry refusal; a `success` with no adoption means the pane's name is not a candidate. |
| The identity conflict count rises on every tick | Another writer is changing an immutable field. The journal line next to the count names the step, such as `outage resume for <agent> refused: stale or changed execution identity`. |
| The adopted master has a fresh start time | The seat's current execution named another master, so the live one got a fresh record. This is expected. |

### Interactive masters and Remote Control

Every Claude master, the front door and each backend seat, runs on a stored claude ai login, at launch, resume and
handoff. It never runs on a pool token or the API, and no setting turns this off; with no usable login it is refused or
waits. Workers run on token and API slots, and stop on the account of a live master at 70% of the week left; see
[reserved headroom](load-balancing.md#master-accounts-and-reserved-headroom). A master on an interactive login has no
token to probe; its quota reading comes from its own sessions, as described under
[Quota readings for an interactive master account](load-balancing.md#quota-readings-for-an-interactive-master-account).

All masters of a hive share its current login slot. They keep it until 98% of its week is used, or
`AGENTIHOOKS_HANDOFF_WEEK_PCT` when that is lower, or until the primary login is down to its reserve. The quota policy
then hands each seat off, and the successor takes the next numbered slot with room.

For the Claude masters to start and to appear in the Claude app, the operator signs in from their own terminal:

```bash
agentihooks claude login --master
```

The login is always on for every swarm on the machine. Each Claude master forces the `claudeai` login and
receives `--remote-control "master <n> · <id>"` with its own seat number, 1 for the front door. Workers receive
neither. A slave of a Claude master uses the login of its master, or waits. A login that is expired, drained or held is
passed over for the next one, and the launch is refused when none is left. See
[Master claude ai login](../reference/account-login.md#master-claude-ai-login)
for isolation, ownership and recovery.

Remote Control connects to the same running local conversation from
[claude.ai/code](https://claude.ai/code) or the Claude mobile app. Sign in on
the device with the same account and organization as the master. The local
Claude process must remain running and have network access. According to the
[Claude Code Remote Control requirements](https://code.claude.com/docs/en/remote-control#requirements):

- A Pro, Max, Team or Enterprise subscription and a native claude.ai login are
  required. Team and Enterprise also need the organization owner to enable
  Remote Control. A routed setup token or API key does not supply this login.
- Bedrock, Google Cloud and Foundry routes, a custom `ANTHROPIC_BASE_URL`, and
  enterprise Claude apps gateways block Remote Control.
- `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` or `DISABLE_GROWTHBOOK` blocks it.
  Organizations requiring Trusted Devices also require device enrollment and
  a recent sign-in. Consult the upstream requirements for version restrictions
  when telemetry is disabled.
- The launch directory must be trusted. AgentiHooks normally establishes
  trust before launch; an untrusted noninteractive launch cannot answer the
  native trust prompt.

Inspect `agentihooks swarm <id> status` and the ledger master card for the
recorded launch decision:

| Status or finding | Meaning |
|---|---|
| `Remote Control: on (master <n> · <id>), phone access available` | The launch requested Remote Control with this session name; verify the session in the Claude app before relying on phone access. |
| `Remote Control: on (expert <n> · expert-<lineage> · <id>), phone access available` | The same for an agent whose class has Remote Control on and a login slot: its kind and number, its seat, then the swarm. |
| `Remote Control: off (flag), phone access unavailable` | The agent did not launch on the claude ai login route. |
| `Remote Control: off (gateway), phone access unavailable` | The recorded route of the master is not its claude ai login. |
| `master-fallback-auth/<seat>` | The record of the front door names another route than its claude ai login: phone access is lost. Hand the seat off; the successor starts on a stored login, which removes this finding. |
| `master-rc/<seat>` | A Remote Control failure notification was recorded since this master started: phone access is lost even if the launch decision was on. A `Remote Control back on` notification clears the recorded failure. |

Codex masters have no Claude Remote Control decision. These findings report
lost access; they do not stop the master or change its authentication.

#### Which login a master starts on

| Seat | Starts on |
|---|---|
| Any Claude master, whatever route its task orders | A stored claude ai login: the hive's current slot, else the next numbered one with room |
| Slave of a Claude master | The login of its master; it waits while that login is spent or not stored |
| Codex master and its slave | A Codex account; see [the harness of the master lane](hives.md#the-harness-of-the-master-lane) |

A login is valid when `claude auth status --text` exits zero and prints `Login method: Claude account`. The check runs
at every master launch, without `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY`,
`ANTHROPIC_BASE_URL`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`, `DISABLE_GROWTHBOOK`, any `AH_CC_TOKEN_<slug>` and
any `CLAUDE_CODE_USE_*` variable. A login that fails it is passed over and the current slot stays; when it reads
expired, the front door gets an inbox message that names the slot to sign in again.

With no usable login a launch on the machine refuses and prints the reason. On hives the master waits, and the wait
names each login that is at the master floor; see [Backend master seats](hives.md#backend-master-seats). Only the front
door also starts on a hive that has no login stored, because that start signs one in.

A running master never changes credentials. The next handoff or recycle reads the logins again. To give the masters a
login:

```bash
agentihooks claude login --master --list   # each stored login, its holder and its usage
agentihooks claude login --master          # sign in the first empty slot
agentihooks swarm <id> status              # the master starts at the next tick
```

See [Master claude ai login](../reference/account-login.md#master-claude-ai-login).

### Master outage and promotion

The slave of a down master seat brings its master back first: the slave seats step sends it one urgent wake item
that names `agentihooks swarm <id> master revive`, and revives the seat itself two minutes later. A revive asked
while a tick pass still holds the tick lock is kept and served by the next pass, which the controller starts at
once; the machine tick serves it within its minute. The revive, like the respawn of the night watch, starts the next
front door master through the detached launch of the tick master step and answers with `started detached master
launch`: the launch outlives the pass or command that asked for it, gives the master launch lock back when it ends and
writes the whole record. A seat is down when its master left it, and also when its master
was killed in it: a working master past its start deadline (two minutes, or the launch budget it carries) whose
session no longer runs on this host, or that the report of its own hive leaves out. A hive that sends no report
never makes a master down.

When a swarm has had no live master (none whose hook reported) for `AGENTIHOOKS_MASTER_DOWN_MINUTES` (default 5),
the tick forces a master launch through its own master launch path, even after the startup retry gave up, and
forces another every window while the outage lasts. When the forced launch fails, or its master reports no hook
within two minutes, the tick promotes the oldest live engineer. The promoted engineer gets a generated inbox prompt
naming what failed; it stays on its task and seat but does not act as master: it answers no chat as master, writes
no tasks and does not steer the swarm. Its only purpose, in order: bring the master back as soon as possible, fix
the outage causes in code pushed straight to `dev`, never as follow ups, brought to this machine at once with
`agentihooks deps sync`, and throughout tell the swarm and
the operator what failed and what it is doing. If it dies, the next live engineer is promoted. When a real master
binds, or the swarm stops, the tick ends the promotion and tells the engineer to return to its task. Every
promotion, prompt and hand back is a tick journal line and an event on the seat history of the master seat and the
engineer's seat. `swarm status` prints a `promoted` line, `status --json` carries `promotion` and a `promoted` flag
per agent, and the ledger page marks the agent row promoted.

The steps that manage masters and slaves tell first and mark as told after. A pass stopped between the two tells again
on the next pass: the word that no master answers, the notices and the hand back of a promotion, the word that a master
is back, the post of a new master count and the wake item of a slave. A notice the ledger did not take is sent again
on the next pass, and the step goes on. A revive that was asked for is dropped only once it was served; while the
respawn budget of its seat is spent it waits, at most 30 minutes.

#### Critical mode after thirty minutes with no master

The master fallback service (`agentihooks-master-fallback.service`, `python -m scripts.swarm.master_fallback`) runs a
pass every minute on the master hive, outside the tick, so no tick step or placement refusal can stop it. Each pass
first watches every swarm in `AGENTIHOOKS_MASTER_FALLBACK_SWARMS`, each in its own try, and only then runs the twenty
minute start, which leaves a critical swarm alone. A running swarm whose front door seat has no bound master, meaning a
live master on `master@<id>` that is working, or still starting with its own hooks beating since its launch, for
`AGENTIHOOKS_MASTER_CRITICAL_MINUTES` (default 30) is critical:

- The swarm's `master-critical` Redis record holds when the seat lost its master, when it turned critical and the last
  ten forced starts. `swarm status` shows a `master critical` finding and `status --json` carries the record as
  `master_critical`; the ledger page's swarm health panel lists the finding from the status each tick pass publishes.
- The ledger's front door `seat` alert delivers the critical notice through the inbox on entry. The ledger keeps
  one open alert per source, so from the pass after a failed start an open seat alert that
  says something else is closed and one naming the failure reason raised; a repeat of the same reason leaves that
  alert open as it is.
- The pass forces `agentihooks swarm <id> master up --replace` in a detached runner, through the pass's own
  interpreter (`python -m scripts.install`) with `~/.local/bin` and the interpreter's folder ahead of the systemd
  PATH. That command line start path never consults the controller's master placement refusal. It forces one start
  per five minutes, and none while a front door master launched inside its start deadline may still bind.
- The runner records each start's outcome with its time and exit status: started, or failed with the command's last
  output line or launch error; a runner that cannot start fails its start in the same pass. A failed start, or one
  whose master has not bound by the next retry, puts that reason on the next seat alert. The pass and
  the runner read and write the record under one Redis lock per swarm, and a late runner never overwrites an outcome
  the pass already recorded. No ledger call runs under that lock: the pass reads the ledger before taking it and
  writes the seat alerts, read from the ledger's alerts alone, after releasing it. A runner whose record Redis or the
  lock refuses prints the refusal, and the pass fails that start at its next retry.
- Every pass stamps the swarm's watch beat and drops the beat of every swarm it no longer watches; `swarm status` shows
  a `master watch` finding when the last pass failed or is five minutes old, so a stopped watchdog is visible too.

A master binding the front door seat ends critical mode: the record and finding go away
and the open seat alerts close. A swarm that is not running (stopped, stopping, paused or
drained), or one sleeping with no work, leaves critical mode and is never forced. A swarm whose master retired has its
ledger tasks read, so new work since the retirement keeps it awake, and a ledger it cannot read leaves it awake.

```bash
journalctl --user -u agentihooks-master-fallback.service --since "1 hour ago" | grep -E "critical|forced master up"
agentihooks swarm <id> status --json | jq .master_critical
```

#### A silent master loses its seat before another starts

A start that places a new front door master, forced by the master fallback or run by the operator, first takes the seat
from every master that holds it and is not live. It does so under the swarm's master launch lock, after every refusal
of the launch, so a refused start fences nobody:

- The old master's name goes into the swarm's `superseded-masters` Redis hash and its record is finished, also when the
  tick already dropped the record. A master that handed off its seat is passed over.
- When the heartbeat of the old master's hive has stopped, the hive gets an order to end that session before it takes
  work again. A live hive gets none, because it already reports that the session is gone.
- When that host comes back, the replaced master's ledger writes, its inbox reads, answers and sends, and every
  `agentihooks swarm` command it runs are refused. Its next tool call is denied, sub agents and terminals included, and
  the refusal tells it to end its session.

A master is silent only when no live hive reports it and its own hooks have not beat for the whole window. The twenty
minute start and the critical start both count from the later of the two, so a slow master that still reports keeps its
seat. `agentihooks swarm <id> master up --last` from another terminal brings a replaced master back and lifts its mark.
`AGENTIHOOKS_MASTER_FENCE=off` turns the refusals off. A Redis that cannot be read lets a tool call or a ledger write
through.

#### Orphan executions on a seat

Every seat has one current execution in the swarm's execution registry. A new launch on a seat names the
execution it replaces, and the registry refuses it with `replacement does not match the current execution` when
that differs from the current one. An execution whose agent record is gone but which was never marked ended stays
the seat's current execution. On a master seat this showed as forced launches that never bound: refused first
with `replacement does not match the current execution`, then as
`master launch refused: startup pending for <name>` in the tick journal.

In the observe group of each pass of [the tick](#the-tick), the execution reconcile step ends such an orphan. It ends the current execution of
a seat when all of these hold:

| Condition | Read from |
|---|---|
| Its state is `working`, or `starting` with its start at least the master startup window (two minutes) ago | The execution record |
| The swarm has no agent record under its name | The agent records |
| No live pane carries its name and its hook has not reported | The runtime |
| On a remote hive, a latest report exists and omits the name; with no report the seat is kept | The hive report |
| On a non-local backend, the runtime observes it dead | The runtime |
| On the local machine, the checks above suffice | The runtime |

The ending is atomic: under a Redis watch on the executions and agent records it requires the seat's current
record to equal the one the reconcile read, repeats the state and window check, and writes that record with state
`ended`. When the record changed, an agent record appeared, or a write raced it, the tick leaves the execution
alone and tries again on the next tick. A `starting` execution inside its startup window, one with a live pane or
a reported hook, and one a remote hive still lists are kept. Each ended orphan is a tick journal line:

```text
ended orphan execution <execution id> for <agent name>
```

With the occupant ended, the next launch on the seat replaces it and the forced master launch binds. The startup
window applies to a `starting` execution on any seat, engineer seats included; inside it the execution is kept. A
`working` orphan is ended with no window. To check a stuck seat:

```bash
# Launch refusals and orphan endings for the master in the last hour
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "1 hour ago" --until now \
  | grep -E "ended orphan execution|startup pending|replacement does not match"
# The master line lists a live master once the seat binds
agentihooks swarm <id> status
```

A refusal that keeps repeating with no `ended orphan execution` line has one of two causes. Either a condition
above still holds (an agent record with that name, a pane or hook report under it, or a remote hive report that
still lists it or no report at all), or the launch is refused for another reason its error names:
`master launch refused: unfinished lead`, `current execution publication is in flight`,
`the controller lease is stale`, `execution history kept changing` (see
[Parallel launches in one process](../swarm-v2/execution-identity.md#parallel-launches-in-one-process)) or
`canonical agent already belongs to another execution seat`. Read the seat history before acting; never end an
execution by writing to Redis by hand.

### Several master seats

`swarm <id> set masters=N` gives a swarm N master seats: `master@<id>` is the lead, the address every single master
swarm already uses, then `master-2@<id>` up to `master-N@<id>`. A swarm with no count has one seat and routes as
before. Every Claude master seat runs on a claude ai login its hive has stored, and several seats share one; see
[Backend master seats](hives.md#backend-master-seats). Code gives every ledger
phase one owning seat and saves the owners per swarm, so a restart reads the same owners. A phase keeps its owner
while its seat exists, except that a seat add or removal rebalances: an added seat takes the busiest seats' last
phases up to an even share, a removed seat's phases go to the seats owning fewest, and every other phase keeps its
owner. Items already delivered stay with the old owner. A tick item, priority, pull request notice or task health
finding about a phase or a task in it reaches the live master owning that phase; any other item, and one whose owner
seat has no live master, reaches the lead. Every operator write that no task claimant takes reaches the lead, the
front door, whatever phase or hive it is about, and so does page chat naming a backend master; only a sync order and
the `@swarm` information copy reach every live agent. The lead hands work to backend masters over the masters
channel. While the lead seat is empty the lowest numbered live master answers.

#### A new master beside a starting front door

`master up --new`, and the new master offered when `master up` cannot resume the last one, never seat a master
beyond the master seat count while the front door master is still coming up. The front door is coming up when a
master record holding the lead seat (`master@<id>`, or no seat recorded) is in state `starting` or `suspect`, live
or not. The launcher then takes the lowest free master seat, `master-2@<id>` and up; a seat is held by any agent
record on it that is not `finished`, or a `finished` one whose session still runs. When that seat number is above
the count from `set masters=N` (default 1), nothing starts and the command exits non zero with:

```text
the front door master <name> is starting and every master seat is held (master seat count 1), so no other master starts; the tick binds or replaces it, or run master up --replace to retire it first
```

When the free seat is within the count, the new master takes it beside the starting front door, as for a live
front door. A front door that is live and past `starting` and `suspect` does not apply the count: the new master
takes the next free seat beside it. `--replace` skips the check: it retires a live front door first and the new
master takes `master@<id>`. With the default count of 1, a second master started while the front door comes up
would hold a backend seat that owns no phase.

```bash
# Who holds each master seat and in what state
agentihooks swarm <id> status
# Wait for the tick to bind or replace the starting front door, or raise the count for a second master
agentihooks swarm <id> set masters=2
agentihooks swarm <id> master up --new
# Or retire the front door and start a fresh one on master@<id>
agentihooks swarm <id> master up --replace
# Or replace it in the forced launch mode no quota floor refuses
agentihooks swarm <id> master up --forced
```

`master up --forced` and the night watch front door respawn launch the front door master in the forced mode. The
tick master launch skips the session slot wait and asks placement with the forced task. Hive master selection then
closes no Claude account at a quota floor, and herdr spawn never refuses the master as all full. The claude ai
launch keeps its own floors: with every stored login held, drained or expired a forced start refuses with the reason and
never takes a token.

### Master pool

Masters scale with the swarm so no single master drowns in inbox items. Claude and Codex masters behave
identically: the same seats, pool, channel and duties, and both read the same master role text and swarm-master
skill. Every Claude master runs on a stored claude ai login and gets Remote Control under its seat number. A swarm below one step behaves exactly as a single master swarm.

- **Sizing.** With no `master-per` rule, the wanted count is one plus the unfinished engineer, CI and planner agents
  divided by `masters-step` (default 12), masters not counted: 0 to 11 agents one master, 12 two, 24 three. Every
  master has the same authority; the operator and Priorities stay with the front door.
- **Seats.** Seat names come from code. The front door keeps `master@<id>`; backend masters are `master-2@<id>`,
  `master-3@<id>` and on, launched by the same seat launcher as the first master on either harness. Every master's
  Claude session name, herdr tab and Remote Control session read `master <n> · <id>`, with 1 for the front door, so
  masters of one swarm and of different swarms stay apart in Claude.ai and herdr.
- **Cool off.** A rise launches the next backend seat at once. A fall waits until the wanted count stayed lower for
  ten minutes running, and the cool off restarts whenever the count rises. Then every extra backend master is asked
  to hand off at once and the count falls from the top as they leave; an asked seat below a live higher seat retires
  as soon as it is empty. A retired seat's phases, with their tasks, and its handoff and open inbox items go to the front door
  in the same step, and stay there when the seat is filled again: a refilled seat takes its share only from phases
  no retirement handed over. When a seat count change or a refill moves phases, each counted seat a phase moves
  from or to gets one inbox item naming every phase that moved, once the new owners are saved; the notice is best
  effort and a failed send is not repeated. A retirement tells the front door through its handoff instead. The front
  door never retires by
  scaling.
- **Inbox pool.** With two or more live masters, items for the master seat from agents and the tick wait in one
  pool per swarm, first in first out, and each is claimed by exactly one live master in round robin seat order,
  skipping a master that is gone or being retired by the tick; a backend master asked to hand off by a shrink keeps taking items until it
  leaves. An unconfirmed item goes to the next master with
  the same id. Items from the operator bypass the pool and go to the front door. Master inbox pool below gives
  every rule.
- **Front door.** Only `master@<id>`, or the lowest numbered live master while that seat is empty, faces the
  operator: it receives page chat and every operator write and holds Priorities. A backend master's page chat write is refused
  naming the front door. While a stand in record is open (`agentihooks swarm <id> acting`) the seat it names answers the
  operator instead: every other master's chat write, `master@<id>` included, is refused naming that seat, and every other
  answer to an operator item goes to it with the item, also an answer the old front door queued while it was cut off.
  When the old front door had answered his chat line and the page refuses that answer because the stand in began first,
  his line opens again for the acting seat with its id and text, once; an answer the page already shows stays his answer.
  After the duties went back, a refused answer of the former acting seat opens his line for the front door the same way.
  No master writes to the operator first, whichever seat acts. Codex masters take neither the login nor Remote Control. The operator reaches a backend
  master through its herdr pane, through Remote Control when it runs on Claude, or through the front door.
- **Private channel.** Masters sync with `agentihooks swarm <id> masters-channel say TEXT` and
  `agentihooks swarm <id> masters-channel read`; only master seats send and read, and engineer, CI and planner
  sessions are refused. It carries sync only: an item that arrived without context, or a fact another master holds.
  The front door answers the operator about the backend masters from it.
- **Intent grouping.** `MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS` (on by default; `false` turns it off) runs the classifier. Each
  master keeps its last 15 delivered items; every waiting pool item is compared for intent against each master's
  items in parallel, using only first lines, the first configured API classifier model falling through to the next on a backend failure, one short verdict per master and a cache
  by item id. A match sends the item to that master, so related items reach the same master together. Any
  classifier error, timeout (`MASTER_INBOX_CLASSIFIER_TIMEOUT_S`, default 3 seconds) or low verdict falls back to
  round robin; a classifier fault never holds an item. With the flag off, delivery is plain round robin.
  [Intent grouping](#intent-grouping) gives every rule.

#### Task ownership and master rulings

Each task has one routing owner. A task in a phase uses that phase's owning master seat. A task without a phase
uses the front door: `master@<id>`, or the lowest numbered live master when the lead seat is empty. If a phase's
owner is absent, routing falls back to the front door. Claiming an inbox item from the master pool does not make
that master the task's owner. Every master can still read the ledger and inspect tasks owned by another master.

Ownership is assigned automatically from the phase owners and live seats described in [Several master
seats](#several-master-seats). There is no separate task owner setting. Changing the master count can rebalance
phase ownership; coordinate with the current owner over the masters channel before issuing a conflicting ruling.

The original [task ownership change](https://github.com/the-cloud-clockwork/agentihooks/pull/4586) refused
nonowner task rulings. A later [live master write change](https://github.com/the-cloud-clockwork/agentihooks/pull/5620)
allows any live master seat to make covered ledger writes on another owner's item. The current behavior is:

| Operation by a master | Ownership check |
|---|---|
| `ledger task set`, a task comment, a task answer or a relay onto a task | The owner passes. Another live master also passes; its cross owner write is recorded. A master that is neither the owner nor a live seat is refused with the owner named. Other command permissions still apply. |
| `swarm say` to a task claimant, `msg send` / `msg reply` to that claimant, or an item closed as a hand over to its seat | The owner passes. Any other live master seat also passes; the message is recorded and posted on the masters channel. A slave is judged as its own master. A master without a live seat, one whose seat a successor took and one replaced while it was silent are refused. |
| A message to another master's slave | With at least two live masters, only the paired master passes, and the front door once an item that needs work sat unread at that master past the wake window. |
| Ledger reads | Open to every master. |

Accepted cross owner ledger writes keep routing with the owner. The ledger retains the latest 20 records per item
in `_meta.master_cross_writes`, each with `owner`, `seat`, `by` and `rev`; the row of a message also holds `message`,
the id of the inbox item. Decision announcements on the masters
channel identify the writer and end with `for <owner>` when it differs from the owner.

A backend master can therefore send a repair order straight to the engineer of any task, whichever seat owns its phase.
The owning seat gets no inbox item for it: each such message is one post on the masters channel that names the writer,
the task, its owner and the message id, so `masters-channel read` shows a whole run of them at once and none starts a
turn. The ledger writes the record after the message landed and posts it once; a repeated message adds neither. When the
record or the post fails, the message stays sent and the gate log of the swarm gets one `fail-open` row.

```bash
# Run from any live master seat. Replace t42 and engineer@my-swarm-0012 with the actual task and claimant.
agentihooks api --slug my-swarm comment tasks/t42 "Use the agreed staged turnover."
agentihooks msg send engineer@my-swarm-0012 "Keep the staged turnover; await its validation before cutover."
```

A message from a master with no live seat is refused with the task owner and the command to ask it, for example:

```text
tasks/t42 belongs to master@my-swarm, so master-2@my-swarm cannot message its claimant; ask master@my-swarm with agentihooks swarm my-swarm masters-channel say "<text>"
```

The message check skips recipients with no claimed task and senders outside the master and slave lanes. With fewer than
two live masters it returns without reading the ledger, so nothing is recorded either. A live master of a mutually
linked Doctor swarm may also message a live watched master seat for coordination; that exception does not permit
instructions to an engineer claiming another master's task.

##### Follow ups on a task

A follow up an agent adds while it works a task belongs to the master that owns that task. `agentihooks api
followup add` reads `AGENTIHOOKS_SWARM_TASK`, which the tick sets for every agent it spawns
on a task, and stores that task id on the new follow up as `task`. The owner is resolved in this order:

| The follow up carries | Owning master |
|---|---|
| `hive` (from `--hive ID`) | The seat set for that hive with `swarm <id> set hive.ID=SEAT` |
| `task`, no `hive` | The owner of that task: its phase's owning master seat, or the front door for a task without a phase |
| Neither | The front door |

An owner seat with no live master falls back to the front door. The follow up's added notice reaches the owning
master. Still undecided after 15 minutes, it gets a raise notice to the same owner; after 30 minutes it is raised to
the operator's Priorities, and that priority notice also goes to the owner.

The [master fence](#configuration-and-failure-handling) checks `followup done`, `followup open`, `followup flag` and
`followup unflag` by a master: the owner passes, any other live master seat passes as a recorded cross owner write,
and a master holding no live seat is refused. A comment on a follow up is not fenced. Once a master decides a follow
up, the owner recorded with that decision stays its owner for later master writes, until a writer outside the master
lane changes the follow up.

```bash
# In an engineer session on task t42, which sits in a phase master-2@my-swarm owns.
# The tick exported AGENTIHOOKS_SWARM_TASK=t42 at spawn; no flag is needed.
agentihooks api --slug my-swarm followup add "Retry the notes build once the cache rebuild lands"

# The added notice reaches master-2@my-swarm, which decides it directly.
agentihooks api --slug my-swarm followup done <followup id>
agentihooks api --slug my-swarm followup flag <followup id>

# Outside a task (AGENTIHOOKS_SWARM_TASK empty or unset) the follow up stays with the front door.
AGENTIHOOKS_SWARM_TASK= agentihooks api --slug my-swarm followup add "Rename the notes cache key"
```

The ledger accepts `task` only on an added follow up, holding a task id of 1 to 128 letters, digits, dots,
underscores or hyphens that starts with a letter or digit. Anything else is refused with `task needs a task id of up
to 128 letters, digits, dots, underscores or hyphens`. The task id is not checked against the ledger's tasks; a
follow up naming a task the ledger does not hold has no phase owner and routes to the front door. Follow ups added
before this change carry no `task` and keep front door routing.

| Symptom | Action |
|---|---|
| An agent's follow up reaches the front door instead of its task's master. | Check that the agent's session had `AGENTIHOOKS_SWARM_TASK` set, that the follow up has no `hive`, and that the owning phase seat has a live master. |
| A master's `followup done` is refused with `followups/<id> belongs to <seat>`. | The writer holds no live master seat; ask the named seat with `masters-channel say`. |
| A live master's decision on another master's follow up passes. | This is expected: the ledger records it as a cross owner write and keeps the owner. |
| A ledger write from a script is refused with `task needs a task id ...`. | `task` is an `add_item` op field, not a CLI flag. Set it only on an `add_item` op for `followups`, as a plain task id, or leave it out. |

##### Configuration and failure handling

`AGENTIHOOKS_MASTER_FENCE` enables the ownership check by default. The exact value `off` disables it in the process
performing the check; it does not change phase assignments or grant other command permissions. Ledger checks run
in the ledger writer and claimant message checks run in the sending process, so a one command environment setting
on a sender only affects that sender's check:

```bash
# Explicitly retain the default message check for this invocation.
AGENTIHOOKS_MASTER_FENCE=on agentihooks msg send engineer@my-swarm-0012 "Keep the agreed staged turnover."
```

If a check crashes, the operation proceeds and the swarm gate log records `master-fence`, decision `fail-open`,
with `ledger` or `inbox` as the target and the exception as its reason. A refusal increments
`master_write_refusals_total`; this is a count of blocked attempts, not successful conflicting rulings.

| Symptom | Action |
|---|---|
| A master's message to a task's engineer is refused. | The sender holds no live master seat: it was asked to retire, finished or a successor took its seat. The live master of that seat sends the message. |
| The engineer has a master's message, but the ledger holds no cross write row for it. | Read the `fail-open` rows of `master-fence` in the gate log. An older ledger service refuses the `cross_message` op. |
| Another live master successfully comments on an owned task. | This is the live master write policy. The ledger records cross owner writes and cross owner messages alike. |
| A message passes despite an unexpected owner. | Check the sender's fence setting, the live master count, the recipient's claimed task and `fail-open` gate log rows. A linked Doctor master message to a watched master is also allowed. |

#### Follow ups an agent adds on its task

`ledger followup add` run inside a swarm task session records that task on the follow up. The CLI reads
`AGENTIHOOKS_SWARM_TASK`; when it is set and not empty, the `add_item` operation carries `task` with that id, and
the stored follow up row keeps it. There is no `--task` flag on `followup add`, and `question add` never sends a
task. Outside a task session, or with the variable empty, the follow up has no task.

```bash
# Inside a swarm task session the tick has already set AGENTIHOOKS_SWARM_TASK=t42.
agentihooks api --slug my-swarm --as engineer@my-swarm-0012 followup add "Retry the notes build"
agentihooks api --slug my-swarm --as engineer@my-swarm-0012 followup add "Decide the port" --needs-operator
# {"followup": "add"}
```

A follow up's routing owner is chosen in this order:

| Follow up carries | Routing owner |
|---|---|
| `hive` | The live master owning that hive |
| `task`, no `hive` | The owner of the task, read as in [Task ownership and master rulings](#task-ownership-and-master-rulings) |
| Neither | The front door |

An owner that is not a live master seat falls back to the front door. The owner receives the follow up's added
event notice and, after 15 minutes undecided, its raised notice. Master `set` writes on the follow up's `done`
and `needs_operator` follow the same ownership check as task rulings: the owner and any other live master pass,
with a cross owner write recorded, and a former master is refused with the owner named. Comments on a follow up
are not ownership checked.

The operation schema accepts `task` on any `add_item`; the domain check then accepts it only on a follow up:

| Check | Accepts | Refusal |
|---|---|---|
| Operation schema (`scripts.swarm_ledger.api.schemas`) | `add_item` fields `by`, `list`, `text`, `needs_operator`, `hive`, `task`; `task` must be a string | `schema_invalid` with `Operation add_item does not match its schema at field task` |
| Domain check | `task` only when `list` is `followups`, as an id of 1 to 128 letters, digits, dots, underscores or hyphens starting with a letter or digit | `schema_invalid` with `Operation does not match its domain schema: task needs a task id of up to 128 letters, digits, dots, underscores or hyphens` |

| `task` value | Result |
|---|---|
| `t2`, `fx-f517f382.code_1`, an id of 128 characters | Accepted |
| A number or `null` | Refused by the operation schema |
| An empty id, `a/b`, an id with a newline, an id of 129 characters | Refused by the domain check |
| A valid id on a question | Refused by the domain check |

List the follow ups that carry a task, with their task and state:

```bash
agentihooks ledger --slug my-swarm show \
  | jq -r '.followups[] | select(.task) | [.id, .task, .done, (.needs_operator // false)] | @tsv'
```

The [schema change](https://github.com/the-cloud-clockwork/agentihooks/pull/4696) fixed a regression from the
[task routing change](https://github.com/the-cloud-clockwork/agentihooks/pull/4636). That change made the CLI
send `task` and the domain check accept it, but the operation schema still listed `add_item` without `task`, so
from the ledger server restart on 19 October every follow up add from a task session was refused at
field `task`. Its tests used fake ledgers that skip the schema; the delivered tests send each CLI item add through
`schemas.check_operations` with the real ledger core.

| Symptom | Action |
|---|---|
| `followup add` from a task session fails with `schema_invalid` at field `task`. | The ledger server runs code older than the schema change. Pull dev into the server's checkout and restart the ledger server. |
| A follow up reaches the front door instead of the task's master. | Check that the row has `task` with the jq command above and that the session had `AGENTIHOOKS_SWARM_TASK` set. A `hive` on the row takes precedence; an owner without a live seat falls back to the front door. |
| A follow up add is refused at the domain check. | The task id fails the id rule, or `task` was sent on a list other than `followups`. |

#### Sizing settings

`master-per`, `masters-step` and the manual `masters=N` count decide the master count. The tick reads them in this
order:

| Setting | Effect |
|---|---|
| `master-per=N\|hive` | Overrides the step: one seat per N working agents rounded up, or one per hive. |
| `masters-step=N` (N of 1 or more) | One master plus the working agents divided by N, rounded down. |
| `masters-step=0` | With `master-per=off`, no scaling: the count stays the manual `masters=N` and the tick only fills empty seats. |
| `master-per=off` | The default. Hands sizing back to `masters-step`. |

`swarm create` stores `masters-step=12`. A swarm created before the setting existed loads `0`, so it keeps its manual
count until the step is set. A stopping or stopped swarm never scales; the tick only fills its seats.

```bash
# Read the step; the first status line includes "masters step 12"
agentihooks swarm my-swarm status

# One extra master per 8 working agents instead of per 12
agentihooks swarm my-swarm set masters-step=8

# Pin three masters; this also sets the step to 0
agentihooks swarm my-swarm set masters=3

# Turn scaling back on, after a pinned count or for a swarm created before the setting
agentihooks swarm my-swarm set masters-step=12
```

A `masters=N` and a `masters-step=N` in the same command keep the step given, and the step then sizes the count.

`set` prints the stored settings as JSON, `masters_step` among them, and runs one tick at once on a running swarm,
so a rise launches its seat in the same command. On the ledger page the Capacity row shows **masters step** after
the engineer, CI and planner caps, with `−` and `+` buttons and a number field. Apply writes it through the same
setting and accepts 0 to 50.

Working agents are the swarm's engineer, CI and planner agents that have not finished. Masters, their slaves,
reviewers, experts and the dispatcher never count. With the default step:

| Working agents | Wanted masters | Seats |
|---|---|---|
| 0 to 11 | 1 | `master@<id>` |
| 12 to 23 | 2 | adds `master-2@<id>` |
| 24 to 35 | 3 | adds `master-3@<id>` |

#### Scaling over time

With the default step, a swarm grows from 11 to 12 working agents. The next tick sets the seat count to two,
launches `master-2@<id>` and prints `master seats 1 to 2 for 12 working agents`. On the masters channel, every master
reads `Master seats are now 2 for 12 working agents. Phase owners: ...`, naming the phases each seat owns.

The swarm then falls back to 11 agents. The count stays at two while the cool off runs, and a return to 12 agents
ends the cool off with no change. A rise that stays below the seat count restarts it instead: a swarm holding three
seats that falls to 11 agents (wanted one) and climbs back to 12 (wanted two) starts its ten minutes again. After ten
minutes at a lower wanted count:

1. The tick sends each extra backend master an inbox item from `swarm`: write a Handoff v2 for the lead master, run
   `agentihooks swarm <id> handoff <doc>` and stop. The tick prints
   `asked <agent> to hand off retiring seat master-2@<id>`. The ask stays at that master's own seat while a live
   slave sits beside it. From the ask on, the claimants of the retiring seat's tasks belong to the front door: it
   messages them, and the retiring master no longer does.
2. When that master has left its seat, the tick retires the seat. Its handoff document reaches `master@<id>` as an
   inbox item. Every open item still at the seat is redirected to `master@<id>`, except the retire request, which
   is withdrawn. The tick prints `retired master seat master-2@<id> after <seconds> seconds`.
   A seat with an open retire request is never reported down: its slave gets no wake item, no revive runs, and
   `agentihooks swarm <id> master revive` answers that the seat is retiring.
3. Every phase the retired seat owned, with its tasks, moves to `master@<id>` in the same step, so the front door
   can message their claimants. The seat count falls and the masters channel announces the new owners.

An extra backend seat that is empty and has no live seat above it retires at once when the cool off ends, and the
tick prints
`closed empty master seat <seat>`. If the swarm grows again before a retiring master leaves, its retire request is
withdrawn with the note `the swarm grew again, so seat <seat> stays`.

The swarm's master seat record keeps the seat count, and a `retire-seconds` list beside it keeps each retirement
time, in seconds from the retire request to the retirement. Both are written to the `master_scaling` metrics table as
`master_seat_count` and `master_retire_seconds`.

#### Master scaling troubleshooting

| Symptom | Cause and fix |
|---|---|
| A swarm with 30 agents keeps one master. | Its step is `0`: it was created before the setting, or a later `set masters=N` reset it. Run `set masters-step=12`. |
| The count did not fall when agents finished. | The cool off has not run ten minutes at the lower count, or a rise restarted it. A count falls only past seats whose master has left; a master asked to hand off keeps its seat until it runs `swarm <id> handoff`. |
| `master-2@<id>` still answers after the step changed. | The cool off has not run ten minutes, the asked master has not handed off yet, the swarm is stopping or stopped and so never shrinks, or a `master-per` rule overrides the step (run `set master-per=off`). |
| The front door seat never retires. | That is by design: scaling only retires backend seats, highest number first. |
| The count rose but `master-2@<id>` and up never launch, failing with `account reservation is full` on every tick. | The seats are Codex masters and every Codex account is full, or the controller runs a release from before every Claude master took a stored login; see [Backend master seats](hives.md#backend-master-seats). |
| `master scale` burns tens of CPU seconds a pass, the steps that take the placement lock wait on it (`spawn` is abandoned at its budget on releases that have it), and one seat's launches all end `account reservation is full` for the same account. | A release without pull request 10731 retries a refused master launch on the same native login until the tick lock goes stale; see [Retry after a full account reservation](hives.md#retry-after-a-full-account-reservation). To find where any step spends its time, see [Profile a step](../reference/tick-engine-steps.md#profile-a-step). |

### Master inbox pool

The lead address `master@<id>` is the swarm's front door. While two or more masters are live, an item sent to
`master@<id>` by any sender other than `operator` (a tick item, an agent's question or follow up, a
`msg send master@<id>`) does not wait at the lead's seat. It enters one pool per swarm and is handed to exactly one
live master:

| Rule | Behavior |
|---|---|
| Order | Items leave the pool oldest first, by the arrival sequence number the inbox gives each item sent to `master@<id>`. |
| Exactly once | A master takes an item in one Redis transaction that removes it from the pool, moves it pending to that master's seat and records the seat as its holder. Two processes handing out the same pool never give one item to two masters. |
| Round robin | The pool remembers the last seat it served and gives the next item to the next live seat in seat order, lead first, then `master-2@<id>`, `master-3@<id>` and on, wrapping back to the first. |
| Skips | A seat whose master is finished, retiring, under a tick retire request (a shrink handoff ask is not one), retired early, numbered above the seat count with no live master record, or recorded as having left its seat is not live and is passed over. |
| Redelivery | A pooled item its holder does not confirm within `AGENTIHOOKS_INBOX_REDELIVER_S` (default 300 seconds) goes back to the pool and on to the next live master, passing over the master that let it lapse while another is live. It keeps its id. |
| Gone holder | Items a master claimed that are still pending at its seat return to the pool when that master stops being live, for the remaining masters. Items it had already been delivered return at the next redelivery pass, as any unconfirmed item does. |
| No master | Items already in the pool wait there, in order, until a master is live. A new item sent while fewer than two masters are live does not enter the pool and waits at the lead seat. |

The inbox hands out the pool when an item enters it and again on every redelivery pass, so an item waiting for a
master, or one whose holder lapsed, moves within a redelivery pass. Each move is a line on the item's history:
`claimed from the master pool by <seat>` when a master takes it, and `returned to the master pool: its master is
gone` when it comes back from a master that left. While an item waits in the pool it belongs to no master. A
master other than the front door seat is refused with `message <id> belongs to master@<id>, not <name>`; for the front
door seat, `msg read` and every state change other than a close are refused with `message <id> waits in the master
pool for the next master`. Closing it (`msg close <id> cancel`) takes it out of the pool. An item redirected to another address
leaves the pool and stays where it was sent.

Operator facing items never enter the pool. Page chat, every operator write on the ledger page (comments, replies,
answers, notes, checks) and every relayed decision are sent as `operator` and reach the front door master: the lead,
or the lowest numbered live master while the lead seat is empty. An item addressed to a numbered seat, such as
`master-2@<id>` for a phase that seat owns, reaches that seat directly.

A swarm with one live master has no pool: items for `master@<id>` wait at its seat and redeliver to it exactly as in
a single master swarm. When a second master goes, the remaining master takes the items still pooled at the next
redelivery pass, and a lapsed item of its own redelivers to it as before.

The pool, the master write fence and the operator mail routing read the live master seats from one reader, built on
the seat registry: a seat counts while its registered occupant has neither left it, finished nor retired, and a master
record whose seat the registry does not hold yet counts by its record. During a handoff the successor that took the
seat counts and its predecessor does not, so all three agree on the same seat list and the same lead. The page chat
front door gate reads the seat registry too: a master writes page chat only while its seat pointer in the registry
names the lead seat or names no seat, as for a master that predates seats; with a stand in record open, only while it
names the seat of that record. A registry read that fails lets the write
through and records it in the gate log.

Inspect a pool with the inbox commands and, for the raw state, its keys (the key prefix is
`AGENTIHOOKS_SWARM_KEY_PREFIX`, default `agentihooks`):

```bash
agentihooks msg inbox --of master@<id>
agentihooks msg inbox --of master-2@<id>
agentihooks swarm-key agentihooks:inbox:pool:<id>
agentihooks swarm-key agentihooks:inbox:pool:<id>:last
agentihooks swarm-key agentihooks:inbox:pool:<id>:holders
```

The sorted set lists the item ids still waiting, scored by arrival sequence number; `last` is the seat served last
and `holders` the seats that have claimed pool items, kept until a seat stops being live and its pending items
return. An item that stays in the pool while masters are live, or a master that never receives
pool items, points to the live seat list: check `swarm <id> status` for finished, retiring or retired masters, and the item's
history, which `msg read <id>` prints for the master that claimed it, for the `claimed from the master pool by <seat>`
line naming that seat. `msg read` also marks the item read, so run it only as the master taking up the item.

#### How long a message is kept

An open message is kept until it closes. A closed message, its history and its ledger entry are removed seven days
after it closed, and the next redelivery pass takes its id out of the mailbox lists. After that `msg read <id>`
answers `no message <id>`.

| Case | What happens |
|---|---|
| The page refuses an answer and its message opens again | The message is open and no longer ends |
| A sender repeats a message under a fixed id | The send is refused while the message exists, and each refusal keeps a closed one for seven more days |
| The Doctor's inbox reader | It judges the open messages and those closed in the last seven days |
| The recall index | It reads what the inbox still holds; what it indexed before stays, marked archived |

Messages an older release closed have no end. Count them, then give those closed over seven days ago their seven days:

```bash
python -m scripts.inbox.closed_life
python -m scripts.inbox.closed_life --apply
```

The first command prints counts and writes nothing. Both list the names of the inbox messages alone and then read
them a hundred at a time with half a second between, an estimated 15 to 20 minutes for 90,000 messages. What the
second one gives an end cannot be brought back once the seven days are over. Until then
`python -m scripts.inbox.closed_life --undo --apply` takes the end off again, and a later `--apply` gives it again.

To end those messages sooner, name the time the `--apply` ran and the seconds they still get. Only a message whose
seven days began in that time, and that had been closed for over seven days by then, is touched; its id leaves the
mailbox lists as above.
`--undo --apply` still works until they end.

```bash
python -m scripts.inbox.closed_life --given 2026-12-22T14:28Z 2026-12-22T14:30Z --end-in 600
python -m scripts.inbox.closed_life --given 2026-12-22T14:28Z 2026-12-22T14:30Z --end-in 600 --apply
```

#### Intent grouping

Intent grouping sends a pooled item to the master that recently handled related work, so a run of items about one
task, pull request or question reaches one master instead of being dealt across all of them. Round robin stays the
rule for every item the classifier cannot place.

| Setting | Default | Meaning |
|---|---|---|
| `MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS` | on (unset) | `1`, `true`, `yes` or `on`, in any case and with surrounding spaces, keeps grouping on; any other value, such as `false`, `0` or an empty string, turns it off |
| `MASTER_INBOX_CLASSIFIER_TIMEOUT_S` | `3` | Seconds one pool pass waits for all of its verdicts. An unreadable value keeps 3 |

Both are read from the environment of the process that hands out the pool: the sender of an item to `master@<id>`
(an agent's `msg send`, a question or follow up, a tick item) and the inbox redelivery pass. Set them where those
processes get their environment, such as the profile `env` block or an `.env` file under the AgentiHooks home, so
every sender agrees. The verdicts come from the [decision classifier](../reference/classifier.md), which needs
`AGENTIHOOKS_CLASSIFIER_URL` and `AGENTIHOOKS_CLASSIFIER_LITELLM_KEY`.

```bash
# turn grouping off for this shell and everything it starts
export MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS=false
# give the classifier five seconds per pool pass
export MASTER_INBOX_CLASSIFIER_TIMEOUT_S=5
```

How an item is placed, on every pool pass (each send into the pool and each redelivery pass):

1. **Recent items.** Each live master keeps the first lines of the last 15 items the pool handed to it, newest first.
   Every claim adds one, whether intent or round robin chose the master. The list expires 24 hours after its last
   addition. A master with no recent items is not asked about, so the first items of a new swarm go round robin.
2. **Every waiting item is compared.** The pass takes every item still waiting in the pool, the new one and older
   ones alike, and asks one yes or no question per item and master: does the new item continue the same work, task
   or question as one of that master's recent items. All questions of one pass run in parallel, at most 16 at a time,
   under one deadline of `MASTER_INBOX_CLASSIFIER_TIMEOUT_S`.
3. **Match.** A verdict of 0.7 or more is a match. The item goes to the matching master with the highest verdict;
   equal verdicts go to the seat whose name sorts last. Without a match the item takes its round robin turn.
4. **Live seats only.** A matched master that is no longer live, or the master that just let the item lapse on
   redelivery, is passed over and the item takes its round robin turn. Operator items never enter the pool and are
   never classified.

What one item costs:

| Saving | How |
|---|---|
| First lines only | The question carries the item's first line, cut to 120 characters, and the master's recent first lines. The rest of the item never leaves the inbox. |
| One verdict per master | Each question asks for one probability, never a choice list or a score. |
| API models only | The question goes to the classifier API models in `AGENTIHOOKS_CLASSIFIER_MODELS` order. A failed model passes the question to the next one, except a 400 that does not name context or tokens, which ends that question with a request error. When every model fails or the key is refused, the API is marked down for `AGENTIHOOKS_CLASSIFIER_DOWN_TTL_S` (default 120 seconds) and every verdict goes round robin until it clears. The [classifier failover table](../reference/classifier.md#failover) has every case. The Haiku and Luna command line fallbacks are not used, so no agent session is started for a verdict. |
| Cache by item | Verdicts are stored in one hash per item, one field per master and exact recent list. A later pass asks again only when that master's recent items changed. The hash expires one hour after the last pass that asked a question for the item. A verdict that lands after the deadline is still stored for the next pass. |

The token estimate is the JSON request length divided by four. With 15 recent lines of 120 plain ASCII characters,
one question is estimated at no more than 700 tokens, so such an item costs about 700 tokens per live master that has
recent items, once per change of that master's recent list. Quotes and non-ASCII characters are escaped in JSON and
raise the estimate, up to several times for text that is mostly non-ASCII.

Any classifier error, any question unanswered at the deadline, and any verdict under 0.7 leaves the item to round
robin in the same pass. A slow classifier delays the pass by at most the timeout and never keeps an item in the pool.
With the flag off no question is asked and no recent items are recorded; delivery is plain round robin.

A new item enters the pool only while two or more masters are live, but a redelivery pass classifies the items
already waiting there whatever the live count, provided a live master has recent items. With one live master those
questions change nothing, since that master takes every item, yet they still appear in the decision log and the
`tokens` counters.

Inspect grouping in its keys (prefix `AGENTIHOOKS_SWARM_KEY_PREFIX`, default `agentihooks`) and in the classifier decision
log, where every question is recorded under purpose `master-inbox-intent`:

```bash
agentihooks swarm-key agentihooks:inbox:pool:<id>:recent:master-2@<id>
agentihooks swarm-key agentihooks:inbox:pool:<id>:intent:<item id>
agentihooks classifier stats --purpose master-inbox-intent
```

The `recent` list holds the first lines a master was handed. The `intent` hash holds one field per master and recent
list, `<seat>|<hash of the recent list>`, whose value is that verdict, and a `tokens` field counting the estimated
tokens sent for the item over every pass.

| Symptom | Check |
|---|---|
| Related items still spread across masters | `classifier stats` shows calls and their sources. Calls with no source mean no model answered: check `AGENTIHOOKS_CLASSIFIER_URL`, the key and the down marker described in the classifier reference. No calls at all means grouping is off in the sending process, the pool is empty, no live master has recent items yet, or every verdict was already cached. |
| Items placed correctly but slowly | Every send into the pool waits up to `MASTER_INBOX_CLASSIFIER_TIMEOUT_S`. Lower it; late verdicts still fill the cache for the next pass. |
| A master receives unrelated items | Verdicts below 0.7 cannot route; read the item's `intent` hash for the verdicts each master got. A matched master never takes an item it just let lapse. |

## Commands

The swarm id is a lowercase slug of letters, digits and dashes, starting with a letter, at most 48 long.

The Swarm panel's controls (`start`, `pause`, `stop`, `stop --now`, `close`, `reopen`, `set` and `lift`) take the operator or any live master of any swarm, and refuse every engineer, ci and planner agent and every finished master. Each use by the master posts one chat line on the ledger naming each control with its old and new value.

| Command | Effect |
|---|---|
| `agentihooks ledger time-writes --slug SLUG --as NAME [--count N] TASK` | Measure sequential comment writes to an existing scratch task, each in a fresh process. Prints JSON with process, request and substep wall and CPU, waits, load averages, median and max. Defaults to five real writes; TASK is the bare task id. See [command-line write baselines](../reference/ledger-request-metrics.md#command-line-write-baselines) for configuration, saved results and failure handling. |
| `agentihooks swarm init NAME [--plan FILE] [--content FILE] [--repo DIR] [--template NAME] [--operator-asked WORDS] [--active] [--timeout SECONDS]` | The one way to create a swarm. NAME is one or two lowercase words joined by a dash and ending in `swarm`, such as `rig-grade-swarm`; it names both the swarm and its ledger. A missing, invalid or taken name is refused with the rule and two suggestions built from the plan title, before anything starts. It then brings up the local swarm stack, NATS with its login, the ledger server and the controller, from the Compose files packaged with agentihooks into `$AGENTIHOOKS_HOME/swarm-stack`. The first run writes `.env` there with a random NATS password, free ledger and NATS ports and `SWARM_IMAGE_TAG=release`, so the stack runs the released swarm image; later runs keep them and the data. `SWARM_COMPOSE_PROJECT` in that `.env` names the Compose project (default `agentihooks-swarm`), so a second stack home, such as a scratch proof, never touches the first. It waits until every service is healthy (default 300 seconds) and the ledger home page answers. A missing Docker, daemon or Compose plugin, an unhealthy service or a silent ledger page is named with its fix and exits 1. Then it creates the ledger and the swarm inside the stack, with the stack's own code, ledger folder and store, so the stack's ledger page serves it: the ledger comes from `--content`, or one automatic phase titled after `--plan` when there is no content, and `sources`, being host paths, stay out of it. In the shared ledger folder only a master seat or the operator may run it, and content with fewer than three phases or tasks needs `--operator-asked` quoting the operator. It never starts the swarm. A stack of an older release that still keeps its keys in its own Redis is refused and left as it was until [they are moved](../getting-started/compose-quick-start.md#move-an-older-stack-off-its-redis). Running it again for the same swarm prints its ledger page and changes nothing; a name held by a swarm on another repository, or by a ledger that is not a swarm's, is refused with the rule and suggestions. Output is coloured on a terminal, plain when piped or with `NO_COLOR`. |
| `agentihooks swarm names check NAME [--plan FILE]` | Prints `valid: NAME`, or `invalid:` with the reason, the name rule and two free suggestions from the plan title. A name the stack already uses for a swarm, or for a ledger that is not a swarm's, is taken; a swarm ledger left without its swarm stays free so init can finish it. With the stack down only the rule is checked, and the output says so. Exits 1 when invalid. |
| `agentihooks swarm init --adopt [--no-start]` | Hand the existing shared ledger folder, user and home to the bundle. Refuses, and records nothing, while the shell or the stack's settings name a Redis with no records store chosen. It records `SWARM_ADOPT_LEDGER_DIR`, `SWARM_ADOPT_HOME`, `SWARM_ADOPT_UID`, `SWARM_ADOPT_GID`, `SWARM_ADOPT_CODE` (this agentihooks checkout) and `SWARM_PORT=8765` in the stack `.env`; later runs without `--adopt` keep them, and each `--adopt` run writes them again. While recorded, every stack Compose call adds `deploy/compose/adopt.yaml`, so the `swarm` service runs as that user on the host PID and network namespaces, bound to 127.0.0.1:8765, from that checkout with reload on, against the stack's NATS, and serves the folder at its own path, so every swarm keeps its ledger, inbox items and seats; `ledger serve --ensure` and `--stop` for that folder, and the Doctor and watchdog restarts, go to the bundle `swarm` service (a start also pulls and brings up `api` and `controller` after it, without failing on them; a stop stops only `swarm`) and never restore the legacy `ledger` service of the `agentihooks-ledger` Compose project; and another shared folder is refused by name. It moves no data or seats and activates no hive. Rollback: stop the bundle `swarm` service, move the adoption lines out of the stack `.env`, and run `ledger serve --ensure` to start the legacy service again. Details: [Docker Compose quick start](../getting-started/compose-quick-start.md#adopt-an-existing-workstation-ledger). |
| `agentihooks swarm init --no-start` | Check Docker and the Compose plugin, write the stack files, `.env` (adoption included with `--adopt`) and `client.env`, then stop: no service, swarm or ledger is started or created. |
| `agentihooks swarm list` | One line per swarm: state, caps, agent count, repo. A swarm whose removal stopped part way and left no config is named with the command that finishes it. |
| `agentihooks swarm tick-watch` | The stale tick watcher, run by its own user service: one inbox alert per stale tick episode to the front door master seat and every live agent seat, a resolved notice when a fresh pass lands, on a workstation a scheduler tick restart and a respawn of an empty front door master while the tick is stale, and in a cluster a placement of an empty front door master (see [Tick heartbeat and stale watcher](#tick-heartbeat-and-stale-watcher)). A swarm whose restore ended part way has no tick to judge: its master seat gets one item a day with the two commands that help. |
| `agentihooks swarm spoke` | The workstation spoke, run by the `agentihooks-spoke` user service when `AGENTIHOOKS_DEPLOYMENT=distributed`: a master lane spoke per swarm takes master work from the bus as this hive and launches it in a herdr pane, beside an eng, ci, review and plan spoke per `events` swarm that launches what the hub admits. Refused in any other mode. |
| `agentihooks swarm tick` | One reconcile pass over every swarm, fired by the scheduler; a firing while a pass runs is skipped, so each pass runs until it finishes. On a workstation where every swarm in the store is served in Anton or stopped, the pass also cancels the scheduled tick cron and removes the `agentihooks-swarm-waits`, `agentihooks-tick-watch` and `agentihooks-inbox-waker` units; see [Retire the workstation tick](../reference/deployment-modes.md#retire-the-workstation-tick). |
| `agentihooks swarm <id> tick` | One tick pass for that swarm alone, printing each action. A swarm whose stored `api_url` names its controller is served in Anton: the command prints `swarm: the swarm <id> is served in Anton, so only its controller ticks it` and exits 1 without ticking. It never installs or removes units. |
| `agentihooks swarm <id> controller` | Show the controller owner, epoch and expiry. |
| `agentihooks swarm <id> controller release` | Release this hive's lease so another controller can take over at a higher epoch. |
| `agentihooks controller run [--once]` | Reconcile every registered swarm; each pass runs until it finishes, and the next starts one controller tick after the last started, or at once when the pass overran; `--once` runs one pass. `AGENTIHOOKS_DEPLOYMENT=local` permits spawning; `compose` reconciles without spawning; `distributed` spawns only engineer and CI work its Kubernetes runtime places, and leaves master, planner, dispatcher and frontend work to the workstation hive. |
| `agentihooks swarm templates` | One line per swarm template, built-in or user: per lane its cap, agent, model, effort and default kind, then the compact limit. |
| `agentihooks swarm <id> create --repo DIR [--template NAME] [--max-eng-agents N] [--max-ci-agents N] [--max-plan-agents N] [--active]` | The step `swarm init` runs to register a swarm, paused. Typed, it is refused and names `swarm init`, except for proof and demo swarms named by code. Defaults: 2 eng, 1 ci, 1 planner. `--template` takes the caps, compact limit and lane map from a template; a cap flag still wins. Ends with the `Ledger page: <link>` line. |
| `agentihooks swarm <id> start` | Run: enable the timer and scale up at once. Starting a swarm not served in Anton brings back the scheduled tick and the waits, tick watch and inbox waker units on a workstation that had retired them. Ends with the `Ledger page: <link>` line. |
| `agentihooks swarm <id> url` | Print the `Ledger page: <link>` line, built from `LEDGER_HOST` and `LEDGER_PORT`; when the ledger server is not answering, the line names `agentihooks ledger serve --ensure`; when the server on that port serves another ledger folder, it prints no link and names both folders. |
| `agentihooks swarm <id> pause` | Stop new spawns; running agents continue. |
| `agentihooks swarm <id> proof-control --request FILE` | The creating engineer pauses, drains, sets or starts its scratch proof fixture using a JSON request. `{"control":"pause"}` pauses new spawns and `{"control":"start"}` starts the swarm. `{"control":"set","fields":{...}}` queues `swarm set` for allowlisted keys only: `codex-inbox-transport`, `max-eng-agents`, `max-ci-agents`, `max-plan-agents` and each lane's `agent`, `model`, `effort` and `profile`; each value starts with a letter or digit and holds at most 64 letters, digits, dots, colons, underscores or dashes; caps take a whole number below 1000 and the transport `legacy` or `app_server`, and each lane agent `auto`, `claude` or `codex`. Drain carries `control: "drain"`, the exact `agent`, `op`, `incarnation`, `generation` and `task_revision` from the lifecycle view. The command authenticates the engineer on its parent swarm, obtains the fixture credential internally and prints only the control result. The credential permits no other action or swarm, and set and start need a scratch swarm; drain preserves caps and fences replacement workers. |
| `agentihooks swarm <id> night-watch-drill` | Runs the night watch recovery proof on a scratch proof swarm. It refuses a swarm that is not a scratch proof swarm, one that is neither running nor paused (stopped, stopping or drained) and one whose front door master seat a live master holds, and leaves those untouched. A paused scratch swarm, as `swarm create` leaves it, stays paused: the drill's night watch passes read it as running, so the drill drives the recovery itself and no tick pass launches lane agents for it. Otherwise it sets the `nightwatch` gate to `enforce` on that swarm and runs the tick's night watch passes: a seat stall the night watch saw within its last five minutes of passes is kept and passed once now; with none, the passes age a new one across the ten minute threshold so the last pass respawns the master. It prints and stores the drill record (`actions`, `observed_since`, `respawned`, `recovered`) under the swarm's `night-watch-drill` key. |
| `agentihooks swarm <id> master-drill` | Runs the master drill on a scratch proof swarm, the live login slot check on the workstation. It refuses a swarm that is not a scratch proof swarm and one that is neither running nor paused, and leaves those untouched; a paused scratch swarm stays paused while the drill's night watch passes read it as running. It retires every front door master that has not finished through the runtime and drops its record, refusing when the runtime cannot retire one, sets the `nightwatch` gate to `enforce`, starts the night watch's seat state over and passes the tick's night watch once a minute on a drill clock that starts thirty minutes back, until a successor holds the front door seat. It prints and stores the drill record (`retired`, `actions`, `seated_minute`, `successor`, `route`, `recovered`) under the swarm's `master-drill` key; `recovered` is true only when a working successor on the claude ai login held the seat inside the thirty minutes. The promotion swarm smoke runs it in the built swarm image as `scripts/packaging/compose-master-drill.sh`, with a stand-in claude on the claude ai login route, and fails unless it recovers. |
| `agentihooks swarm <id> stop` | Drain: no new spawns, the swarm stops when its agents finish. Both forms of stop take a snapshot first. |
| `agentihooks swarm <id> stop --now` | Kill every agent and reopen its unfinished task. |
| `agentihooks swarm <id> close [--note TEXT] [--now]` | Close the ledger, with open tasks, follow ups or questions left or not: write a Summary section into the ledger overview, built from the ledger (merged tasks with their pull request links, tasks still open, follow ups still open, questions unanswered, phases done out of total, `--note` as a plain words paragraph on top), take a snapshot, retire every agent with the master last, put claimed tasks back to open, mark the ledger closed with `closed_at` and leave the swarm stopped. Settings, culture, seats and learned notes stay. While a master is live, `close` (and the ledger page's Close button, which runs the same command) hands the close to it as an inbox item instead; the master writes its paragraph and runs `close --note`. Without a live master, run by the master itself or with `--now`, it closes at once. The page then shows a Closed banner and HOME lists the ledger under Closed. |
| `agentihooks swarm <id> reopen` | Reopen a closed ledger, retaining its Summary as history and running with the kept settings. A removed swarm is recreated from its newest snapshot. The tick starts a fresh master in the master seat; its prompt carries the summary and asks it to name that summary in its first ledger chat line. Engineers start only for eligible open tasks. The Closed banner and closed HOME card both run this command. A master still retiring must exit first. With no task left to start, the swarm drains and the master stays online. |
| `agentihooks swarm <id> take-master [--replace]` | Run inside any Claude or Codex session to make it the swarm's master; the `take-master` skill runs it when the operator types "you are the master of ledger <id>". Refuses while another master is live; `--replace` retires that master first, and a dead master record is dropped. A session without `AGENTIHOOKS_AGENT_NAME` is named `master@<code>-<n>` on its session registry record, so `terminate-agent`, the tick and the inbox see it under that name. Like a launched seat, it is refused a recurring session cron and pointed to `agentihooks cron add --seat`. The session occupies the `master@<id>` seat and its agent record keeps the tick from spawning a second master. A closed ledger is reopened and a stopped or stopping swarm set running. Prints the full master priming: seat handoff, culture, recaps, learned notes, ledger summary and standing duties. |
| `agentihooks swarm <id> master up [--last\|--new\|--replace]` | Run from a plain terminal to bring a master online. Without a flag it shows the last master (name, harness, when it last ran) and asks one question: 1 brings back the last master by reopening its own Claude or Codex conversation (`init-agent --resume`) in the `master@<id>` seat; 2 starts a new master through the tick's launch path, primed with the seat handoff, culture, recaps and learned notes. The last master is the newest master, from the agent registry or the swarm history. When it cannot be resumed (still running, no conversation id, harness not recorded, swarm repo gone, account out of quota, resume did not start) it says why and offers the new master; it never switches silently. An unclear answer is asked again, three tries in all. `--last` and `--new` answer without a prompt; `--last` that cannot resume exits non zero. A saved launch assignment or handoff launch missing a profile, harness, model or effort takes it from the swarm config: the master lane profile (default `master`), the master affinity harness (default claude), the master model of that harness (`master-model` on Claude, `codex-model` on Codex) and the effort of its seat, `xhigh` at the front door and `high` at every other master seat. A live front door master does not stop it: the new master takes the lowest free master seat (`master-<n>@<id>`) and its own title `master <n> · <id>`, so two masters run side by side on distinct seats. A master seated this way holds no phase until the master seat count reaches its seat. A front door still `starting` or `suspect` is different: a new master starts only in a free seat within the master seat count, else the command exits non zero naming the front door ([A new master beside a starting front door](#a-new-master-beside-a-starting-front-door)). `--replace` (exclusive with `--last` and `--new`) retires the live front door master first and the new one takes `master@<id>`; a front door that will not retire starts nothing. `--last` never resumes onto a front door that is live, still `starting` or another master's `suspect` one: it says why and offers the new master. It holds the master launch lock of the swarm while it opens, and refuses while another starter holds it. The master joins the ledger as orchestrator; a closed ledger is reopened and a stopped swarm set paused. Prints the master, pane, seat and choice as JSON; a failed launch prints the reason and exits non zero. |
| `agentihooks swarm <id> <profile> up` | Run from a plain terminal to open any role or overlay profile for yourself: a base role (`planner`, `engineer`, `qa`, `cicd`) or an installed overlay whose chain resolves to one, such as `frontend`. `master` is refused (use `master up`), as is a profile that is not installed or has no base role. It opens a quota routed Claude session in a pane of the swarm's herdr space with that profile, the inbox channel loaded, the frontier model, and `AGENTIHOOKS_SWARM` bound with lane `operator` and no task. The name comes from the swarm name registry by the role's kind (`planner@<code>-<n>`, `engineer@…`, `ci@…`) and its registry entry is marked as an operator launch. It is never put in the agent registry: it claims no task, takes no lane slot, and the tick neither nudges nor retires it; the context recycle gate skips it. It answers to you in its pane. A planner plans with you and, on your accept, appends the plan as manual phases (`ledger plan phases`), publishes it (`ledger publish-plan`), adds tasks to those phases, tells the master by inbox and ends with `swarm <id> exit`. The ledger records who appended each phase (`added_by`), and a planner holding no plan task may add tasks only to phases it appended. Other roles work with you and exit when you say so. Prints the name, pane, profile and role as JSON; a failed launch retires the name, prints the reason and exits non zero. |
| `agentihooks swarm <id> agent-up <profile>` | The same launch as `<id> <profile> up`, in its parser form. |
| `agentihooks swarm <id> exit` | An agent launched with `<profile> up` retires its own name and ends its session. Any other name is refused. |
| `agentihooks swarm <id> expert template` | Print the mission template: the line `# Mission: <title>`, then the sections The operator's words, The problem, Evidence, What to deliver (numbered from 1) and How to report. A master fills it and saves it as a file before it starts a lineage. |
| `agentihooks swarm <id> expert start <mission file> [--effort medium\|high\|xhigh]` | Master and operator only. Saves one hard task or problem in the validated mission and atomically opens a lineage within `AGENTIHOOKS_EXPERT_AGENT_CAP` (default two), running and waiting together. Refusal names the lineages holding the places. Effort defaults to `AGENTIHOOKS_EXPERT_EFFORT_MAX` (high), and supported higher efforts are clamped for starts, stored lineages, resumes and handovers. Invalid configuration reports the reason and uses high; `max` starts stay refused. The next eligible pass launches the expert on Claude Code and Fable, oldest first within the cap. |
| `agentihooks swarm <id> expert status [<lineage>] [--json]` | Prints cap, places taken and effort limit with each source, then running lineages oldest first or the named lineage, its state, effective effort, occupant, mission and launch failure or wait. JSON returns `policy` and the `lineages` list, including when no lineage is open. |
| `agentihooks swarm <id> expert stop <lineage> --note "<why>"` | Master and operator only. Ends a running lineage and records the note, who ended it and when. An empty note, an unknown lineage and a lineage that already ended are refused. |
| `agentihooks swarm <id> expert cannot --note "<report>"` | The occupying expert reports why it cannot go on. Ends the lineage, reports to the front door and frees its place, with durable closing retries. Successful work still requires `expert complete` and accepted mission proof. No next mission, rest or wake follows either terminal result. |
| `agentihooks swarm <id> expert mission [<lineage>]` | Prints the line that names the mission, its address then its title, and the saved text. An expert reads the mission of its own lineage and is refused any other; the master and the operator name the lineage. A saved text that is gone or no longer matches its address is refused. The address is a handoff Read first address: `mission:<swarm>/<sha256>` resolves while the swarm holds that text. |
| `agentihooks swarm <id> expert complete <proof file>` | The expert that works a running lineage only, from its own session. Checks the mission proof: the line `# Mission proof`, then the sections Mission, Deliverables, Validation, Smoke tests, Regression tests, Semgrep rules, Feature map and Open items, each once, in that order and not empty, and `<!-- mission complete -->` as the last line. Mission opens with the mission line that `expert mission` prints. Every deliverable of the mission is named once, by a Deliverables bullet that starts `D` and its number, and Deliverables holds no other bullet. Each of the five sections from Validation to Feature map holds at least one bullet. Every bullet of those six sections shows its evidence (a link, a run, a commit, a command in backticks): a bullet labelled hypothesis is refused and the word proof alone shows nothing. Open items is `None`. Every pull request linked under Deliverables is merged. The proof holds no file paths, line numbers or credential values. A proof with a fault is refused with every fault named, and nothing changes. A proof that passes ends the lineage as `complete` and saves the proof with it, tells the master, writes the seat recap, finishes the expert and settles its inbox; run again with the same proof, it finishes what a failure cut short. Over the context limit the hard gate still lets an expert run it, so a mission that is done ends on its proof instead of a handoff. |
| `agentihooks swarm <id> expert proof <lineage>` | Master and operator only. Prints the mission proof the lineage ended on. A lineage that holds none is refused. |
| `agentihooks swarm <id> remove` | Delete a swarm with no agents left: its records and its watch and action counts, so a swarm created again under the same id starts from zero. A swarm whose restore ended part way, which can happen only with the swarm keys in NATS records, is removed with its agent rows unless one of those agents is still live. A removal that lost its five minute lease, because it stood still or the swarm was restored meanwhile, stops and deletes nothing more. Run it again to finish it. The command prints what it keeps: seat memory, inbox mail, the used agent names, the fencing epoch, archived executions kept as single records, the snapshot files and the ledger. |
| `agentihooks swarm <id> snapshot` | Write `~/.agentihooks/swarm/<id>/snapshot.json`: the swarm's Redis keys (config and template, agents, claims with their lease, handoffs, name counters), its seats with their history, recaps and learned notes, its culture, the inbox items, pending sets and histories of its seats and agents, a copy of the ledger and each agent's worktree path. |
| `agentihooks swarm <id> restore [--from FILE]` | After a reboot or a lost Redis: refuse while any agent of the swarm is live, write the newest snapshot back (manual, stop or automatic, by the time it was taken; `--from` names an older file) and leave the swarm paused. Each agent with a conversation id, its worktree still on disk (the master: the swarm repo) and its account not out of quota is relaunched through `init-agent --resume` into its own conversation, with the same pane name, seat, task and account (`--route`) on its lane's current model and effort, never the recorded one (a Claude master on the `master-model` setting, every master at the effort of its seat); it counts as resumed only once herdr shows that conversation on the new pane, and its first message tells it to re-read its task folder and the ledger before acting. Every failed resume retains its seat and task as awaiting decision. The tick never starts a fresh replacement until the master or operator chooses Fresh on the page or runs `restore-decision`. Resume retries the old conversation; a failed retry keeps the decision open. Each agent's outcome, resumed or awaiting decision with the reason, shows as a `restored` line in `status`, under `restored` in `status --json` and in the Last restore list of the ledger page swarm panel. The ledger copy is written back only when the ledger file is gone. |
| `agentihooks swarm <id> restore-decision AGENT resume\|fresh` | The master or operator chooses how an awaiting seat returns. Resume retries the saved conversation; fresh explicitly permits a new successor. The Last restore list offers the same two controls. For a Kubernetes worker attempt the controller applies the choice on its next recovery pass; see [Fenced restore decisions](../swarm-v2/checkpoint-restore.md). |
| `agentihooks swarm <id> confirm-handoff TRANSFER --next TEXT` | A live successor confirms that it read the handoff and its first Next action. Continuity remains pending until that confirmation; binding independently records live seat occupancy. Both appear in Handoff outcomes on the page and in `status --json`. |
| `agentihooks swarm <id> status [--json]` | Config, task counts, when the last automatic snapshot was taken (`snapshots  last automatic snapshot 2026-10-05 13:15 UTC  every 30 min  kept 4`), one row per agent with its [transport capabilities](#transport-capabilities), and the health findings. An agent's model and effort are what its running session last reported (the Claude status line, a Codex hook) once that differs from the launch, with model source `session`, so a manual `/model` or `/effort` switch shows on the next tick. It also prints the host room (`host room 3: <reason>`, or `host room None: <reason>` when capacity is unavailable; see [Local host room](#local-host-room) and [Deployed host capacity](#deployed-host-capacity)) and, when the last spawn pass stopped at that room, the hold (`holding spawns: host memory room 3, 3 spawned since it was granted: <reason>`). The host room gates every spawn in manual and auto scaling after the quota seat check; master seats pass it, as they pass workstation admission, though each master launch still counts against the room. Spawns from every swarm on the host count against the room from thirty seconds before it was granted, since a new agent takes that long to show in a reading; a room held between the load watermarks keeps its first grant time, so spawns made under it keep counting. An unknown host lets spawns pass and keeps the last known room for the next reading. An operator's own master start and restore relaunches after a reboot are not gated. |
| `agentihooks swarm <id> autoscale [--fixture <file>] [--json]` | Read only: the autoscale decision (lane ceilings, pending raise, host room and reason) and the local slots, the smaller of `local-max-agents` and this machine's hive `max-agents` (`local_slots` in `--json`), for the live swarm, or for a fixture of accounts and host readings. It never refreshes quota or writes the stored decision; `applied` is false when the swarm runs manual scaling; the preview then leads with the configured caps in force, cut to `max-agents` (`caps` in `--json`) and names the ceilings automatic scaling would hold after them. Under manual scaling `status` shows the same caps, and preemption and the claim queue heads read the configured ones, never the caps of the last stored quota decision. `swarm create` stores `scaling=auto` and prints it, caps given at create included, so a new swarm's lane ceilings follow free quota seats, host room and ready work; a master keeps it on and reads this preview with `agentihooks balance` before stating capacity. In deployed mode it reads the Kubernetes worker namespace or reports why host room is off; see [Deployed host capacity](#deployed-host-capacity). |
| `agentihooks swarm <id> names [--json]` | The swarm code, its herdr space and every agent name the swarm gave, each with its type, number, session id and spawn and retire times. |
| `agentihooks swarm <id> acting` | Read only: one line with the master seat that acts as front door, the epoch of its record and since when. With no stand in open that is `master@<id>`. While one is open the line names the hive it stands in for and whether the duties are on their way back, and `status` prints the same line. The record keeps its last 100 changes. It opens when the workstation goes; see [When the workstation goes](hives.md#when-the-workstation-goes). |
| `agentihooks swarm <id> launches` | Read only: a JSON list with each current agent's `agent`, acknowledged `hive` and `launched_at` in epoch milliseconds and its `source`, ordered by agent name. Reads the public events interface; an acknowledged start has source `acknowledged start`. A worker whose acknowledgement is missing or names another execution has null hive, launch time and source. A master, slave, dispatcher or expert seat writes no acknowledgement, so without one its row comes from its own agent record, its hive or runtime target host and its launch time, with source `seat record`. Reconstructed starts use the event timestamp when no launch timestamp is recorded. A failed read exits nonzero without printing a partial report. |
| `agentihooks swarm <id> tasks` | Read only: one JSON document, `{"tasks": [...], "freezes": [...]}`, with every task row of the swarm and every focus record, as the swarm's ledger reads them. A tool outside agentihooks reads tasks and focus records through this command and names only the swarm. An unreachable ledger exits 1 with the reason on stderr and prints nothing on stdout. |
| `agentihooks swarm <id> merge-path [--hours N] [--json] [--post ITEM]` | The merge path into dev of the swarm's repository over the last N hours (default 24): merges an hour, Tests runs per merge by event, cancelled head runs, reruns, enqueues, queue removals by cause, head failure rate, failed queue runs, queue cycle, standard jobs per queue run, open ready pull requests and lead time. A window GitHub cannot list in full is refused, never undercounted. `--post` writes the plain line as a ledger comment on ITEM. |
| `agentihooks swarm <id> set max-eng-agents=N max-ci-agents=N max-plan-agents=N max-review-agents=N` | Change the caps; `swarm <id> max-eng-agents=N` also works. Under automatic scaling a cap you set is a ceiling autoscale never passes: an eng or ci cap holds all four lanes, a plan or review cap alone holds its own lane. A held plan cap of zero still gives one planner while plan work is ready. Two places hold a lane at its cap, and neither stops a running agent: hub admission holds the offer before the task is claimed, as `30 of 30 ci agents`, and a hive leaves the offers of a full lane in the queue. Both count every live agent of the lane on every hive, those still starting and those that wait on a check or a reply included. A handed off or urgent task still gets its place in a full lane: the place its predecessor left, or the one an agent gave up for it, is kept for that task for ten minutes. |
| `agentihooks swarm <id> set max-agents=N` | The only swarm wide cap: agents per swarm, masters and slaves included; master and slave starts stay exempt. Default 0, no cap; the ledger's set action takes 0 to 50. The capacity decision, the launch, hive and hub checks and preemption read it live, so a change holds from the next read and stops no running agent. The decision keeps the sum of the eng, ci, plan and review limits at or under it in every scaling mode, `manual` included: running agents keep their place first, then one planner seat while plan work is ready, then urgent work, ready work and spare room up to the lane caps. Automatic scaling, `auto` and `quota` alike, computes its ceilings inside the same total. A launch past it is refused as `swarm max agents`. A hive whose swarm is at it starts nothing and leaves the offer queued. Hub admission holds an offer past it before the task is claimed, as `40 of 40 agents in the swarm`, and counts agents still starting on every hive. At or above the total, no dispatcher, expert successor, engineer, CI or planner starts and preemption asks nobody to hand off. Waiting seats retain their handoff and mail and report the count in one status line. When room opens, waiting experts hold no worker place; claimable tasks with waiting handoffs are served oldest first, then other tasks. `0` means no cap in any of them: free quota seats and host room alone bound automatic scaling, and the lane caps you set bound manual scaling. `swarm status` shows it as `max agents N` beside the lane caps. |
| `agentihooks swarm <id> downscale N [--force]` | Operator, master or front door slave only. Sets the swarm wide cap; without `--force` it asks nobody to leave. Force asks excess live workers once to push, write Handoff v2, hand off and stop: declared waits first, then lowest task rank and newest start, experts last. Masters and slaves keep their existing retirement rules; the front door never leaves. Pending successors count but are not selected. A changed cap cancels the force request. Status shows remaining departures. After 25 minutes the runtime retains work and writes a recovery handoff before retirement; when preservation cannot be confirmed the agent remains held. Handoffs wait for a place inside the cap. Zero means unlimited. |
| `agentihooks swarm <id> set scaling=auto\|manual\|quota` | Who sets the lane ceilings. `auto` (the default) computes them each tick from free quota seats, host room and ready work. `manual` holds the lane caps you set, except that a plan cap of `0` counts as `1` while plan work is ready and no lane holds a reservation. `quota` works as `auto`, with each subscription account's sessions paced so its week lasts until its reset; see [Quota paced scaling](#quota-paced-scaling). Any other value is refused. |
| `agentihooks swarm <id> set masters=N` | The master seat count: `master@<id>` is the lead and answers the operator, `master-2@<id>` and up each own phases assigned by code. The tick launches a master in every empty seat after the lead. |
| `agentihooks swarm <id> set focus-weight=N` | Share of a lane, as a whole percent from 0 to 100 (default 50), past which the dispatcher stops sorting focused tasks first. Claims ignore it: focused tasks take every free seat while any is open. |
| `agentihooks swarm <id> set lane-weights=60,20,20 lane-1-intent=TEXT` | Operator, a master of the swarm or the slave of its front door only; see [Who sets a lane](#who-sets-a-lane). The shares of swarm lanes 1, 2 and 3 (default `60,20,20`): three whole numbers from 0 to 100 that add up to 100, with lane 1 above 0. `lane-1-intent`, `lane-2-intent` and `lane-3-intent` each hold one line of text; an empty value clears it. `swarm status` prints the weights and each intent. The hub's offers and the dispatcher's queue read them on every pass and hand each free seat to the lane furthest under its share of the live worker agents; see [Offer order](hives.md#offer-order). No working agent is stopped for a share. |
| `agentihooks swarm <id> set class.<name>.login=slots` | Operator, a master of the swarm or the slave of its front door only. The hives, the login and the Remote Control of one agent class; see [Agent class settings](../reference/configuration.md#agent-class-settings). `agentihooks swarm <id> classes` prints one line per class with what is set and what runs. A change counts for the next start of a seat; running agents stay. |
| `agentihooks swarm <id> set review-share=N` | Share of the autoscale ceiling held for the review lane while review tasks wait, as a whole percent from 0 to 100 (default 20). The review ceiling holds one seat above its live reviewers when a review harness has a free seat, never more than the waiting review tasks or the free seats of the review lane's harnesses; with no review task waiting the share goes back to the other lanes. |
| `agentihooks swarm <id> set focus-push-minutes=N` | Minutes between focus id pushes (default 60). Each push gives every live agent one information only inbox item holding only task ids: the open focused task ids the focus admits, then the open urgent and operator ordered task ids, once each. `0` turns the push off; any other value must be 30 or more, and 1 to 29 is refused. A swarm stored before the setting loads 60. |
| `agentihooks swarm <id> set merge-groups=N` | The most dev merge queue entries building or waiting to build that the merge pass queues into (default 2). Under the limit the merge pass reads the queue once per pass, only right before it queues or requeues a green released pull request, counts the pull requests it queued itself, and visits released tasks urgent or focused first, then the longest released. Each repository's queue is read and counted on its own. A full queue holds the task with the [hold line](#merge-pass-hold-lines) `the merge queue holds <n> entries building or waiting and this swarm allows <limit>` and one notice per hold. A pull request queued by hand with `agentihooks swarm <id> merge queue` is not held, and its entry counts against the limit. `0` turns the limit off. A swarm stored before the setting loads 2. |
| `agentihooks swarm <id> set masters-step=N` | `swarm create` stores 12; a swarm created before the setting loads `0` until it is set. With no `master-per` rule the master count is one plus the unfinished engineer, CI and planner agents divided by N, masters not counted: 0 to 11 agents one master, 12 two, 24 three. The front door seat `master@<id>` never retires by scaling; backend seats are `master-2@<id>`, `master-3@<id>`, launched by the same seat launcher as the first master. A smaller count waits until it stayed lower for ten minutes, and that cool off restarts whenever the wanted count rises; a rise also withdraws the retire request of a seat wanted again. The highest backend seat retires first, as `master-per` describes below. `0` keeps the `masters=N` count, and `set masters=N` sets the step to `0` unless the same command sets it. The ledger page shows it beside the lane caps. |
| `agentihooks swarm <id> set master-per=N\|hive\|off` | Overrides `masters-step`. The master count follows the swarm size: one seat per N working agents rounded up, or one per hive (agents with no hive count as the local hive), with a floor of one; `off` (default) hands sizing back to `masters-step`. A larger swarm raises the count at once. A swarm smaller for ten minutes asks each extra master to hand off, and the count falls only past seats whose master has left. When an asked seat empties, its handoff and its other open items go to the lead and its retire request is withdrawn; until the count falls past it, items for its phases reach the lead. Each change rebalances phase owners and posts them on the masters channel. |
| `agentihooks swarm <id> set slave-effort=high\|medium slave-harness=claude\|codex` | The effort and harness each slave launches at: `slave-effort` defaults to `high` and never goes above it, `slave-harness` defaults to empty, the master's own harness. A slave on its master's harness keeps the master's model and account; a slave on the other harness takes that harness's default model and no account, so a Codex slave takes no claude ai login and no Remote Control. Any other value is refused. |
| `agentihooks swarm <id> set active=on\|off` | The active check of the swarm's ledger. Without it the ledger goes to the archive 8 hours after it was created and its swarm is stopped; see [The life of a ledger](../reference/ledger-write-path.md#the-life-of-a-ledger). Only the operator and a master set it, also with `--active` at `swarm init` and `create`. |
| `agentihooks swarm <id> set load-high=N load-low=N memory-per-agent=MB swap-full-share=N swap-floor=MB` | The local host budget behind host room; see [Local host room](#local-host-room). |
| `agentihooks swarm <id> set compact-limit=N` | The context limit of this swarm, in thousands of tokens: its sessions are warned, prepared and blocked by it, a running session from its next tool call on. 1 to 99 is refused. 0 gives the limit back to the computer's `AGENTIHOOKS_COMPACT_LIMIT`; see [Context recycle](#context-recycle). |
| `agentihooks swarm <id> set autonomy=LEVEL` | Set how far agents go without the operator: at `manual` and `assist`, engineers in agentihooks and agentihooks-bundle open no pull request: they push the branch, ask on the ledger task and land it on `dev` only after an operator approval line there. In a repository that takes pull requests, `manual` engineers open a draft pull request and stop for the operator, and `assist` engineers open a pull request and merge only after that line. `delegate` (default) engineers land green work on `dev` themselves in the same two repositories and elsewhere release a reviewed pull request to the merge pass with `ready`; `full` is delegate, and the master also turns follow ups into tasks without asking. Agents spawned next get it in their prompt and as `AGENTIHOOKS_SWARM_AUTONOMY`; the ledger page swarm panel shows it. |
| `agentihooks swarm <id> set master-agent=claude\|codex` | Master affinity, the master lane's `agent`. The ledger page's Capacity dropdown writes the same field through Apply. When the value differs from the live master's harness, one durable inbox order reaches the master seat: hand off with Handoff v2 and stop. The tick ends the old process before it starts the successor in the same seat on the chosen harness, with the original profile and the master model of that harness, `master-model` on Claude and `codex-model` on Codex. An unchanged value orders nothing. A failed successor launch shows on `swarm status` and the page, keeps the handoff and the seat inbox, and retries each tick. Templates, snapshots and restore carry the value. |
| `agentihooks swarm <id> set effort-min=E effort-max=E` | The effort range every lane agent starts inside, default `medium` to `high`. The classifier's pick, a lane or template effort, a resume and the `init-agent` launch of a swarm lane are each clamped into it; the levels are `low`, `medium`, `high` and `xhigh`, the same on both harnesses. Nobody runs at `max`: an effort-min, effort-max or lane effort at `max` is refused, and a launch that still asks for `max` is held at `xhigh`. Setting a lane effort outside the range is refused with the range named. The swarm panel caps row edits both ends. |
| `agentihooks swarm <id> set claude-model=M codex-model=M` | The swarm's model for each harness, default `opus` and `gpt-6.1-sol`. An eng, ci or plan lane agent with no model of its own (`auto` or empty) launches on it, and so does a lane model of the other harness, such as `opus` on a Codex agent ([Lane models on the other harness](../reference/classifier.md#lane-models-on-the-other-harness)). A Codex master launch, from `master up` or from the tick, launches on `codex-model` at the effort of its seat through the same master model choice, also when its handoff or saved launch names no model. A model the harness catalog does not list is refused. |
| `agentihooks swarm <id> set master-model=M` | The model every Claude master launches on, front door and backend, the master lane's model. While it is `auto` or empty a Claude master launches on `fable`. A fresh launch, a `master up` fill, a handoff successor, a resume after a reboot and a start on a hive all take it, whatever model the saved launch or the agent record carried. Workers keep `claude-model`, a slave on its master's harness keeps its master's model, and a Codex master ignores this setting. A model the Claude catalog does not list is refused, and a stored value from another harness launches a Claude master on `fable`. `agentihooks swarm <id> status` prints the model Claude masters launch on as `master model M` on its header line, and the ledger page shows it, read only, as **master model** beside the Claude model picker, which moves workers only. |
| `agentihooks swarm <id> set <gate>-gate=deny\|log only\|skip` | Operator or master only, for every gate: `identity`, `watch`, `subagents`, `reruns`, `intent`, `build`, `claim-stop`, `expert-stop`, `push-stop`, `one-push`, `trace-plan`, `nightwatch`, `order-expert`. The mode lives in the swarm config; the ledger page's Gates controls beside Capacity write the same field, and `swarm status` reports every gate's current mode as `gate_modes`. Inside a swarm the ledger server, the tick, `swarm trace-plan` and the gate entry point read only the config, so an agent's `AGENTIHOOKS_GATE_<NAME>` is ignored there; it picks the mode only outside a swarm or when the swarm config cannot be read. `deny` refuses the call and logs the denial, `log only` lets the call through and logs the would-be denial, `skip` does not run the check; for `trace-plan`, `deny` refuses no call: it logs each failed plan and the second distinct one blocks the task, and `skip` still runs the trace and saves its verdict, with no failure row and no block. The old names `enforce`, `observe` and `off` remain aliases. Quote a mode containing spaces, for example `"watch-gate=log only"`. |
| `agentihooks swarm <id> set nightwatch-gate=deny\|log only\|skip` | Operator or master only. The night watch runs every tick after placement and needs no master: it holds the front door master seat, the spawn path and the dev merge queue against a limit. A running swarm, not asleep, whose front door seat holds no live working master for ten minutes raises an `empty master seat` finding; ready work with no agent launched for thirty minutes raises a `held spawn` finding naming the hold, `sleep`, `host room`, `cap`, `quota`, `tick` for a hold the tick recorded itself, or `no named hold`, with its evidence; no merge into dev for an hour while the queue holds entries, or the last three merge group runs failing in a row, measured whether or not the queue holds entries, raises a `merge stall` or `merge failures` finding. A stopped swarm skips the tick, so the watch rests with it. The seat and merge checks rest while the swarm is not running or sleeps; the spawn check keeps watching a sleeping swarm and names `sleep` as the hold, because a sleeping swarm spawns nothing for ready work. A pass more than five minutes after the last one closes its alerts and starts every episode over, and a merge observation that fails leaves the merge episode and its alert as they were. The findings show in every mode. It defaults to `deny`, so a swarm whose gates name no night watch mode acts: it respawns the front door master at most three times an hour, ten minutes apart, counted the same way in `log only`, past a spent startup retry, and raises one ledger alert per episode, source `seat`, `spawn` or `merge`, closed when the condition clears; an episode logged before the switch to `deny` raises its alert on the next pass, and a second merge finding in the same episode replaces the merge alert; a merge alert also emails the operator at `AGENTIHOOKS_OPERATOR_EMAIL`, else the swarm repository's git user email, through the SMTP settings. `log only` records each would-be action in the swarm gate log instead, and `skip` runs the checks for their findings only, with no gate log row, action or alert. |
| `agentihooks swarm <id> set one-push-gate=deny\|log only\|skip` | Operator or master only. The `one-push` gate keeps an eng or ci agent's pull request to one push: it refuses `gh pr create` and `gh pr ready` until one reader sub-agent, `standards-reader` or `spec-reader`, ran for the task (Claude sessions only) and the checkout is committed and on origin, while `gh pr create --draft` stays open for the block path; it refuses a `git push` to the task branch while the task's open pull request has checks running or waits in the merge queue, unless a check is red, or no check has started and none, required or not, is pending, or no check has started on a pull request that conflicts with its base and no required check is pending. `deny` (the default) refuses the call and logs it, `log only` lets it through and logs the would-be refusal, `skip` does not run the check. To let an agent past it the operator or the master runs `agentihooks swarm <id> lift <agent> one-push`, which holds until the recorded pull request's head moves, or one hour when the task has no pull request; the operator can also type `lift the one-push gate` in the agent's pane for a one hour lift. See [One push per pull request](#one-push-per-pull-request). |
| `agentihooks swarm <id> set intent-gate=deny\|log only\|skip` | Operator or master only. `swarm pr` writes the parent intent (project overview, phase, task) into the pull request body and arms the task's intent check. On the next tick the classifier reads that intent with the pull request title, body, changed files, the task proof and the task's plan slice, resolved the way `agentihooks plan read` resolves it (phase range, plan artifact or Swarm v2 package, without the shared sections), and judges whether the phase can use the change as delivered and whether it weakens anything the phase builds; under 0.3, or a weakening at 0.5 or more, the verdict is fail, with reasons. It also asks phase fit on its own, so a fail names its criterion: a change that fits the phase but is not usable yet fails on delivery, never as a phase mismatch. Each verdict records its stage, criterion, model and definition digest. `python -m scripts.gates.intent_calibration` measures the check on its corpus of retained and control inputs. `deny` returns a failed task to its agent (claimed again, a ledger comment and an inbox item); `log only` (the default) logs the fail in the gate log; `skip` skips the check. The `intent` gate (`python -m scripts.gates intent`) refuses `gh pr merge` and `swarm done` while the verdict is fail, or pending for under two minutes; a check still pending after two minutes passes unchecked and is counted. A pass names the plan lines it judged. A task whose plan passed intent at `swarm trace-plan` opens its pull request on that pass, with no pending hold, and the tick still judges the pull request and replaces the plan verdict. Running `swarm pr` again starts a new check. A split task's halves are judged and merged one by one; see [Intent grading of each half](#intent-grading-of-each-half). |
| `agentihooks swarm <id> master move --to HIVE` | Orders the live master to hand off so its successor starts on that hive. It refuses the hive the master already runs on, a hive that is not live, and a hive hive placement would not give the master. One durable inbox order reaches the master seat; after the master's Handoff v2 the tick starts the successor through hive launch on the named hive. A master that leaves without handing off gets no pin. Walkthrough: [Master failover and master move](hives.md#master-failover-and-master-move). |
| `agentihooks swarm <id> set local-max-agents=N` | With hive placement on, an eng, ci, review, plan or dispatch spawn no hive takes runs in the local machine's herdr panes while the machine runs fewer than N worker agents across every swarm. Default 15; a swarm that stored another value keeps it. A master or slave start on the workstation is never held by N. The host room guard still refuses a spawn when load or available memory leaves no room, whatever N allows. See [Hive placement for one swarm on a local machine](hives.md#hive-placement-for-one-swarm-on-a-local-machine). While this cap holds the lane, the spawn stall finding stays clear; see [The local agent cap hold](#the-local-agent-cap-hold). |
| `agentihooks swarm <id> set placement-mode=anton-first\|round-robin placement-nodes=N` | How worker launches pick a hive. `anton-first`, the default, places by `prefer` rank, then the share of capacity in use. `round-robin` keeps the first N live hives by id that list the swarm's repo (`placement-nodes=0`, the default, keeps them all) and gives each eng, ci, plan or dispatch launch to the kept hive running the fewest agents, for load runs. Masters, qa and frontend, and tasks pinned to a hive or the workstation, keep `anton-first`. Applies on the next tick. See [Round robin placement for load runs](hives.md#round-robin-placement-for-load-runs). |
| `agentihooks swarm <id> set master-move-grace=SECONDS` | How long the hive running the master may stay without a heartbeat before the tick moves the master. Default 300, at least 150. The front door stops its own duties 60 seconds before it; see [Front door lease](hives.md#front-door-lease). Past it another live master takes the duties of a front door on its home hive; see [When the workstation goes](hives.md#when-the-workstation-goes). For every other master, and with no other master live, and while the runtime does not see the master live, the tick records a recovery handoff that names its unknowns, bumps the master seat generation, fences the old execution on that hive and starts the successor on a live hive chosen by hive placement, or unpinned when no hive qualifies. A hive that never beat, or whose record is gone, never moves its master. A returning hive terminates each fenced execution by its recorded process group before it writes its heartbeat, and claims no starts while one still runs. See [Automatic failover](hives.md#automatic-failover). |
| `agentihooks swarm <id> set snapshot-minutes=N` | While the swarm runs, a background job the tick starts writes an automatic snapshot every N minutes to `~/.agentihooks/swarm/<id>/snapshots/auto-<ms>.json` and removes the oldest past ten ([Automatic snapshot job](#automatic-snapshot-job)). Default 30; a swarm without the setting takes `AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES`; 0 turns automatic snapshots off. `snapshot.json` from `snapshot` and `stop` is separate and never pruned. The Helm chart's controller sets `AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES` to 0, so a swarm it runs takes no automatic snapshot unless it sets `snapshot-minutes`. |
| `agentihooks swarm <id> shutdown` | Before a planned workstation shutdown: takes `snapshot.json`, writes `reboot.json` beside it naming every local agent of this machine with its seat, task, conversation, profile, overlays, harness, model, effort and account, and asks each master, at its own seat also while a live slave sits beside it, to save its Handoff v2 to `master-shutdown-handoff.md` without stopping. The first tick of the next boot (a new kernel boot id for this swarm and hive) starts the herdr server and reopens each agent named by the newest of `reboot.json` and the automatic snapshots in its own conversation and seat, in the pane herdr restored for it when that pane waits at a bare shell with the agent's conversation and in a new pane otherwise, on its account when the last quota reading shows room (a reading past the freshness window counts until one of its windows resets), else on the account the router picks. An agent whose own conversation does not reopen awaits a resume or fresh decision (`restore-decision`). Hive agents are never relaunched. An unplanned power loss recovers the same way from the newest automatic snapshot. |
| `agentihooks swarm <id> set eng-agent=codex eng-model=M eng-effort=E eng-kind=K eng-role=TEXT` | Change one lane field (`ci-` likewise); the next spawn in that lane uses it. |
| `agentihooks swarm <id> save-template NAME` | Write this swarm's caps, compact limit and lane map as the user template NAME. |
| `agentihooks swarm <id> send-message TEXT` | Message to every live agent's inbox; never posts to chat. |
| `agentihooks swarm <id> verdict FINDING VERDICT [--note TEXT]` | The master, its slave or the operator judges a health finding, which nothing asks for any more: `false-positive`, `early-real`, `established`, `insufficient-evidence` or `resolved`. The finding hides for `AGENTIHOOKS_HEALTH_COOLDOWN_MINUTES` (60); after that it shows again, with its earlier verdict attached, only when its measure is above the measure recorded at the verdict. A standing `bottleneck-stage/<stage>` finding measures the stage's latest value in the unit of the writer that owns it, not how many times it fired: task hours for the stage detector, task hours in the window for Grafana alerts, minutes from push to `Gate Required` for the ci budget pass, which counts pull request Tests runs over fifteen minutes, and for a `bottleneck-stage/langfuse_account_<account>` finding the highest value to threshold ratio across that account's error rate breaches. A stage that keeps firing while its value holds or falls stays hidden after its verdict and returns once the value rises past the one judged. For example, `bottleneck-stage/merge_queue` judged `established` at 1.5 task hours stays hidden when it fires again at 1.2 and returns when it fires at 2.0. The `Fired N times` evidence line on the finding counts firings and never brings it back. Over monitoring fires past `AGENTIHOOKS_HEALTH_WATCH_MIN` (20) watch calls since the agent's last action and over `AGENTIHOOKS_HEALTH_WATCH_RATIO` (5) per action; the master, whose job is mostly watching, gets `AGENTIHOOKS_HEALTH_MASTER_WATCH_MIN` (60) and `AGENTIHOOKS_HEALTH_MASTER_WATCH_RATIO` (15). Working on drain fires when a working agent that is not idle stays on an account the quota capacity decision marks closed, or one at or under `AGENTIHOOKS_HEALTH_DRAIN_LEFT` (10) percent routing left, the quota balancer's drain line where the tick may still place work, over `AGENTIHOOKS_HEALTH_DRAIN_MINUTES` (10) after its early quota handoff warning. The `watch` gate (`python -m scripts.gates watch`) refuses the watch call that would cross the same limits, so this finding means the gate leaked; a ledger watch re-arm with no live watcher always passes. |
| `agentihooks swarm <id> blockers [list]`, `agentihooks swarm <id> blockers clear CATEGORY` | Lists this swarm's active blocker categories (error or stall kind, first and last seen, count, detail), or clears one. Fed from the tick-pass failure callback and the stale-tick watcher with no new polling; a category stuck an hour or more, still recurring in the last fifteen minutes, is sustained: the master's notice tells it to launch an expert at its environment effort ceiling, high by default until each sustained category is cleared, and the hotfix window opens only on the operator's `allow-master-coding`. |
| `agentihooks swarm <id> landings [status]`, `agentihooks swarm <id> landings stop --for 20m --reason TEXT [--repo OWNER/NAME] [--exempt NAME]`, `agentihooks swarm <id> landings exempt NAME`, `agentihooks swarm <id> landings lift` | The stop of landings, for a planned step that needs quiet. One record for the whole fleet holds its repositories (the three the panic mode covers, unless `--repo` names others), its start, its end at most 4 hours later, its reason, who set it and the agents or tasks it exempts. A live master or slave seat of the swarm, or the operator, sets, extends the exempt list of and lifts it; anyone reads it. Every landing reads it at that moment, so an agent started after it is held too: a push that writes `dev`, `swarm land`, a merge of a pull request into `dev` with `gh pr merge` or a raw `gh api` call, `merge queue` and the merge pass, which keeps the task and tries again on its next pass. The refusal gives the reason and the end time, and `agentihooks seat brief` names a stop that runs. An exempt agent or task lands; for a merge by the merge pass exempt the task, since the pass has no agent. The record ends by itself at its end time. A session with no agent name is never held, and a store that does not answer holds nobody. A pull request that already waits in a merge queue or has auto merge set is merged by GitHub, so take it out first. |
| `agentihooks swarm <id> repair RUN_URL` | Take the repair of a red Dev push round, by the link of its run. The first live agent holds it for a day, and a later one is told who does, so one hand repairs a round; once the holder left, the next one takes it. The [notices of that round](../reference/promotion.md#short-set-and-gate-start) name the holder |
| `agentihooks swarm <id> panic [status]`, `agentihooks swarm <id> panic on --fix PR_URL`, `agentihooks swarm <id> panic drop --fix PR_URL`, `agentihooks swarm <id> panic off` | Swarm panic mode: a panic holds only the swarm it is engaged on. Every failed tick step and stale tick adds one to the OpenTelemetry counter `agentihooks.swarm.errors` (attributes `swarm`, `category`) and to that swarm's one hour window; 60 of its errors in the last hour, three times the busiest measured hour, engage its panic automatically, and `on` engages it by hand, pressed only by the swarm's master or the operator. Each `--fix` is checked before panic stores it: a pull request link `https://github.com/OWNER/NAME/pull/NUMBER` or a branch link `https://github.com/OWNER/NAME/tree/BRANCH` of agentihooks, agentihooks-bundle or antoncore, whose branch, or whose pull request's head branch, is neither `dev` nor `main`; any other link, and a pull request that cannot be read, is refused with nothing stored. While it holds, that swarm spawns no agent and its master's notice tells it to launch an expert at its environment effort ceiling, high by default; the master's hotfix window opens only on the operator's `allow-master-coding`. The blocker window denies the master nothing during panic and sustained blockers, and only the other sessions bound to that swarm (`AGENTIHOOKS_SWARM`) are frozen, so sessions of other swarms and sessions bound to no swarm keep every command; the swarm's tick cancels, each pass, the queued and running Actions runs in agentihooks, agentihooks-bundle and antoncore on a branch one of its agents cut (a worktree branch on the swarm's code, `<type>-<code>-<n>`, also under a folder such as `diffcheck/`) and the `workflow_run` runs whose run name names one, except merge queue runs, release runs and release tags, a fix's merge queue commit, merge commit and merged integration branch head, and the `--fix` pull requests, sparing a fix pull request's head branch, like a fix branch link's branch, only in its own repository; a run GitHub refuses to cancel because it is already completed counts as cancelled, printed with `, already finished`, and the sweep and `on` go on through the other runs; the tick's sweep and `on` also spare, with no `--fix`, every swarm's open promotion fixer tasks (`promo-RUN-N`) and troubleshooting crew fixer tasks (`crew-STAMP-fix-N`), keeping in every panic repository the branch each records, its repository branches and the worktree branch of the agent claiming it: each swarm's tick pass records them when it reads its pass document, so a claim or a recorded branch is spared from the next pass on, drops the record when it finds none and lets it lapse fifteen minutes after the last pass that wrote it; and every other session bound to the swarm is denied `git push`, `gh run rerun`, `gh workflow run`, `kubectl apply|rollout`, `helm upgrade|install` and `argocd app sync`, also behind git or gh global options or redirections. A panic stored before panics were kept per swarm reads as the panic of the swarm its reason names (`pressed on swarm <slug>`), and that swarm's `off` clears it. A session on a registered fix branch keeps a `gh run rerun` of one run or job, a run id or a `--job` or `-j` job id with no option but `--failed`, `-d` and `--debug`, whose head branch, read from GitHub in the checkout's origin repository, is the checked out branch or its upstream on origin and a registered fix; a rerun of a run on dev or on any other branch, of a run that cannot be read, or naming no single run or job stays denied. It also keeps a `gh workflow run` whose `--ref` names that branch, and a push to `origin` whose refspecs all write that branch, read in the checkout `git -C` names; a push to another ref or remote, with `--all`, `--branches`, `--mirror`, `--tags`, `--follow-tags`, `--prune` or `--repo`, with a git global option other than `-C`, or from a checkout whose git config may route it elsewhere (a push refspec, push url or mirror on origin, more than one url on origin, since git pushes to every one, a `url.<base>.pushInsteadOf` rewrite of the push url, `push.followTags`, a push or tracking remote other than origin, or `push.default` other than `simple` or `current`), a `gh` command with `-R` or `--repo`, and any command that sets `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_NAMESPACE` or a `GIT_CONFIG` variable, stays denied. `agentihooks swarm <id> publish` pushes from its own process, so it asks the same fix branch and git config rule itself for the branch it pushes, from every session including the master's; see [publishing under panic mode](#publishing-under-panic-mode). A fix link's branch is a plain branch name, ASCII letters, digits, `_` and `-` in parts joined by single `.` or `/`, never a `refs/` path, a query or a trailing slash. It clears only at business as usual: at least 90 percent of the swarm's tick passes in the last fifteen minutes without a failed step and fewer than 15 of its errors in that window; an automatic panic clears itself, `off` clears either. `status` prints the counter by category, the threshold and the level. `on` also tells the swarm's [CI lab](../reference/ci-lab.md#control-routes) to grade the fix branches and the recorded fixer branches first, in the hotfix class, and to hold the rest of its pull request grading, printing `lab paused pull request grading except <heads>` under `lab`; `off`, and the release of an automatic panic, resume the lab only when this swarm's panic paused it. A swarm without a lab url, a host without `CI_LAB_CONTROL_TOKEN`, a refused token or an unreachable lab prints `lab not told: <why>` and the panic holds as before. `drop --fix` removes one registered fix, pressed only by the swarm's master or the operator: the panic stays on with its start, reason and other fixes, nothing is cancelled, and the lab is told the fixes left, so the dropped head loses its exception from the pause. It takes exactly one `--fix` and is refused for a fix the panic does not hold and while no panic holds the swarm. |
| `swarm tick` Grafana alerts | See [Grafana bottleneck alerts](../reference/grafana-bottleneck-alerts.md) for setup, an example and troubleshooting. Each scheduled tick reads the swarm bottleneck alert state history from Grafana through the gateway Grafana tools, with the gateway key in `MCP_KEY_GATEWAY` at the gateway endpoint in `LANGFUSE_MCP_URL`, the same encrypted path the [Langfuse summary pass](../reference/observability-langfuse.md#the-swarm-langfuse-summary-pass) uses; with either unset it reads nothing. It asks `grafana-get_annotations` for the alert state annotations of the last day, at most 1000, bounded at ten seconds; a failed read changes nothing. Nothing listens for Grafana pushes: the swarm timer install disables and deletes the old `agentihooks-alert-intake` user service. For each known `stage` on a `swarm=bottleneck` alert whose `ledger` label names this ledger, the latest transition decides: `Alerting` with a `threshold_hours` label and an `hours` value keeps one standing `bottleneck-stage/<stage>` health finding, its hours from that transition and each new firing, keyed by its time, counted once; `Normal` clears the finding its alert raised, never one in another unit; any other state changes nothing. Only the labels inside the braces and the `hours` value are read, never the alert text. The ci budget pass alone owns the `ci_overrun` finding, which the alert read ignores: it updates that finding for each Tests run over fifteen minutes instead of adding a follow up per run. A standing finding not updated for six hours stops showing. The rules live in antoncore's Grafana provisioning. Build, ci run and launch are productive work: the alert read ignores their alerts and the stage detector never raises a finding for them, though status still ranks them. The detector opens a finding only when a stage's task hours in its window pass that stage's threshold in `stage_detector.THRESHOLD_HOURS` (seat wait and review 4, quota and host hold 2, merge queue, intent fix and ci queue 1, ci overrun and launch failure 0.25). A task's claim wait starts at the latest event that made it claimable: its add, reopen or return to scope, the unfreeze or focus that admits it, its phase opening, or a dependency done. It is split into `seat_wait`, ready while every seat of its lane was busy, counting at most as many waiting tasks as the lane has seats in ready order, and `queue_wait`, every other ready instant, which raises no finding. The detector clears a finding it opened once the stage falls back under it; an alert's finding is left to its alert. Each tick, every standing stage finding over a nonzero threshold runs its remedy once per four hour window. `seat_wait` has no mechanical remedy, because the dispatcher never moves seats between lanes. At `delegate` or `full`, `launch_failure` moves the first eng or ci lane pinned to the one harness the detector saw fail to the other harness and `quota_hold` does the same for the one harness its finding names as held, which each host sample records as `held_harness` when every quota held lane is pinned to that harness; a stage whose remedy is refused or has none raises its open task titled `Bottleneck fix for the <stage> stage` to `urgent`, which the dispatcher queue orders first, and an urgent one needs nothing more. Otherwise, and for every stage below `delegate`, the master gets one proposed task carrying the hours: to add that task, or to raise the open one. Each action goes to the gate log as rule `bottleneck-remedy` with the hours it targeted and is kept as the stage's last action. |
| `agentihooks swarm <id> classify EXECUTION RULING --reason TEXT` | The master or the operator rules `lost` or `working` on an execution attempt the observer flagged for the operator under `AGENTIHOOKS_OBSERVATION_MODE=conservative`. The reason, author and time are kept on its observation. `lost` holds the attempt lost and writes the audit record; `working` holds it working until a newer loss reading (pod gone or ended, supervisor exited) flags it again, or it recovers on its own. Only a registered master record or the operator acts: any other name, an empty reason or an attempt that is not flagged is refused. `verdict` follows the same authority rule. |
| `agentihooks swarm <id> terminal EXECUTION` | For a local managed Codex execution, reopen a native viewer on its recorded thread; see [Managed Codex terminals](../reference/codex-managed-terminal.md). For Kubernetes, the operator opens the worker terminal in herdr. The command takes only the swarm and the execution: the host, the generation and the host key come from the record the controller wrote when it launched the Pod. It signs a short lived certificate with the user CA key named by `AGENTIHOOKS_TERMINAL_CA_KEY`, reads the worker namespace from the Pod policy in `AGENTIHOOKS_POD_POLICY_FILE`, writes the SSH material under the operator's own home and saves the machine in herdr. The Kubernetes path refuses a master or any agent session, and an execution with no recorded host key. |
| `agentihooks swarm-terminal setup [--antoncore DIR]`, `agentihooks swarm-terminal install` | Places the files the terminal command needs on the operator machine, with nobody copying them by hand. `setup` reads the user CA key from OpenBao `secret/agentihooks-swarm/terminal-attach` field `user_ca` with `OPENBAO_URL` and `OPENBAO_TOKEN`, and the Pod policy from the `swarm-pod-policy` ConfigMap in the antoncore checkout (`--antoncore`, else `AGENTIHOOKS_ANTONCORE_DIR`, else `~/dev/tcc-ecosystem/antoncore`). Each is checked before it replaces the previous file: an Ed25519 OpenSSH key, a valid policy. It writes `user_ca`, `pod-policy.json` and `terminal.env`, which names both as `AGENTIHOOKS_TERMINAL_CA_KEY` and `AGENTIHOOKS_POD_POLICY_FILE`, mode 0600 under `~/.agentihooks/swarm-terminal`, below the `*.env` autoload, and prints only their paths, the CA fingerprint and the worker namespace. `install` registers two jobs on this machine's agentihooks scheduler, recorded in `swarm-terminal/schedule.json`: `setup` every fifteen minutes and one herdr sync pass every fifteen seconds, whose state carries over in `swarm-terminal/sync-state.json`, and a successful `setup` resets that state's worker terminal part while keeping the saved hive machines and their outage deadlines. A hive machine unreachable for fifteen minutes while its hive is not live is disabled in herdr (`herdr machine disable`) and enabled again once the hive is live and its address answers; one you disabled yourself stays as you left it while it answers. An entry with no answer for an hour leaves the herdr list and comes back by itself, see [Hive entries in the herdr list](#hive-entries-in-the-herdr-list). `agentihooks hive remove` removes the machine and its host key at once, on this machine and, through its removal record, on every other operator machine; a live hive whose machine herdr lost is added back from its saved target and host keys. `install` removes the old `agentihooks-swarm-terminal` timer and services, and `install --check` fails while either job is missing or an old unit remains. `sync` runs one pass by hand. `setup` and `sync` refuse inside an agent session. `install` and `install --check` also run inside agent launches, because `agentihooks deps ensure` runs them through the bundle deps entry from agent launches on the operator machine; they read no OpenBao value and open only the scheduler's store. The scheduled jobs run in the scheduler runner with the env file set the operator shell loads through its agentienv block (`~/.agentihooks/.env`, its `*.env` companions and `~/.env`) over the runner's own environment, and never print a value. The scheduled `setup` takes `OPENBAO_URL` and `OPENBAO_TOKEN` from those env files only, never from the environment the runner inherited from whichever shell or agent launch started it, so a refusal names the env files to set them in. A refused setup raises a ledger alert, source `setup`, on every swarm of the store the setup's environment opens, or, while that store cannot be reached, on every swarm of this machine's own store, and a later successful setup closes those alerts. While a refused setup holds its alert and the terminal files were never placed, the sync job skips its pass quietly instead of refusing every fifteen seconds. `operator_setup.settings` reads `terminal.env` back for the service that uses the files. The workstation reads controller host key records through `scripts.swarm_v2.herdr.publications`, which opens the swarm's store with the NATS settings of the process, says why when that is refused, and keeps each worker's host key exactly as the controller recorded it at launch. |
| `agentihooks swarm-terminal drop-entry LABEL` | Takes one hive entry out of this machine's herdr list. The hive, its pods and its login stay as they are, unlike `agentihooks hive remove`. It refuses a machine the sync never saw as a hive's, and runs inside an agent session too. |
| `agentihooks swarm <id> lift AGENT GATE` | The operator or the master lets one agent past one gate for an hour, the page's lift button in the Agents table runs it. It arms the lift for that agent and writes the same `lift` row to the gate log as typing `lift the <gate> gate` in the agent's pane; the hook gates and the talk gate honour it. Each agent in `status --json` lists `gates`: every gate that denied it in the last hour and whether a lift holds. Other agents are refused. |
| `agentihooks swarm <id> cover STAGE ITEM --reason TEXT` | Marks a bottleneck stage (`seat_wait`, `ci_overrun`, `merge_queue`, or a bottleneck share such as `review`) owned by an open `phases/<id>` or `tasks/<id>`, with the reason; a spoken name such as `merge queue` is accepted, an unknown name is refused with the names it takes, and a new cover on a stage replaces the old one. A cover on a share covers every stage inside it (`review` holds `review`, `merge_queue` and `intent_fix`; `quota` holds `quota_hold`; `host` holds `host_hold`), and a cover on a stage frees its share's dispatcher seat but leaves sibling stages' remedies running. A stage with a standing finding is also taken under its exact name. While that item is open the bottleneck hunter proposes no task and takes no remedy for the stage, and the bottleneck trigger for that share does not hold the dispatcher seat open. The cover lapses and is forgotten once the item is done, out of scope, or gone from a ledger that still lists others of its kind; the stage then fires normally. The operator, the master or the dispatcher writes it; a closed or missing item is refused, and so is every other agent. |
| `agentihooks swarm <id> focus TARGET [--only] [--top\|--bottom]`, `agentihooks swarm <id> unfreeze TARGET` `[--reason TEXT] [--quote WORDS]` | Writes a focus record to the ledger's `freezes` collection, or clears one. A target is a node address (`plans/<id>`, `phases/<id>`, `slices/<id>`, `tasks/<id>`) or a selector `lane:<lane>` or `kind:<kind>`. A focus adds the target to the ordered focus queue; one the operator wrote or that carries his words holds every task outside the queue while a focused task is open (see [Focus](#focus)). `unfreeze` on a node clears only the focus on that node; a focus on a node under it stays until it is cleared. The operator writes them; the master writes them only with `--quote` carrying the operator's recorded words; the dispatcher writes them only at `full` autonomy. Every other agent is refused. A record has no end by time: it ends by `unfreeze` or by a focus that displaces it. `status` lists each active record. A Doctor swarm also follows the ledger it watches: while that ledger has a focus, Doctor tasks outside the fix phase are held and fixes pass, and its detectors keep running. |
| `agentihooks swarm <id> learned [--all] [--retired]` | List your seat's learned notes and the shared canon and insights, or every seat's with `--all`, one line each in six tab separated columns: seat, number, maturity, age, text, warrant. The age is the note's whole days since its stored `at`, marked to check before acting past 14 days and empty for a note with no stored time; the warrant column holds a canon note's warrant and is empty for every other note. A stored note that holds a tab or a line break is left out: every other note is printed, then the command ends with a refusal that names each note left out by seat and number, to be retired with `retire`. With `--retired` the listing holds the retired notes of the same scope instead, one line each in seven tab separated columns: seat, number, maturity, who retired it, why, its successor and its text. The successor column is empty for a retirement that names none, a retired note that holds a tab or a line break is left out and named in a closing refusal, and `--retired` takes no note and no `--prune`. |
| `agentihooks swarm <id> promote SEAT NUMBER MATURITY --reason TEXT [--warrant TEXT]` | Raise learned note NUMBER on SEAT (`eng-1` or `eng-1@<id>`) to a higher maturity, keeping who promoted it and why. A promotion below `canon` is open to every caller, known to the swarm or not, and keeps the name it was given; only the master, its slave or the operator promotes to `canon`, and a caller the swarm does not know is refused there. A promotion to `canon` is refused without `--warrant`, the operator's quoted words or the evidence that earned the note, and a warrant on any lower maturity is refused; the warrant is stored on the note with its whitespace collapsed. On a canon note that carries no warrant, `promote SEAT NUMBER canon` with a warrant records one, once. |
| `agentihooks swarm <id> demote SEAT NUMBER MATURITY --reason TEXT` | Lower learned note NUMBER on SEAT to a lower maturity (`data`, `note` or `insight`). The note records the step in its `demotions`: from, to, who, why and when, and the warrant it carried, which leaves the note. The command prints that step with the seat and the number. An equal or higher maturity, a retired note and a blank reason are refused. Only the master, its slave or the operator; a worker or a caller the swarm does not know is refused. |
| `agentihooks swarm <id> retire SEAT NUMBER --reason TEXT [--successor NUMBER]` | Retire learned note NUMBER on SEAT so no later occupant's opening prompt carries it; the note keeps its number and records who retired it and why. `--successor` names the live note of the same seat that replaces it, stored in the retired record and printed; a successor that is the note itself, is missing or is retired is refused. A note the instruction register supersedes records the note that replaced it the same way. Only the master, its slave or the operator; a worker or a caller the swarm does not know is refused. |
| `agentihooks swarm <id> culture set FILE` | The master, its slave or the operator only. The command hands the name its check returned to the swarm store, which refuses a write that names no caller or a caller that is none of these; the store checks the name it is handed and does not find out who is calling. The master or the slave of a Doctor crew passes for the swarm it watches, through `agentihooks doctor <slug> intervene culture` only. Replace the swarm's culture with the file's text and reindex its instruction lines. Every new occupant of every seat, the master included, reads it in its priming chain. |
| `agentihooks swarm <id> culture add TEXT` | The master, its slave or the operator only. The store checks the caller at the write as it does for `culture set`. Append one instruction line through the instruction register and remove the older lines it supersedes. Headings, blank lines and unrelated instructions keep their formatting. Gateway failure retains the new line. |
| `agentihooks swarm <id> reindex` | Master or operator only. Rebuild the instruction index for current culture lines and active learned notes in every seat of this swarm. Remove obsolete vectors and their checkpoints; print the indexed count and failures. It also finds learned notes that no read shows because their seat is missing from the swarm's learned seat index, as after bringing seat keys in from an older store: one caller at a time scans for them and adds the seats. |
| `agentihooks swarm <id> culture show` | Print the swarm's culture. |
| `agentihooks swarm <id> masters-channel say TEXT`, `agentihooks swarm <id> masters-channel read [--all]` | The masters channel (`masters.<id>`): only a session holding one of the swarm's master seats posts and reads; every other caller is refused. Posts are kept in Redis with no expiry. Each `say` post leaves every other occupied master seat an information inbox item from the poster that names the post and the read command, so the other masters receive it at their next tool call; the text stays in the channel. `read` prints the posts the seat has not read and moves the seat's cursor, which its successor inherits; `--all` prints every post. `channel_publish` and `agentihooks channel publish` refuse every `masters.` name, so no post reaches the shared broadcast file. The tick posts each master count change there. |

### Operator terminal from a clean install

Any user brings up the operator terminal setup and the herdr hive sync with these steps:

1. `agentihooks init --profile <profile>` writes `~/.agentihooks/.env` and the shell block that loads it.
2. Put `OPENBAO_URL` and `OPENBAO_TOKEN` in `~/.agentihooks/.env` or a companion such as `~/.agentihooks/openbao.env`; companions load only while `~/.agentihooks/.env` exists. The scheduled setup reads them only there; a value exported in one shell does not reach it. Set `AGENTIHOOKS_ANTONCORE_DIR` there too when the antoncore checkout is not `~/dev/tcc-ecosystem/antoncore`.
3. `agentihooks deps ensure`, through a bundle `deps.json` entry whose check and install run `agentihooks swarm-terminal install --check` and `agentihooks swarm-terminal install`, or that install command by hand. It schedules both jobs on this machine's agentihooks scheduler and starts the scheduler supervisor.
4. `agentihooks swarm-terminal install --check` exits 0 once both jobs are scheduled. The setup job places the files within fifteen minutes; run `agentihooks swarm-terminal setup` once by hand to place them at once. A refusal shows as a ledger alert naming its cause.

### Hive entries in the herdr list

The herdr sync keeps the hive entries of `herdr machine list` true on every machine where `swarm-terminal install` ran:

- **No answer for an hour:** the entry is dropped with `herdr machine remove`, whether it was on or off. Only time in which this machine reaches the hub counts: two passes that both reached it, at most five minutes apart. A lost network or a sleeping machine adds nothing, and a restart keeps the time already counted.
- **A hive that now runs as one pod:** the entry of the missing pod is dropped at the second pass it stays silent, if the sync saw both pods before.
- **The return:** a dropped entry keeps its label, address, session and host key in `~/.ssh/swarm-terminals/dropped-hive-entries.json`. While its hive is live, the sync tries it every five minutes and adds it under the same name once it answers, turned off if you had turned it off. It is forgotten when its hive is removed, or after thirty days.
- **A live hive with no entry:** it is added under its hive code when its pod reports an address whose host key this machine already trusts.
- **By hand:** `agentihooks swarm-terminal drop-entry LABEL` drops one entry the same way, so the entry of a hive that lives is back about five minutes later. To keep a living hive out of sight, use `herdr machine disable` instead.

Your own machines are never asked, turned off or dropped.

Every two minutes the same scheduler runs the screen watch. It has no key agent, so it reads the pods of a hive with `kubectl exec`, found by the label of the saved herdr machine, and needs the right to list pods and to run a command in them. Every other machine, and every close or reopen of a screen, goes through ssh with a key that works without an agent. When the master cannot be told, because the notice fails or the list of swarms cannot be read, the finding `dead-pane-notice` names the cause and the notice is sent again on a later pass; `agentihooks swarm-terminal pane-history` prints the incidents of the last day. Each machine's watch keeps its findings under its own name; `agentihooks swarm <slug> status` joins those of the last five minutes by kind, counts each pane or machine once and names the machines that saw it.

For hive ownership configuration, targeted questions and follow ups, worker browser limits and G10 evidence, see [Two masters across two hives](../swarm-v2/two-hive-proof.md).

For the startup log and exit reason a refused worker Pod leaves after removal, see [Refused worker startup diagnostics](../swarm-v2/startup-diagnostics.md).

For grouped CI stage counts, worst times, run links and report retention, see
[Standing CI budget report](../ci-timing.md#standing-ci-budget-report).

### Who holds the scheduler

The seat crons fire under a lease held only while one is due. `agentihooks cron holder` prints one row for this
computer's schedules and one per swarm: the machine that holds the lease, the front door seat it is held for, and until
when, or the last holder and when it let go. The workstation failover check reads the same record, and its required
duties are the standing seat crons themselves.

### A repeated seat cron text

A session gets the whole text of a seat cron once. While the text stays the same, each later firing arrives as one line
with the cron's name, that it is due now, and `agentihooks msg read ID`, which prints the whole text. A compaction, a
changed text or a new occupant brings the whole text again. The stored message always keeps the whole text, every firing
is answered or closed as before, and messages of agents and of the operator are never shortened.

### Overdue progress email

When the progress email is on and no email went out 30 minutes after the due check that should have sent it, the front door
master gets one inbox item for that email. The email's state is one record per repository in the swarm store, so the
scheduler of any computer that serves the swarm's seat crons reads the same one, once a minute; see
[`agentihooks progress-email`](../reference/cli-commands.md#agentihooks-progress-email).

Only the master seat that acts as front door and its slave seat are told to send. While another master stands in, the
old pair gets no and refused, also between its lock and its send, so the email still goes out once.

The next email is due one cadence after the check that sent the last one, so the minutes a send takes never move the
email to a later check.

The same step asks the front door master for a copy of the doc the email is built from, 15 minutes before the due check
that sends it and once per email. Only a master holds the Google sign in; the sender reads the copy from the swarm store,
so it needs none on its machine.

The due check itself is a seat cron whose text names no folder of one computer: it runs `due_check.sh` of the skill
`swarm-progress-notification-email` in the session's own home with the repository's name. Every computer writes the same
text, and a front door join or a swarm start replaces an older one, so one timer stands.

### Task completion check

Every 30 minutes, paused or not, a seat cron has the front door's slave check that the swarm's tasks are really
finished; with no slave seated the item goes to the master. What a round keeps is in the swarm store, so a slave on any
computer goes on where the last one stopped; [`agentihooks duty-state`](../reference/cli-commands.md#agentihooks-duty-state)
reads and writes it:

| Kept | Holds |
|---|---|
| `list` | What is worked on, one address per line: headings of a Google Doc, a ledger or a task in words. The master and the slave add and remove lines freely |
| `report` | The last report, one line per task |
| `log` | One line per round, with its time, agent and computer |
| claims | The round and each task being checked, so no two reviewers take the same one; free again after 30 minutes |

The resource check, a seat cron at minutes 27 and 57, keeps its `readings` the same way. A computer that still has the
files these duties once used, in `completion/` and `master/` under `~/.agentihooks/swarm/<id>/`, brings what they say over
once, while the store holds none of it.

The slave starts `task-completion-reviewer` sub agents side by side, up to five with at most 20
tasks each, those checked longest ago first. They are told to read only
and to look for the proof themselves. A task is not done, half done, done (on main and released) or proven (seen
working), and only a proven task leaves the check. A task that is not proven and has nobody on it, or has not moved, is
a message to the master first, a held time limit the second time, and the third time part of one mail a day to the
operator. A task that could not be checked, or only waits for a rare event, stops at the first message. A ledger task
that only waits its turn is counted, not poked. With no unproven task the round only logs "no task pending".

Any session can start the reviewer by hand, a quick swarm included. A Google Doc needs the `gws` command signed in on
that host.

### Run window

An operator sets an autonomous run window with `agentihooks swarm <id> set window-start=now|<UTC time such as 2026-10-25T00:00:00Z> window-minutes=N`; `window-start=off` clears it. A window needs both values. The `set` output reports its `window` as start, end, elapsed and remaining minutes; it is the command that reads the window back. Only `swarm set` writes the window: the tick never extends or clears it.

Each tick with an active window records elapsed and remaining minutes in the swarm's `run-window` record. When thirty minutes or less remain before the cutoff, the master seat gets one inbox item naming the cutoff; a first tick after the cutoff sends none. At the cutoff the tick publishes once per window a final handoff as a Handoff v2 body: window bounds under Intent, task counts by state under Done, each agent in flight with its task under Stopped at, the next step, and each in flight task under Read first. It goes to the watchdog inbox address and a short notice goes to the ledger. Claims continue at the cutoff; no agent is asked to hand off. The alert and the watchdog item carry one stable id per window and are recorded after they are sent, so a failed tick retries without losing or repeating them.

### Templates

A template is a JSON file: a `name`, a `compact_limit`, optional `links`, an optional `autonomy`
(`manual`, `assist`, `delegate` or `full`; empty means `delegate`) the swarm is created with, and `lanes` with one entry per lane. Worker lane templates are `eng`, `ci`, `plan` and `review`; `master` configures the master. The `plan` lane defaults to the `planner` profile and has its own cap, names `planner@<code>-<n>` and seats `plan-<k>@<slug>`. A swarm without planner tasks starts no planners. A Claude planner starts in plan mode (`--permission-mode plan`; `agentihooks claude` then passes `--allow-dangerously-skip-permissions`, since `--dangerously-skip-permissions` would override the named mode) and leaves it with no pane prompt: the PermissionRequest hook allows its `ExitPlanMode` with the plan as the updated input and sets the session back to bypass, because Claude Code keeps the proceed prompt for a bare allow and would otherwise fall back to manual mode. No review follows: engineers claim the tasks the planner adds. Codex has no launch flag for plan mode, so a Codex planner launches under a `planner` permissions profile instead (`-c permissions.planner=…` with `-c default_permissions="planner"`): it extends `:read-only`, turns network on and grants write only to the ledger folder (`LEDGER_DIR`, default `~/development-ledger`), `~/.agentihooks/swarm`, `~/scratchpad`, the ledger exports folder, the launch checkout's git common dir, the worktree root (`WORKTREE_ROOT`, default `~/dev/worktrees`) and the launch temp folder. The checkout working tree stays read only while `agentihooks ledger`, Redis calls, `wt.sh new` and temp files work; `ledger task add` needs the ledger folder because it takes a lock file there. The managed agentibrain server carries `default_tools_approval_mode = "approve"`, so brain tools answer under approval `never`. The `trace-plan` and `build` gates stay the second line. Per lane:

| Field | Meaning |
|---|---|
| `role` | Replaces the lane's default role text in the agent's opening prompt; empty keeps the default. |
| `cap` | The lane cap the swarm is created with. |
| `profile` | The profile name recorded for the lane; review defaults to `reviewer`. |
| `agent` | `claude`, `codex` or `auto`; `claude` and `codex` always spawn that harness; `auto` takes the harness of the account the session rotation picks: the eligible account with the fewest live sessions and at least 5% of its week left. Codex is one more account in the rotation, judged on its week alone with the top band. |
| `model`, `effort` | Passed to init-agent for the lane's agents. An `auto` effort on an eng, ci or review lane takes the model pick inside the task's size and rank band (see the classifier reference); elsewhere `auto` keeps init-agent's default, `medium`. A model of the other harness, such as `opus` on a Codex agent, launches on the swarm's model for the agent's harness with the lane's effort ([Lane models on the other harness](../reference/classifier.md#lane-models-on-the-other-harness)). The master lane's `model` is the `master-model` setting: a Claude master launches on it, on `fable` while it is `auto` or empty, and a Codex master ignores it and launches on `codex-model`. The master lane's `effort` is ignored on both harnesses: the front door master launches at `xhigh` and every other master at `high`. |
| `kind` | The kind written to a task of this lane that has none when the tick claims it; `auto` writes nothing. |

The `review` entry defaults to cap `1`, profile `reviewer` and kind `review`, also for a swarm created without
a template. Existing swarm configurations without `max_review` load a review cap of `0`; autoscale preserves that
cap while sizing the other worker lanes unless review tasks wait or a reviewer is live.
`swarm <id> set max-review-agents=N` raises the stored cap. See
[Review lane configuration](../reference/swarm-review-lane.md#configure-a-new-swarm) for a template example, new
swarm usage, the review cap setting and the lane's limits,
[Pin the review harness, model and effort](../reference/swarm-review-lane.md#pin-the-review-harness-model-and-effort)
for a Codex reviewer at xhigh, and [Reserved review share](../reference/swarm-review-lane.md#reserved-review-share)
for the seats autoscale holds for review.

`links` is a list of `{"from", "to", "kind"}`. `from` and `to` name a seat (`eng-1`) or a lane (`eng`,
`ci`); `kind` is `delegates-to` or `can-observe`. A swarm created from the template keeps them. When it
has any, a sender holding one of its seats may `msg send` or `swarm say` to another of its seats only
along a `delegates-to` link; a `can-observe` link refuses the send and names why. Either kind lets the
sender read that seat's items with `agentihooks msg inbox --of <seat>`. The operator, the master, a
sender holding no seat, and a swarm without links are never restricted.

Built-in templates (`default`, `codex-ci`, `codex-only`, `claude-only`) ship with agentihooks.
`codex-only` and `claude-only` pin `agent` on the eng, ci, plan and master lanes, so every seat runs on
one harness; a Claude only profile on a `codex-only` lane is refused with its reason. Where nothing pins a
harness, a launch takes the harness with an open seat, and with no open seat on either harness it is
refused rather than defaulting to Claude. A task whose profile is `frontend` takes an open Claude seat
first and a Codex seat only when no Claude seat is open, both in the quota plan and in the spawn rotation;
a pinned lane or a saved harness still wins. User templates live in
`$AGENTIHOOKS_HOME/swarm-templates/` and win over a built-in of the same name. `create --template` stores
the template name and lane map in the swarm config.

A profile is Claude only when a layer of its own chain enables a Claude plugin that has no Codex
replacement; role default plugins and the bundle global layer never count. The replacements are:

| Claude plugin | Codex replacement |
|---|---|
| `mattpocock-skills` | the installed plugin's own skills |
| `frontend-design` | a `frontend-design` skill in a chain layer's `.codex/skills/` (the bundle's `frontend` profile ships one) or fetched into `~/.agentihooks/codex-skills/` |
| `impeccable` | the `impeccable` skill fetched into `~/.agentihooks/codex-skills/` by the bundle's `impeccable-codex` dependency |
| `playwright` | the swarm browser MCP, which every base role chain carries |

The Codex render copies each replacement into the profile's Codex `skills/` folder and records it in the
render stamp, so a later fetch re-renders the home. A plugin with none of these keeps the profile on
Claude, and a `codex-only` lane refuses it.

A swarm is in one of five states: `running`, `paused`, `stopping`, `stopped`, `drained`. It drains when no
task is left to start and returns to `running` when a new task opens. Lowering a cap never kills work; the
count falls as agents finish.

Agent commands take the agent name from `--as` or `AGENTIHOOKS_AGENT_NAME`:

| Command | Effect |
|---|---|
| `agentihooks swarm <id> issue URL` | Record the task's GitHub issue, where the repo has issues; without them the ledger task is the spec. |
| `agentihooks swarm <id> pr URL` | Record the task's pull request, its head branch and that branch's repository (`branch_repo`); the task moves to `pr`. It refuses, with no ledger write, a pull request whose body closes an issue (`Closes`, `Fixes` or `Resolves #n`) that neither the task nor a group member records as its issue or names in its description as `#n` or the issue URL, because the swarm closes every issue the body names once the pull request merges. Drop the closing keyword from the body, or record the task's own issue with `swarm issue` first. A `--prerequisite` pull request that leaves the recorded pull request in place is not checked. `agentihooks api task set ID pr_url=URL` is a raw field edit that reads nothing from GitHub, so it records a pull request without this check. |
| `agentihooks swarm <id> merge queue\|dequeue\|state URL` | Queue a pull request into `dev` on the merge queue at its current head, take it out of the queue, or report its state, head and queue entry as JSON. `queue` reads the required checks of the pull request's own repository from its `dev` branch rules and protection and refuses unless every one passed on the current head (`required checks on the current pull request head must pass before queueing`). Where neither names a required check and a workflow file at the head declares the `Gate — Required` job, it grades that gate instead and refuses with `the repository's own gate Gate — Required must be green on the current pull request head before merging; <why>` until the gate is green on the current head; a repository that declares no gate merges without that wait. It then enqueues that exact head with `expectedHeadOid`. It never merges `dev` into the branch or updates it, whatever changed on `dev` since the checks ran: the merge group runs the unit suite on the head merged with the newest `dev` ([Delivery tiers](../reference/delivery-tiers.md#entering-the-merge-queue)). When GitHub reports more changed files than `AGENTIHOOKS_CODEREVIEW_FILELIMIT`, a count that can come from an old base, the command compares the head with current `dev` and refuses only when that comparison lists more files than the cap or fails. A repository with no merge queue on `dev`, such as antoncore, gets a squash merge instead, only for a ready pull request with a review decision of none or approved: the command waits up to ten minutes, polling every fifteen seconds, for the required checks to pass, read from the check rollup where the token can read it and otherwise from the pull request merge state (`CLEAN`, `HAS_HOOKS` or `UNSTABLE`), because the hive GitHub App token cannot read check results on a private repository. The merge state never stands in for a declared gate: when no required check is named and the gate's checks cannot be read, the command refuses. It then squash merges the observed head through the same token and reports the `merge_commit`; a merge refused with `Resource not accessible by integration` names the pull requests write permission the GitHub App token needs. The direct squash merge appends no queue journal record. The tick's merge pass checks once and never waits, and its checks wait still reads the check rollup. A pull request already in the queue returns its state without another check or enqueue. The pull request can live in any repository the caller's `gh` reaches, such as agentibrain-kernel, and joins that repository's own queue ([Pull requests in other repositories](../reference/delivery-tiers.md#pull-requests-in-other-repositories)). It goes through `gh api graphql` and `gh api`, so any `gh` with `gh api` works; queue and dequeue run for a swarm worker on a pull request its task names (final, split half, `--stage` or `--prerequisite`) or on one no task names whose head is one of the worker's own worktree branches (`<agent>` or `<agent>-N`), read from GitHub only in that case; another task's pull request is refused, and refuse a pull request into any other base. The master seat may `queue` only through a route in [How the master queues a pull request](#how-the-master-queues-a-pull-request), and `dequeue` refuses it. Each queue and dequeue appends a record with the queue before and after to the [queue journal](../reference/delivery-tiers.md#the-queue-journal). A new `queue` entry whose task is urgent or focused then gets merge priority by code, reported under `priority` in the output ([Automatic priority on queue entry](../reference/delivery-tiers.md#automatic-priority-on-queue-entry)). A pull request whose body declares a staged pair is refused until its proof is complete on the exact heads ([Staged compatibility before admission](#staged-compatibility-before-admission)). |
| `agentihooks swarm <id> merge release URL` | Give the word a held pull request waits for. Only the seat the task's `merge_hold` names, a master or the operator may run it. It clears the hold and records the seat, who released it, when and the pull request in the task's `merge_release`. See [Held for the word of a seat](#held-for-the-word-of-a-seat). |
| `agentihooks swarm <id> prepare` | Set `--repositories /absolute/repo,/absolute/other` when adding a task, or `task set <task> repositories=/absolute/repo`. Use that explicit `repositories` list of local repository paths; without it, take the checkout the task names (see [Repository configuration and failures](#repository-configuration-and-failures)), else report that the swarm repository is the default. Repository names in the description do not select repositories. The worktree carries the name of the agent it is prepared for, also when the environment names no agent. Create or reuse one worktree per repository from its own `dev`, with a recorded continuation branch scoped to that repository. Return each worktree and branch. |
| `agentihooks swarm <id> publish [--via lab [--direct]] --message TEXT -- FILE...` | Use the repository of the current task worktree; from a primary checkout, resolve the sole task repository or require a worktree selection when several are declared. Stage only explicit repository relative files, commit, run that repository’s `scripts.ci_prepush` gate, then push and retain its branch separately from other task repositories. When no listed file changed and the selected remote branch already matches `HEAD`, it skips the commit, gate and push; see [publishing unchanged files](#publishing-unchanged-files). Otherwise the result names the gate. A repository without that module uses the named [AgentiHooks touched Python fallback](#fallback-gate-for-repositories-without-their-own): lint and format on changed lines, size and complexity on touched functions and changed files, in changed Python files since its own `origin/dev` merge base, without agentihooks baseline files or local tests. Unrelated tracked changes are refused before staging; unrelated untracked files are preserved. A failed stage stops publication and names the next command. Repeat the command after fixing a failure; an already committed head is graded again without an empty commit. Protected branches and tasks owned by another agent are refused. While a panic holds the swarm, a due push is refused before the gate unless the branch it writes is a registered fix of the worktree's repository; see [publishing under panic mode](#publishing-under-panic-mode). `--via lab` grades the committed head on the CI lab's `refs/grade/<task>` before origin and pushes origin only on a green grade; `--direct` pushes origin as soon as the lab accepted the head; see [publishing through the lab](#publishing-through-the-lab). Tests run in CI. |
| `agentihooks swarm <id> land` | Land the task worktree on `dev` in agentihooks and agentihooks-bundle: fetch, rebase on `origin/dev`, prepush check, `git push origin HEAD:dev`, and again when `dev` moved, at most five attempts. A retry checks only what the new commits can have changed; see [landing check](../reference/prepush-gate.md#landing-check). An expert claims no task and lands its own worktree, named after it, or the one an earlier expert of its lineage left when it runs the command there. Before every push the command reads the task's claim again, or for an expert that the calling session is that expert and holds the seat of its running lineage, and asks the guards that judge a typed push: panic, branch, prepush, `quiet` and `one-push`. It never forces a push and only writes `dev`. A rebase conflict is named by file and the worktree returns to its own head; a red check names each stage that failed and shows what that stage printed; a push refused while `dev` stood still prints GitHub's reason; Python that `dev` gained and that touches the landed code asks for a green [type proof](../reference/prepush-gate.md#type-proof-notice) of the rebased tree and prints its commands; none of them lands anything. A changed fresh session check also requires a green run of the whole fresh session test while its [hold is live](../reference/prepush-gate.md#fresh-session-checks-proof); a missing, red, stale or unfinished proof refuses the landing with the reason and next command. GitHub unavailability lets it go, a rebase keeps the proof of the same check change, and the four other lists stay warnings. Uncommitted tracked changes are refused. The JSON it prints names the landed commit, the total seconds and the seconds of each step per attempt. |
| `agentihooks swarm <id> branch` | Record the published branch and its repository (`branch_repo`, the origin remote without credentials). When the local branch tracks `origin/<task branch>`, retain that recorded task branch even when the local name differs; otherwise use the local branch. The selected branch must exist on origin. See [recording a published upstream branch](#recording-a-published-upstream-branch). |
| `agentihooks swarm <id> resolve attempt\|critic\|escalate\|status ITEM` | The blocker protocol on a ledger item, each step recorded and counted on the item by code: two attempts (`--tried`, `--command`, `--output`), then `critic`, which launches a read only headless critic with only the item, the autonomy and the recorded attempts, then one attempt applying its resolution, then `escalate` (`--reason`, `--evidence`), which lands the priority and one comment listing every attempt, the critic resolution and the blocker reason. If critic routing refuses because no Claude account has a free session under its quota band, code records the capacity refusal and proceeds directly to escalation; other critic failures keep the critic requirement. At delegate or full autonomy the ledger refuses a priority, a flagged follow up or a new question from an agent until the item's record has escalated; manual and assist keep the old path. Prints the next step. |
| `agentihooks swarm <id> review` | Start a review round on the task. The third round answers that review is closed: any finding still open is fixed in a next push or filed as a follow up, then the merge proceeds. A fourth is refused with that text. Rounds spent before the task records a pull request, on its first pull request and on each later one, count on separate counters ([Review round counters](#review-round-counters)). |
| `agentihooks swarm <id> done [--pr URL \| --commit URL] [proof flags]` | Close the task with the proof its kind needs; the swarm then closes the session. A code or ci task needs its pull request merged, or for a direct landing `--commit` with the full GitHub link of a commit that `dev` contains and whose message names the task or its issue; a split task closes only on its pull requests. An `ops` or `tune` task that landed by a commit closes on that commit, given with `--commit` or already recorded, beside its command and output. A `troubleshoot` task that landed by a commit closes the same way, beside its root cause, evidence and fix. A task of any other kind with a recorded pull request is refused until that pull request merges, unless its proof gives `--filed` for a fix proposed instead of made; its prompt tells it to release the seat with `ready` instead, or at manual or assist autonomy to wait for the operator's merge. A `plan` task records no pull request. |
| `agentihooks swarm <id> merge priority URL [--lift]` | The master, only for an outage fix, or the operator moves a green pull request ahead of waiting dev queue entries when the command runs ([Merge priority](../reference/delivery-tiers.md#merge-priority) lists its refusals, its lock and the requeue). Running entries stay in place and finish their tests: this deferred priority is the default. A master lifts on its own only for an outage fix whose blocker has agents stopped, any other lift only on the operator's words: it writes a `priority-lift` journal record and also removes the running entries, so their tests are lost, then restores them with the waiting entries behind the critical request in their original order. A pull request of an urgent or focused task gets the default priority by code when it enters the queue ([Automatic priority on queue entry](../reference/delivery-tiers.md#automatic-priority-on-queue-entry)). Waiting entries ahead of the critical request, and waiting entries behind it when it is already queued, are removed tail first in one pass and requeued in their original order after it: the critical request, then the displaced entries, then the later arrivals. Each owner still working its task receives an inbox notice sent as information only (see [Merge priority owner notices](#merge-priority-owner-notices)). A failed insertion still restores the displaced entries, and a critical request the queue ejected during the pass is queued again. Restoring stops at the first refused entry and reports it; the swarm then requeues every entry still left out in queue order, earlier priorities first, at once and on every refresh. Each reorder and restore is recorded in the [queue journal](../reference/delivery-tiers.md#the-queue-journal). Once the queue steps ran, even when one failed, the swarm also marks the pull request head hotfix in its [CI lab](../reference/ci-lab.md#control-routes); the `priority` journal record carries the queue steps under `steps` and the lab's reply, or `{"error": why}`, under `lab`. |
| `agentihooks swarm <id> ready DOC` | Release the seat of a task of any kind whose reviewed pull request waits only on checks and the merge queue ([Ready on a task of any kind](#ready-on-a-task-of-any-kind)). Refuses at manual or assist autonomy, without a recorded open pull request, or unless the worktree is clean and its head is the pull request head. Checks the document like `handoff`, records the pull request, head and worktree, marks the task `awaiting` `merge` (still `pr`), stores the handoff and ends the session; the finished agent no longer holds a seat and the tick never reopens the task as an orphan. Each tick the merge pass watches its checks like a checks wait, queues its green head as is like `merge queue`, with the same [automatic priority](../reference/delivery-tiers.md#automatic-priority-on-queue-entry) for an urgent or focused task, waits on the queue like a merge wait, then writes the same done fields `done` writes, closes its group members and removes the worktree with `wt.sh done`. A task of a kind other than code or ci is not closed on the merge: it goes back to `open` with no claimant, its pull request and handoff kept and a comment that it awaits its proof, and the worktree is removed. Red checks, a closed pull request or a queue ejection reopen the task for the next engineer with the handoff and leave the worktree in place; a green ejection with no failed merge group run of its own is queued again instead ([Ready merge pass queue exits](#ready-merge-pass-queue-exits)). Five refusals GitHub returns (a GraphQL error, or a base other than `dev`) reopen it too; any other queue failure, an outage or checks still running, is retried and never counted. The intent gate holds `ready` like `done` in its enforce and coach modes; off and observe let it pass without a verdict. |
| `agentihooks swarm <id> block NOTE` | At delegate or full autonomy, refused until the task's blocker record has escalated through `resolve` (`--dev-red` is exempt). Comment the blocker, mark the task `blocked`, end the session. A task with a dependency that is not `done` blocks the same way and frees its claim; to keep the claim and wait for that dependency use `wait --on task ID`. When the note names such a dependency by its task id or its full title, the tick reopens the task in the pass after every dependency the note names is done. A block for any other reason, a `--dev-red` block included, does not reopen on a dependency. Once the task is saved, a step whose message server misses an answer is tried again for up to 20 seconds, counted for all steps together. When the server stays silent, `block` still exits 0 and names what stayed open in a `left` field: the next pass of the swarm settles it, except the record that reopens the task, for which it says to run the block again. Before blocking, refuses while a task worktree holds commits its remote branch lacks, naming the push to run, and records a pushed branch on the task; see [Blocking with unpushed commits](#blocking-with-unpushed-commits). |
| `agentihooks swarm <id> trace-plan` | Trace `plan.md` in your task work folder, one piece per line (`- what \| area, area \| why`), to the task, its phase and the project intent through the classifier. A piece under 0.3 is cut and, once the plan passes, filed as a follow-up. The task's latest five scope authorizations, master relays of operator words and operator, master or slave comments starting `In scope:`, travel in the trace intent, and the classifier asks whether each covers each piece that is not a clearance; a piece covered at 0.7 is kept, its row and the report's `authorized` name the authorization and it is never filed as a cut. A new authorization rechecks intent and coverage without sizing unchanged pieces from a passing plan. Only new or changed pieces are sized while task text, recon and repositories stay the same; each size question names their piece numbers. An unchanged plan counts no new failed attempt, and a follow up filed before the authorization stays filed. See [Task scope authorizations](#task-scope-authorizations) for recording scope, report examples and troubleshooting. A plan with more than half its pieces cut, or sized above one pull request at confidence 0.7, fails; the second failed plan blocks the task when `trace-plan-gate=deny` (default `log only` logs it). A piece appended to a passing plan is traced alone when the task title, description and scope authorizations are unchanged; a task text rewrite retraces every piece. See [Retrace a plan after rewriting a task](#retrace-a-plan-after-rewriting-a-task) for reuse, configuration and upgrade recovery. Before the task's pull request opens, a plan that does not fail is also judged by the intent check as a plan, on its kept pieces and plan slice: whether the planned work serves the phase, covers the task and weakens nothing, with no demand for shipped code or proof; a task without a phase is judged against its own title and text instead; that verdict is printed as `intent` and logged like a pull request verdict. The verdict lands in `plan-verdict.json`; no classifier answer gives `unchecked`, counted in the gate log. The `build` gate (`python -m scripts.gates build`, on Edit, Write, MultiEdit, NotebookEdit, Serena edit tools and `git commit`) refuses an engineer's or CI agent's edit before a passing verdict for the current `plan.md`, and an edit or staged file outside the kept pieces' areas and the task territory; the work folder, `~/scratchpad` and files outside any git work tree are exempt, and an `unchecked` verdict lets edits through, counted. `build-gate` defaults to `log only`. |
| `agentihooks swarm <id> wait [MINUTES] [--on checks PR_URL\|RUN_URL\|merge PR_URL\|reply ITEM\|task ID\|lab CHECK_RUN_URL\|time ISO_TIME] [--reason TEXT]` | Declare a wait. While it holds, the tick counts no idle tick for you, so you are neither nudged nor retired. A checked wait (`--on`) lasts until the tick sees its thing resolve (the checks finish or the pull request closes or merges, a queued pull request merges or leaves the merge queue, an Actions run completes, is cancelled or is missing, a lab check run completes or is missing, the inbox item closes, the task is done or blocked, the time came), or until it expires after MINUTES, or 12 hours when MINUTES is omitted. When the thing resolves the tick ends the wait and sends you an inbox item; expiry sends none. For a red Actions run the item names its conclusion and each failed, timed out or cancelled job, or says its jobs could not be read. A lab wait takes any check run, such as that of a `lab/<gate>` or `lab-shadow/<gate>` check, as `https://github.com/<owner>/<repo>/runs/<id>` or a pull request checks link with `check_run_id=<id>`; its item reads `lab check <url>, now green`, or `lab check <url>, now red; gate <gate> concluded <conclusion>`, and a running check run holds the wait. [When a checks wait ends](#when-a-checks-wait-ends) gives the green and red rule for pull request checks. Repeat `--on checks RUN_URL` to [wait on several Actions runs at once](#when-a-wait-on-actions-runs-ends). A bare wait lasts MINUTES, at most 60. An accepted checked wait prints a `next` field telling the agent to finish its turn; [Wait notice and end of turn](#wait-notice-and-end-of-turn) covers it and the notice a worker gets for an undeclared wait. The `claim-stop` gate (`python -m scripts.gates claim-stop`, run from a Stop condition) refuses an eng or ci agent's stop while it holds a claimed or pr task with work owed: its pull request merged (run `done`), checks failed (fix or block) or green (merge), or no pull request and no live wait. Pending checks pass the stop and record a checked wait on them, unless a live wait on a reply or a task already holds, which is kept with its reason. The third block in a row with no outcome between blocks the task. The `push-stop` gate, beside it in the engineer, cicd and qa roles, pushes the agent's task branches itself (any worktree `~/dev/worktrees/<repo>/<agent>[-N]` on its own branch, never `dev` or `main`), writes the branch and head as a ledger comment on the task, and refuses the stop with one fixed message, also sent to the agent's inbox, over uncommitted changes, a push origin refused, or pushed work with no pull request and no ledger line since the push. Planners, plan tasks, the master and the operator's sessions pass. The `one-push` gate, in the same roles on Bash calls running `git` or `gh`, keeps a pull request to one push: an eng or ci agent's `gh pr create` or `gh pr ready` is refused until one reader sub-agent, `standards-reader` or `spec-reader`, ran for its task (Claude sessions only) and its checkout is committed and on origin, with `--draft` open for the block path; a `git push` to the task branch is refused while the task's open pull request has checks running or waits in the merge queue, unless a check is red; a required check that has not reported yet counts as running. A reader counts once launched; the gate cannot see a review close. See [One push per pull request](#one-push-per-pull-request) for the refusals, configuration and troubleshooting. A wait on a time takes one at most 24 hours away with its date and zone, as `2026-12-27T08:15Z`. MINUTES does not apply to it. See [Long waits](#long-waits). |
| `agentihooks swarm <id> progress --doing TEXT --ends-when TEXT` | Say what you are doing and when it ends: a ledger line on your task, a line in its work folder `progress.md` and an outcome on the progress signal. The tick raises a quiet flag on the agent's shared progress mark (a gate log `count` row) when an eng, ci or review agent holds a claimed or pr task with no progress signal (last outcome, work folder progress line, steady work, start or launch) for 30 minutes and no live declared wait. Steady work is tool calls that keep bringing new results at most 10 minutes apart: the hook after each call puts their time on the mark, at most once a minute. A repeated answer, even with another clock or count in it, a call with no result, a call of only `ledger`, `swarm` or `msg` commands and a lone call now and then do not count. The hive that runs the agent copies the flag to its own `gates/quiet/<agent>` on every beat, and puts the time of the agent's last `progress.md` line on the mark. A copy not renewed for 3 minutes no longer counts, so an unreachable store refuses nothing. While the flag stands the `quiet` gate (`python -m scripts.gates quiet`, behind a bash flag test on every tool call) records every call except `agentihooks ledger`, `swarm` and `msg` commands as an `observe` row in the gate log of the agent's machine and lets it through. `agentihooks swarm <id> set "quiet-gate=deny"` makes it refuse them. `progress` and a declared wait that names what it waits on clear the flag at once, in the store and on the machine they run on; a wait the tick declares for an agent of another hive clears that hive's copy at its next beat. The stale claim finding reads the same quiet minutes without the steady work, so a busy agent with no outcome still shows there; in a status read on a hive it covers only the agents that hive runs, since a hive finds no progress mark of the others, and each idle tick is a gate log `count` row (`idle-ticks`) for `doctor rates`. |
| `agentihooks swarm <id> quiet-flags [--hours N]` | Print the quiet flags the tick raised in the last hours, 24 by default, as one JSON document: `since` and, oldest first, the gate log `count` rows under `raised`. The tick keeps each of these rows in the swarm's store (`quiet-raised`) for 7 days beside its gate log, because the gate log of a controller is lost at every roll of its pod. A store that refuses a row costs only that row. The `observe` rows of the gate stay in the gate log of the agent's machine. |
| `agentihooks swarm <id> handoff DOC [--recap FILE]` | Finish the session but keep the task: the next tick spawns a successor with the document in its prompt. `--recap` adds the recap (what you did, where you stopped, what you promised) to your seat; older recaps are kept. A hook asks for it when the session reaches `AGENTIHOOKS_COMPACT_LIMIT` thousand tokens (default 500). An expert's document is held to the expert handoff instead of Handoff v2: the line `# Expert handoff`, then Mission, Done, Pending, Assumptions, Tests, Validation, Stopped at, Decisions and promises, Next and Read first, once each and in that order. Mission opens with the mission line that `expert mission` prints, every deliverable of the mission is named once by a Done or a Pending bullet that starts `D` and its number, and every Done, Tests and Validation bullet carries evidence or the word hypothesis. At the context limit an expert is told that form and may still run `expert mission`. |
| `agentihooks swarm <id> park DOC` | Park a stacked task whose dependency is still open. Refuses unless the task's `branch` is on origin at the worktree head, the worktree holds no uncommitted changes or untracked files and, where the repo has issues, the task has an issue. Checks the document like `handoff`, writes `parked_on` (the open dependencies) and `stacked_base` (where the branch left the newest dependency branch; for a dependency whose `branch_repo` is another repository, whose branch is never fetched, whose recorded branch origin answers it does not hold, or whose pull request already merged into `dev`, and when no open dependency records a branch, the task's own fork from `origin/dev`, see [Parking on a dependency already merged into dev](#parking-on-a-dependency-already-merged-into-dev)), comments the ledger task with the blocker, comments the issue with the branch, records those other repositories in `parked_repos` (see [Park fetch and note across repositories](#park-fetch-and-note-across-repositories)), stores the handoff, ends the session and removes the worktree with `wt.sh done --pushed`, which keeps the pushed branch, since the next engineer cuts its own from the pushed branch. The tick reopens the task, which waits until its blockers are done. A landed task whose worktree is already removed parks from any folder, a folder outside git included: `stacked_base` is the commit its `pr_url` names once `dev` contains it, else the newest commit on `dev`, no older than the task, whose message names the task or its issue, else the head of `dev` when its `pr_url` is a merged pull request, and nothing is removed. Such a park refuses while a worktree of the task is left on the machine, while a local branch of the task holds commits origin lacks, and when `dev` holds no such commit. A read only task, any kind other than `code` or `ci`, parks without a branch or worktree: park writes only `parked_on`, the dependencies not yet done, comments the ledger task and stores the handoff carrying its recorded window. |
| `agentihooks swarm <id> restack` | After the parked blockers finish, fetch origin and rebase task work from `stacked_base` onto `origin/dev`. Run in a clean branch cut from the parked branch. Success clears `parked_on`; a conflict lists the files and retains the parked list. Resolve the files, run `git rebase --continue`, then run restack again to finish. |
| `agentihooks swarm <id> learned TEXT [--maturity data\|note\|insight\|canon] [--warrant TEXT]` | Add a lesson to your seat's learned notes through the instruction register. Superseded notes retire in place and keep their numbers. A lower maturity cannot retire canon, and gateway failure retains the new note. The maturity defaults to `note`; only the master or its slave writes `canon`, and only with `--warrant TEXT`, the operator's quoted words or the evidence that earned the note. A warrant on any lower maturity is refused. A note is one line: a text with a tab or any line break, every character `str.splitlines` breaks a line on, is refused before any write. |
| `agentihooks swarm <id> learned --prune` | Master or operator only: apply the learned cap once to every seat with stored notes in this swarm and print retired counts per seat. Canon and note numbers are preserved; note text, `--all` and nondefault `--maturity` are refused. |
| `agentihooks swarm <id> say TEXT [--to NAME\|eng\|ci]` | Post to the swarm chat. |

## Retrace a plan after rewriting a task

A traced plan belongs to the task's current title and description as well as
its plan pieces. Changing either field invalidates the saved trace, even when
the plan text has not changed. Run `trace-plan` again before continuing edits:

```bash
agentihooks swarm example-swarm trace-plan
```

Run this from the agent session that owns the task; the command resolves its
task work folder and reads the current ledger task. Keep the plan pieces that
still describe the required work. There is no need to edit a piece just to
force a fresh verdict.

For example, a task originally titled **Build the doghouse**, with description
**Keep the dog warm**, might have these pieces in its task work folder's
`plan.md`:

```text
- Build walls and a roof | doghouse/frame | Keep the dog warm
- Add a lamp | doghouse/light | Light the doghouse
- Add a generator | doghouse/power | Supply the lamp
```

If the master rewrites the description to **Keep the dog warm and power the
lamp without mains electricity**, rerunning `trace-plan` judges all three
pieces against that description. An earlier cut of the generator is judged
again and can now be kept; the classifier decides the new result. Changing
only the title, for example to **Build a self-powered doghouse**, also causes
a fresh trace. Appending another piece at the same time still retraces the
whole plan, including its earlier prefix.

### When a verdict is reused

| Inputs on the next trace | Result |
|---|---|
| Same title, description, plan pieces and scope authorizations | Reuse the saved trace without another scope classification. |
| Same task text and authorizations, with an unchanged prefix from a passing plan and new pieces appended | Reuse the earlier scope decisions, classify the appended pieces and size only their work. |
| Changed title or description, with or without appended pieces | Classify every piece against the current task text. Earlier kept and cut decisions are reconsidered. |
| Changed scope authorizations after a passing plan, with unchanged task text, recon and repositories | Recheck every piece for intent and coverage. Keep the size of unchanged pieces and size only new or changed pieces, named by number in each repository question. |
| Previous verdict failed or was unchecked, or task text, recon or repository set changed | Recheck and size the whole plan. |

Before the pull request opens, the separate intent plan check also requires
the same plan hash, current intent fingerprint and phase before reusing a
stored verdict. The fingerprint includes the task title and description.
A rewrite therefore refreshes the intent judgment and its reason even if
the plan and phase stay the same. With unchanged inputs, the stored intent
verdict remains reusable. After the pull request opens, the pull request
intent check takes over as described in the command reference. A commit link
opens no pull request, so a plan can still be judged again after it.

The machine that judges a plan keeps the intent verdict in its own files and
beside the task in the swarm's shared store, for 30 days. Before the intent gate
refuses a merge or a close on an older plan refusal of its own machine, it reads
the shared verdict, and so does `trace-plan`. The shared one counts when it is
newer and was judged on another plan or task text, or when it was judged on a
ruling made since the one the refusal was judged on, so
[a ruling](#task-scope-authorizations) judged on one machine clears the refusal
on every machine. A refusal with no ruling holds, whatever another machine found
on the same plan. When the store does not answer, each machine goes by its own
files; a verdict the store did not take is counted in the gate log as `the plan
verdict stays on this machine`.

Retracing does not withdraw follow ups already filed for earlier cuts. Check
the existing follow ups when the revised task brings a cut piece into scope;
see [Task scope authorizations](#task-scope-authorizations).

### Configuration

Task text invalidation is automatic and has no separate enable flag or cache
setting. The operator or master controls enforcement with the existing gates:

```bash
agentihooks swarm example-swarm set \
  trace-plan-gate=deny \
  build-gate=deny \
  intent-gate=deny
agentihooks swarm example-swarm status --json
```

Read `gate_modes` in the status report. Each of these gates defaults to
`log only`; an observation configuration is:

```bash
agentihooks swarm example-swarm set \
  "trace-plan-gate=log only" \
  "build-gate=log only" \
  "intent-gate=log only"
```

For build and intent checks, `deny` enforces refusals, `log only` records the
would-be refusal and permits the action, and `skip` skips that gate. The trace
gate has different enforcement: `deny` logs failed plans and blocks the task
on its second distinct failed plan; `log only` logs failures; `skip` still
runs and saves the trace but does not log a failure row or block the task.
Changing modes does not make an old verdict current. Swarm configuration,
rather than an agent's environment override, supplies these modes.

### Upgrade and stale verdict recovery

Existing traced plans need one `trace-plan` run after upgrading to the task
text invalidation behavior. Stored intent plan verdicts without the current
fingerprint are judged once more when that check next runs. No manual cache
deletion or ledger rewrite is required.

The build gate compares the saved trace with both the current plan and the
ledger task text. Under `build-gate=deny`, a stale trace refuses edits or
commits with:

```text
build gate: plan.md has no verdict for its current text. Run agentihooks swarm example-swarm trace-plan
```

This message can follow a task rewrite even when `plan.md` is unchanged.
Rerun the command in the owning agent session, then read its `verdict`,
`kept`, `cut`, `reasons` and `intent` report. A passing current trace restores
the build gate's normal checks on kept areas and task territory. If the
classifier does not answer, the trace is `unchecked`; edits are allowed and
counted, and the report asks for another trace later. An unchecked result
does not establish that the plan fits the rewritten task. If the plan fails,
revise the pieces using the reported reasons and trace again; enforcement
still follows the configured mode and failed-plan limit.

## Task scope authorizations

Record extra scope on the task before the engineer retraces its plan. This lets
an authorized piece remain in the plan even when the task description omits it.
The tracer reads the task's comments alongside the project, phase and task
intent; it does not require rewriting the description.

### Record the authorization

The tracer recognizes these task comments:

| Record | Requirement |
|---|---|
| Master relay of the operator's words | Record it on `tasks/<task>` with `ledger relay`; the stored comment has `relayed_by`. |
| Scope comment of the master, its slave or the operator | Start the comment with `In scope:`. Leading whitespace and letter case are ignored. |

Only the latest five qualifying, nondeleted comments are included, in their
stored order. Ordinary comments, engineer comments marked `In scope:`, phase
comments and page chat do not supply task authorizations. Question answers are
not read because ledger questions carry no task link. Put an authorization from
an answer onto the task through one of the recognized records.

A ruling also reaches the intent check of the plan. The next `trace-plan` run
judges a failed plan again with the rulings, so a scope finding the ruling
settles no longer refuses `done`. A fail about missing work stands until the
plan or its kept pieces change, because a ruling can bring back a cut piece that
holds the missing work, or until [a coverage ruling](#rule-a-low-coverage-score-wrong)
clears it. A fail about work that weakens what the phase builds
stands until the plan changes or a coverage ruling lifts it, and a pass is kept. When the classifier does not
answer, the fail stays until a later run.

For example, a master authorizes removal of a size allowance while the task
description only mentions fixing the size gate. Run this as the task's master,
using the actual ledger, master name and task:

```bash
agentihooks ledger \
  --slug example-swarm \
  --as master@a1b2c3-0001 \
  comment tasks/t747 \
  "In scope: Remove the size allowance while fixing the size gate."
```

When the operator authorized that work in the master's pane, the master can
record the operator's words instead. Relay actual words received from the
operator:

```bash
agentihooks ledger \
  --slug example-swarm \
  --as master@a1b2c3-0001 \
  relay tasks/t747 \
  "Remove the size allowance while fixing the size gate." \
  --quote "Remove the size allowance too."
```

The ledger checks the quote against the operator's recorded words; a hosted ledger reads them from the shared swarm
Redis. See [Relayed operator words](../reference/hosted-ledger-auth.md#relayed-operator-words).

### Retrace and inspect the result

In the engineer's task work folder, include the authorized piece in `plan.md`
using the usual `what | areas | why` format. The area is a repository relative
prefix for the work it permits, for example:

```text
- Remove the size allowance | scripts/ci_prepush | The master authorized removal while fixing the size gate
```

From the task worktree, run:

```bash
agentihooks swarm example-swarm trace-plan
```

For each newly judged piece that is not a mutation clearance, the classifier
asks whether each included authorization covers it. Coverage at or above `0.7`
keeps the piece even if its task relevance score would otherwise cut it. The
piece counts as kept when checking whether more than half the plan was cut,
and it is excluded from new cut follow ups. Naming an authorization in the
plan's reason provides context; the classifier still judges coverage.

The command's report names the authorization comment ID, rather than repeating
its text. An illustrative excerpt is:

```json
{
  "kept": ["Remove the size allowance"],
  "cut": [],
  "authorized": [
    {
      "what": "Remove the size allowance",
      "authorization": "add-example"
    }
  ]
}
```

The corresponding piece in `plan-verdict.json` has
`"authorized": "add-example"`. Match that ID to the task comment to see who
authorized the work and what they approved. The report's `authorized` list
contains pieces kept through authorization, rather than every kept piece.

A changed authorization list rechecks every piece for intent and coverage.
If the previous verdict passed and the task text, recon and repositories are
unchanged, finished pieces keep their passed size. Only new or changed pieces
are sized, and each repository's size question names their piece numbers.
An unchanged plan needs no size question and counts no new failed attempt;
new work can still fail its size check. A previous failed or unchecked verdict,
a changed task text or recon, or a new repository requires full sizing.
Follow ups filed before the authorization remain on the ledger. The intent
check and the build gate's area and task territory checks still apply.

### Configuration and troubleshooting

Authorization requires no separate enable flag. The packaged `trace-plan`
[classifier definition](../reference/classifier.md) supplies the `covered: 0.7`
threshold. The master or operator controls enforcement through the swarm's gate
settings, for example:

```bash
agentihooks swarm example-swarm set \
  trace-plan-gate=deny \
  build-gate=deny
```

Both gates default to `log only`. In `deny` mode the second failed plan blocks
the task; the build gate requires a current passing plan and permits only its
kept areas within task territory. Gate modes control enforcement, not whether
a comment grants scope.

| Symptom | Check or action |
|---|---|
| An authorized piece is still cut | Confirm the authorization is on this task, has a recognized author and marker or relay metadata, is not deleted, and is among the latest five qualifying comments. Make its wording specific enough to cover the piece, then retrace. |
| The report has no authorization for a kept piece | It may have been kept by ordinary task relevance; inspect the piece row and task comments. |
| A prior cut follow up is still present | Retracing does not close existing follow ups. The master decides their disposition through the normal follow up workflow. |
| The plan still fails after the piece is kept | Read `reasons`: authorized scope can still exceed one pull request. Narrow the plan without discarding the authorization record. |
| The report says `unchecked` | The classifier did not answer. Edits are allowed and counted; run tracing again when the classifier is available. |

### Rule a low coverage score wrong

The intent check can fail a plan for missing work although the plan covers the
task, or find that a plan may weaken its phase although it does not. An
`In scope:` comment never clears either. The master, its slave or the
operator clears it with a comment on the refused task in which a line starts
with `Covered:` and gives the reason, alone or under an `In scope:` text:

```bash
agentihooks ledger \
  --slug example-swarm \
  --as master@a1b2c3-0001 \
  comment tasks/t747 \
  "Covered: The live roll in the proof is what the task asks for."
```

The refusal of `done` names the line that lifts each finding it stands on:

| Finding | Line the refusal asks for |
|---|---|
| Work outside the task or the phase | A comment that starts with `In scope:` |
| Missing work | A line that starts with `Covered:` |
| A weakened phase | A line that starts with `Covered:` |

The engineer runs `trace-plan` again, then `done`. The plan is judged once more
without its missing work findings, a low coverage score and plan lines left out,
and without the finding that it may weaken the phase. When a kept area of the
plan or the task's territory reaches the gates themselves (`scripts/gates/`, the
`scripts/gate_` and `scripts/ci_` scripts, `scripts/type_gate.py`, the Semgrep
rules or `.github/`), that last finding stands until the line names it with the
word weaken, for example `Covered: It repairs the check and weakens nothing.`
Every other finding still refuses `done`. The verdict record keeps the ruling as
`covered`, with its author, time and reason, and the verdict's reason names it.

A ruling holds for the plan whose fail it was given on. It must be newer than
that fail, and a changed plan, task text or phase is judged afresh and needs its
own. A ruling without a reason, one deleted before the plan is judged on it and
one of an engineer or ci seat clear nothing; a pass it gave is kept. It reads the verdict of a plan, so it does not reach the verdict
of a pull request.

### Take a standing finding of a direct landing to its judge

A direct landing has no pull request, so the intent check judges its plan, and a
finding that stands refuses `swarm done --commit`. The commit of the first
refused close counts no fix round, like the first head of a pull request. Each new
commit given to that command after it counts one, and the same commit counts once.
A commit that is not on `dev` or names another task counts for neither.
Two rounds never pass the task by themselves: they take the finding to its judge.

1. Land a fix for the finding and give its commit to `done`, twice at most.
2. Write your answer as a comment on the task that starts with `Answer:`.
3. Run `trace-plan`. It counts the commits that are on `dev` and name the task or
   its issue, sends the finding, the commits and your answer to the judge once,
   and prints the wait to run.
4. The judge writes one comment on the task, with a reason after the colon.
5. Run `trace-plan` again. It reads that word.

| Comment of the judge | What follows |
|---|---|
| `Intent met: <why>` | The verdict is a pass and `done` closes the task. |
| `Intent unmet: <what is missing>` | The verdict stays a fail with that text, and two new rounds begin. A commit the judge was shown counts none. |

The judge is the agent or master seat the task's contract named when the plan
first failed. A contract that names no live agent and no master seat, in free
text or as the operator, sends the question to `master@<slug>`, and so does one
that names the agent holding the task or an agent that has ended since. For a
master seat the word of any master or slave counts, and the operator's always
does. A comment written before the question, edited or deleted, and one of the
agent that holds the task count for nothing.

Once the judge was asked, a changed plan or a scope ruling has nothing judged
again; a `Covered:` line of the judge still does. A changed task text or phase is
judged afresh and starts new rounds. The rounds, the question and the word sit in
the shared plan verdict, so every machine reads the same ones. A pull request
keeps its own rounds.

## Parking on a dependency already merged into dev

A dependency task can stay open after its pull request merged into `dev`, for
example while it waits on the operator or on a deployed proof. Its branch is
often deleted at merge. `swarm park` therefore reads the pull request or the
commit of each open dependency that carries a `branch` before it fetches that
branch:

| Open dependency | Stacked base park records |
|---|---|
| `pr_url` names a pull request in state `MERGED` with base `dev` | The task's own fork from `origin/dev`. The dependency branch is never fetched, so a deleted branch does not stop the park. |
| `pr_url` names a commit `dev` contains | The task's own fork from `origin/dev`, as for a merged pull request. |
| `pr_url` names an open pull request, a closed one, one merged into another branch, or a commit `dev` lacks, and the dependency is in the task's repository | Where the task branch left `origin/<branch>` of that dependency, as before. Park first asks origin with `git ls-remote --heads origin <branch>`: a deleted branch origin answers it does not hold gives the task's own fork from `origin/dev`, whether the dependency is claimed, in a pull request or unclaimed. When origin does not answer the probe, park fetches the branch and a failed fetch refuses with `cannot fetch <branch>`. |
| No `pr_url` | Same as an unmerged pull request: origin is probed, then the dependency branch is fetched. |
| `branch_repo` names another repository and neither its pull request nor its commit is on `dev` | The task's own fork from `origin/dev`. That branch is never fetched, see [Park fetch and note across repositories](#park-fetch-and-note-across-repositories). |
| No `branch` | The dependency adds no base. It is still listed in `parked_on`. When no open dependency records a branch, whatever its kind, the stacked base is the task's own fork from `origin/dev`. |

The merged check comes first: a dependency merged into `dev` stacks on `dev`
whether or not its `branch_repo` names another repository. That repository is
still recorded in `parked_repos`.

When several dependencies carry a branch, park keeps the base with the most
commits behind it. A merged dependency stays in `parked_on`: the task still
waits until that dependency is done or only waits for its
[fresh session check](#a-landed-dependency), and `swarm restack` then rebases the
task's commits from `stacked_base` onto `origin/dev` like any other parked
task.

Park reads each dependency's pull request with `gh pr view <pr_url> --json
state,baseRefName`, so `gh` must be authenticated for that repository. A
failed read refuses with `cannot read the dependency pull request` and parks
nothing; fix `gh` access or the task's `pr_url`, then run park again.

A commit link is judged the way `swarm done --commit` judges it: GitHub compares
the commit with `dev`, and a commit it cannot find counts as not landed. While
GitHub gives no answer, park refuses with `cannot read the dependency commit
<url> from GitHub; run swarm park again when it answers` and parks nothing.

```bash
agentihooks swarm <id> park DOC
```

With one dependency, `t42`, merged into `dev` and its branch deleted, the
printed result reads like this, with `stacked_base` the commit where the task
branch left `dev`:

```json
{"task": "t57", "parked_on": ["t42"], "stacked_base": "<fork-commit-from-dev>", "parked_repos": [], "worktree_removed": "...", "next": "..."}
```

Delivered by
[pull request 3782](https://github.com/the-cloud-clockwork/agentihooks/pull/3782),
with a regression that refused with `cannot fetch eng-a: remote branch deleted`
in [a red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38981617229)
before the change and passed in [the green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38982011506).

## Long waits

An agent that only waits holds a place another task could use. The tick step `long waits` judges the declared wait of every engineer, CI and review agent that holds its claim. Masters, slaves, experts and planners are never judged.

| Wait | Long |
|---|---|
| On a time more than 30 minutes away | At once |
| On another task | At once |
| A bare wait of more than 30 minutes | At once |
| On checks or a lab check | Never |
| Any other wait, and bare waits declared again and again | Once it passed one hour, counted over waits on the same thing with at most 10 minutes between them |

While the pull request of the agent's task is an open draft whose checks are green, a wait for a time more than 10 minutes away is long at once, and any other wait but one on checks or a lab check once it passed 10 minutes. Running or red checks, a merge conflict, a pull request that is no draft and a read GitHub did not answer leave the marks of the table. The rule only parks the task: it never marks the draft ready and never queues it. On 1 January 2027, 15:00 to 23:00 UTC, CI agents held their places 10.7 hours beside green drafts, 6.9 of them in declared waits, nearly all shorter than the marks of the table ([the split](https://github.com/the-cloud-clockwork/agentihooks/issues/18194)).

The operator or a live master sets the `long-wait` gate with `agentihooks swarm <id> set "long-wait-gate=log only"`. Use `long-wait-gate=skip` to turn it off or `long-wait-gate=deny` to enforce it again; the next tick pass follows the stored mode. It enforces by default, and the swarm:

1. adds a waiting task in the slave lane, which no worker claims, and hangs the agent's task on it;
2. asks the agent once, by inbox, to finish any other work the task has, then to push its branch and run `park` with its handoff, or `handoff --reason exit` when the task records no branch. The agent keeps its place until that document arrives. An agent that waits for somebody's word is told to ask for it by message and to wait with `wait --on reply <id>`, so the answer ends the wait and starts the successor;
3. closes the waiting task when the wait ends, so a successor starts from the document. A wait on an install, `wait --on install <full-commit-url>`, ends with the first hourly install of the workstation that holds the commit, also when its agent parked and left; the install writes its measured times on the task. An agent that never handed off goes on with its task, and a wait it declares after the ask takes the place of the first.

In log only mode each long wait writes one `observe` row to the gate log of the machine that ran the tick instead, and the same row stays in the swarm's store (`long-waits-logged`) for 7 days. The rows of one pass are stored in one write; when the store refuses it, the next pass logs those waits again. Nothing else changes.

The rule is also a hold on trial: `scripts/swarm/hold_expiry.py` judges it 48 hours after its watch began by `long_wait_hours`, the hours workers kept a place past the mark of a long wait, against the 48 hours before, and turns it off when they did not fall. That number counts by the marks of the table only, since the state a draft had then is not stored. It is off then though the gate still reads deny. `python -m scripts.swarm.hold_expiry show` prints the record of the trial with `live` and `why`.

The gate was turned on after one day of that log, 28 December 11:00 to 29 December 11:00 UTC, was compared with what the agents did: 164 marked waits, none on checks. The 114 with an exact record held their places about 102 hours past the mark; 34 of those agents wrote on the ledger after it, which nothing before the mark foretold, so the ask lets the agent finish other work first ([the comparison](https://github.com/the-cloud-clockwork/agentihooks/issues/17736)).

## Blocking with unpushed commits

A blocked task reopens for the next engineer, who starts from the task's
recorded branch. `swarm block` therefore checks that the work it hands over is
on the remote first, as `swarm park` does, and records the branch it finds.
The block check is looser than park's: it accepts a remote branch that contains
the worktree head rather than one at exactly that head, ignores uncommitted
changes, and passes a worktree with no work beyond `origin/dev`.

The check runs on every block, including one on a task with an unfinished
dependency.

For each task repository, the task's `repositories` or else the swarm repo,
block finds the task worktree with the lookup `swarm publish` uses: a worktree
on the branch the task records for that repository, else one on the agent's
own branch name (`<agent>` or `<agent>-N`). Running block from the primary
checkout still checks the task worktree. Each worktree found is compared with
its remote branch: the local branch's upstream, else the task's recorded
branch, else the local branch name, on `origin` when no upstream is set.

| Worktree state | What block does |
|---|---|
| The remote branch exists and contains the worktree head | Records `branch`, `branch_repo` and `repository_branches` on the task, then blocks. |
| The remote branch exists and lacks commits the worktree holds | Refuses. The task stays claimed and nothing is written. |
| No remote branch, and the worktree holds commits beyond `origin/dev` | Refuses, as above. |
| No remote branch, and nothing beyond `origin/dev` | Blocks without recording a branch. |
| No task worktree in that repository | Blocks as before; that repository adds nothing to the record. |
| More than one worktree matches | Refuses with `multiple task worktrees match; record the task branch before publishing`. |

The refusal names the push to run:

```text
the worktree /home/me/dev/worktrees/agentihooks/engineer-323133-1771 holds commits origin lacks; push them with git -C /home/me/dev/worktrees/agentihooks/engineer-323133-1771 push -u origin engineer-323133-1771 before blocking
```

When the remote branch name differs from the local one, the command pushes
`HEAD:<remote branch>` to that upstream remote instead. Run the named push,
then block again:

```bash
git -C <worktree> push -u origin <branch>
agentihooks swarm <id> block "<the blocker in plain words>"
```

The recorded fields match what `swarm publish` writes: `branch` is the
worktree branch, `branch_repo` its `origin` URL with any password removed (and
the user too for an `http` or `https` URL), and `repository_branches` maps each
repository's primary checkout to its branch. For a task in several
repositories, `repository_branches` carries every pushed one, while `branch`
and `branch_repo` name the last repository pushed. The fields are written
before the task turns `blocked`, so the next engineer's prepare finds the
pushed branch. A task whose recorded branch is `dev`, `main`, `master` or `v1`
refuses with `publication requires a task branch outside the protected
branches`.

The check only compares commits. Uncommitted changes in the worktree do not
refuse a block; commit and push them first if the next engineer needs them.
It also reads the local clone without fetching: a remote branch that moved to a
commit this clone has not fetched refuses as if the worktree held unpushed
commits, and the count beyond `origin/dev` uses the last fetched `origin/dev`.
Run `git -C <worktree> fetch origin` and block again when the refusal names a
branch you already pushed.

Delivered by
[pull request 4053](https://github.com/the-cloud-clockwork/agentihooks/pull/4053):
its tests failed in [a red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39030866219)
before the change and passed in [the green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39031050627).

## Park fetch and note across repositories

### A dependency branch in another repository

When an open dependency's `branch_repo` names another repository and its pull
request is not merged into `dev`, park records the task's fork from
`origin/dev` as `stacked_base` and never fetches that branch: neither into the
task worktree, nor through a checkout listed in the dependency's
`repository_branches`, nor by URL. The other repository's history cannot be a
base for this task's branch, so a fetch would only add a way to refuse. An
agentihooks task parked on an antoncore dependency therefore parks even when
the workstation cannot reach the antoncore branch. The repository is still
named in the issue comment and recorded in `parked_repos`.

### Exact branch match

Park's push check reads `git ls-remote --heads origin <branch>` and keeps only
the line ending in exactly `refs/heads/<branch>`; block filters its remote the
same way. A proof branch whose name ends with the same text, such as
`diffcheck/<branch>`, is ignored, so it never makes a pushed task branch look
unpushed or pushed at the wrong head.

### The park ledger note

Park comments the ledger task with one note naming the open dependencies by
title:

```text
Parked on its branch until <title> and <title> is done. The next engineer restacks it onto dev and finishes it.
```

When that note would fail the ledger comment filter, for example over its
fifty word limit with several long titles, park writes this instead:

```text
Parked on its branch until every open dependency is done. The next engineer restacks it onto dev and finishes it.
```

The note is written before the issue comment and the task update. If the issue
comment fails, nothing is parked and park can run again: an agent's later
comment on the same task amends its earlier one unless someone commented in
between, so the task keeps one note.

Delivered by
[pull request 4053](https://github.com/the-cloud-clockwork/agentihooks/pull/4053),
with the same red and green proofs as
[Blocking with unpushed commits](#blocking-with-unpushed-commits).

## Publishing after a successor prepares a branch

`swarm publish` selects a branch from the prepared checkout and its continuation
record. A successor can therefore publish after restacking parked work onto
`dev`, even when that rebase means its head no longer descends from the parked
predecessor's remote branch.

The branch choice follows Git ancestry, rather than simply reusing the previous
worker's branch name:

| Checkout and continuation state | Publication target |
|---|---|
| An eligible recorded continuation's local `origin` ref is an ancestor of `HEAD` | Keep that continuation branch. A fast forward continuation can keep updating an existing pull request. |
| Restacking removed that ancestry, and no other eligible recorded branch passes the ancestry check | Use the prepared checkout's own branch. The parked predecessor branch stays at its previous head. |
| No recorded branch exists, or its local `origin` ref is missing | Use the prepared checkout's own branch unless another recorded candidate passes the ancestry check. A missing ref does not print a fatal Git diagnostic. |

The current implementation tries these candidates in order, accepting the first
whose local `refs/remotes/origin/` ref is an ancestor of `HEAD`:

1. The retained continuation from the handoff or reclaim record.
2. The checkout's tracked upstream, when it names a branch in the task's
   `branch` or `repository_branches` records and is not `dev`, `main`, `master`
   or `v1`. An upstream belonging to another task is not followed merely
   because Git tracks it.
3. The branch supplied by repository and checkout selection.

Inside a task worktree, checkout selection supplies the local branch. From a
primary checkout, it can supply the task's recorded repository branch. A
successor's different local name therefore does not require a new remote
branch: a recorded upstream can preserve the delivery target even when the
handoff envelope has no continuation, or the repository branch entry still
holds a stale local name. If no candidate passes, publication uses the local
branch.

After a successful push, the result's `branch` names the actual target and
`head` names the published commit. The task records that target in `branch` and
in `repository_branches` for the selected repository; `branch_repo` identifies
its origin repository. The push sets the checkout's upstream to the chosen
remote branch. Publication does not retarget or open a pull request: record the
pull request for the published branch with `swarm pr`.

### Continue an existing pull request with one push

A successor continuing an existing pull request publishes its commit only to
the retained pull request branch. Its newly prepared local branch is not also
pushed, so the same commit is never pushed to a second branch. The `push-stop`
gate uses the same retained target when it pushes committed work at Stop.

For `publish`, the retained target can come from `continue_from` in the
handoff envelope, its reclaim record when there is no nonempty handoff
envelope, or the task-recorded upstream described above. `prepare` uses the
same branch selection, records the delivery target separately for each
repository, and sets a differently named local branch to track
`origin/<delivery branch>`. Its returned `branch` names that delivery target,
not necessarily the local branch printed by `git branch --show-current`.
This works without a continuation in the handoff envelope.

The `push-stop` path uses the handoff or reclaim continuation; it does not
perform `publish`'s additional recorded-upstream selection. Its retained target
must name an `origin/` branch whose tracking ref is an ancestor of `HEAD`;
`dev`, `main`, `master` and `v1` are excluded. These are runtime records and Git
upstream settings; no new flag or environment variable enables the behavior.

For example, a successor may prepare a local branch with its own worker name
while its handoff retains the predecessor's pull request branch. Work in the
returned checkout and publish normally:

```bash
agentihooks swarm <id> prepare
cd <returned-worktree>
agentihooks swarm <id> publish \
  --message "Document continuation publication" \
  -- docs/pillars/swarm.md
```

The returned `branch` should name the predecessor's pull request branch, and
`head` should match that pull request's updated head. The local upstream also
tracks the retained branch. Keep using the existing pull request; do not push
the prepared branch separately to publish the same commit. From the repository
checkout, compare the result with GitHub; replace `PR_NUMBER` with the existing
pull request's number:

```bash
gh api 'repos/{owner}/{repo}/pulls/PR_NUMBER' \
  --jq '{branch: .head.ref, head: .head.sha}'
git rev-parse --abbrev-ref '@{upstream}'
```

If the retained ref is missing or fails ancestry, `publish` tries its other
recorded candidate before falling back to the local branch, as described
above. `push-stop` falls back directly to the worktree's own branch. Thus a
restacked successor that no longer continues the retained history may publish
a new branch instead.

Both push paths use a lease when the target differs from the local branch.
A remote branch deleted while its tracking ref remains stale is refused
rather than recreated; a changed remote ref can also reject the push. Read the
remote state and reconcile the continuation before retrying. Removing the
lease or pushing the same commit to a second branch defeats this protection.

See [continuation publication](../reference/mutation-gate.md#continuation-publication)
for checking which branch received the push.
Delivered by [pull request 4076](https://github.com/the-cloud-clockwork/agentihooks/pull/4076),
with a [successful focused regression proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39036611380)
and [successful mutation run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39037126637).
Those proofs establish the tested branch selection and gate results; inspecting
one live continuation's workflow runs is a separate operational check.

### Recording a published upstream branch

Run `swarm branch` in the successor's worktree to record an already published
branch. It keeps the task's existing `branch` when the local upstream is
exactly `origin/<that branch>`. Otherwise it records the local branch. It
checks that the chosen branch exists on origin; it does not push commits or
update the per-repository `repository_branches` map. `prepare` and `publish`
maintain that map.

For a task already recording `delivery-fix`, a successor with local branch
`successor-work` can track the existing delivery branch without renaming its
local branch:

```bash
git fetch origin
git branch --set-upstream-to=origin/delivery-fix
agentihooks swarm <id> branch
```

The command returns `branch: delivery-fix`, `branch_repo` and the task name,
plus its existing `pr_url` when present. An arbitrary upstream is insufficient:
the task must already record `delivery-fix`. No upstream, an upstream on
another remote, or an upstream for another recorded name leaves selection on
the local branch. A detached checkout is refused.

Compare all three records from the task worktree; replace the task identifier
and pull request number:

```bash
git branch --show-current
git rev-parse --abbrev-ref '@{upstream}'
agentihooks ledger --slug <id> show | jq \
  '.tasks[] | select(.id == "TASK") | {branch, branch_repo, repository_branches, pr_url}'
gh api 'repos/{owner}/{repo}/pulls/PR_NUMBER' \
  --jq '{branch: .head.ref, head: .head.sha}'
```

The local name may differ. For a continuation updating an existing pull
request, the published target and the pull request head branch should agree.

| Symptom | Action |
|---|---|
| `branch <name> is not on origin; push it first ...` | The selected branch has not been published. Check the task's recorded branch and local upstream before following the suggested push; publish the intended delivery target rather than creating a duplicate branch. |
| `swarm branch` records the successor's local name | Its upstream does not exactly match the task's recorded `origin/<branch>`. Confirm the pull request head and task record before configuring the upstream. |
| `publish` selects a new branch despite an upstream | Check that the upstream is task-recorded, unprotected, and its local origin ref is an ancestor of `HEAD`. Fetch origin and reconcile divergent history; selection does not repair it. |
| `branch` agrees with the pull request but `repository_branches` still names an old local branch | `swarm branch` writes only `branch` and `branch_repo`. A successful `prepare` or `publish` records the selected delivery target in the repository map. |

[Pull request 4418](https://github.com/the-cloud-clockwork/agentihooks/pull/4418)
delivered the preparation and publication correction. Its reported incident
started four duplicate mutation runs on a successor's new branch before the same
commits reached the existing pull request branch. The focused regression was
[red](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39104180650)
and then [green](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39104598310).
These runs prove the tested selection behavior; they do not establish a live
before and after count of mismatched task branches or duplicate mutation runs.

### Resume parked work and publish

Use this sequence as the task's current worker, after reading its handoff and
after its parked dependencies have finished. Replace angle bracket arguments
with the swarm name and explicit files you changed. Worktree and branch names
come from `prepare`.

```bash
agentihooks swarm <id> prepare
```

Change into the returned worktree. For parked work, restack from a clean
checkout before making further changes:

```bash
cd <returned-worktree>
agentihooks swarm <id> restack
```

A successful `restack` clears the prepared upstream, so a parked successor can
publish its own branch after rebasing onto `dev`. A rebase conflict leaves the
parked list intact. Resolve the reported files,
stage the resolved files explicitly, run `git rebase --continue`, and run
`swarm restack` again to finish. Once restacking succeeds and the task changes
are ready, publish the selected files:

```bash
agentihooks swarm <id> publish \
  --message "Document successor publication" \
  -- docs/pillars/swarm.md docs/pillars/index.md
```

Inspect `branch`, `head`, `worktree` and `gate` in the returned result. For a
restacked successor whose history diverged from the predecessor, expect the
prepared branch and its published head. For a retained fast forward
continuation, expect the retained branch. In agentihooks and agentihooks-bundle
rebase that branch and push it straight to `dev`, with
no pull request. In a repository that takes pull requests, open one from it and
record its URL:

```bash
agentihooks swarm <id> pr <pull-request-url>
```

### Repository configuration and failures

There is no separate branch selection flag or environment variable. Configure
the task's repositories explicitly when it spans repositories; prose names in
the task description do not select them. For an existing task:

```bash
agentihooks ledger --slug <id> --as <agent> \
  task set <task> repositories=/absolute/repo,/absolute/other
agentihooks swarm <id> prepare
```

`prepare` returns a worktree and branch per repository. Run `publish` from the
appropriate returned worktree to select that repository; its recorded branch
is kept separately from the others. From a primary checkout, publication can
resolve a sole task repository, but refuses an ambiguous selection when the
task declares several repositories.

Without a `repositories` list, `prepare`, `publish` and `block` take the first
of these that names a checkout on this host whose origin has the same owner as
the swarm repository's. Territory entries that name several checkouts work like
a list of several repositories. `block` looks at the swarm repository as well,
so work left there is not missed:

1. The first word of each territory entry, up to a space, slash or colon:
   `agentihooks-bundle profiles` names agentihooks-bundle.
2. The recorded `branch_repo`, then the repository of the pull request, then
   that of the issue.
3. The swarm repository, which `prepare` reports as the default.

Publication stages only the named files and commits if needed. Unless the
[unchanged publication check](#publishing-unchanged-files) skips the gate and
push, it runs the selected repository's prepush gate, then pushes. A refusal of that gate names
each stage that failed and shows what that stage printed, at most its first and last 20 lines; a line
between them counts the ones left out and names the command that shows them all. A failure reports a `Next:` command;
fix the reported cause and repeat that command. An already committed head is
graded again without an empty commit when the selected remote branch does not
already match it. Missing worktrees require `prepare`;
unrelated tracked changes must be dealt with before publication. Tests run in
CI. A push rejected because the remote changed remains a failure to reconcile;
branch selection does not resolve concurrent remote updates.

The successor branch fix was delivered in [pull request 3385](https://github.com/the-cloud-clockwork/agentihooks/pull/3385).
The regression reproduced a push rejected against the predecessor before the
fix ([red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38723619720));
the corrected publication and continuation cases passed afterward
([green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38725568065)).

### Repositories recorded on another host

A task's `repositories` entries and its `repository_branches` keys are
written on whichever host prepared the task: an absolute path such as
`/home/me/dev/agentihooks-bundle` on the workstation, or a URL or origin
identity. When a successor runs on a hive whose clones live under
`/srv/repos`, `prepare` and `publish` resolve each entry to a checkout on the
host they run on:

1. An entry that is a directory here is used, reduced to its primary
   checkout when it is a worktree. It never falls through to the name search.
2. Any other entry is matched by repository name: the last segment of the
   path, URL or `host/owner/name` form, without `.git`, compared without case.
   The candidates are the checkouts in the swarm repository's parent folder,
   the swarm repository included, and the checkouts the hive scans under
   `HIVE_REPO_ROOT` (default `~/dev`): its direct children and the children of
   any child that is not itself a checkout (see
   [Repos and checkouts](hives.md#repos-and-checkouts)). Only primary
   checkouts are candidates; worktrees, whose `.git` is a file, are skipped.
3. Exactly one checkout must match. None, or several distinct checkouts with
   the same name, is refused before any worktree is created:

```text
repository /home/me/dev/agentihooks-bundle has 0 checkouts named agentihooks-bundle on this host
```

Clone the repository under `HIVE_REPO_ROOT` or beside the swarm repository,
or remove the duplicate clone, then repeat the command. Setting
`HIVE_REPO_ROOT` replaces the default `~/dev` scan root; the search beside the
swarm repository always applies. No other flag or setting changes this.

For an agent of the swarm, when `AGENTIHOOKS_SWARM_REPO` is set and
`AGENTIHOOKS_SWARM` names this swarm, the swarm repository here is the
checkout its launch named in that variable, the hive's own clone on a hive; see
[Swarm commands use the launch checkout](hives.md#swarm-commands-use-the-launch-checkout).

The rest of the task record follows the same name match:

| Record or command | Behaviour on another host |
|---|---|
| `repository_branches` | The key for this host's checkout path wins. Without one, the first key from another host with the same repository name supplies the continuation branch. With neither, the task's `branch` is used, unless `branch_repo` names another repository, or the task declares several repositories and has no `branch_repo`; then a new branch is cut. |
| `prepare` | Creates or reuses one worktree per resolved checkout. Worktrees go under the worktree root, default `~/dev/worktrees/<repo>/<name>`, never inside the checkout folder. A continuation branch is cut from `origin/<branch>`, so the predecessor must have pushed it. When the task has no link, or its link is a commit, and `origin` does not hold the branch, the worktree starts from `dev`; a missing branch of a pull request that did not merge is refused. |
| `publish` from a task worktree | The worktree's repository is accepted when its name matches any declared entry, so a declared repository not cloned here does not block another that is. Otherwise it is refused with `current worktree repository <path> is not in the task repositories`. The worktree's branch must be the agent's own or the task's scoped branch, else `current worktree <path> does not belong to this task`. |
| `publish` from a primary checkout | With one declared repository (or none, meaning the swarm repository), resolves it by the steps above and uses its prepared worktree; without one it fails with `task worktree missing` and names `prepare`. With several it refuses: `publish from the task worktree to select one of its repositories`. |
| `block` | Records the pushed branch of each declared repository that resolves here and skips the ones that do not. Only when none resolves does it fall back to the launch checkout. |

A successful `prepare` or `publish`, and a `block` that finds a pushed branch,
adds a `repository_branches` key for this host's path; the other host's key stays.

Example: the task was prepared on the workstation, its branch `engineer-a` is
pushed, and a hive with clones under `/srv/repos` continues it.

```bash
# The task records, written on the workstation:
#   "repositories": ["/home/me/dev/agentihooks-bundle"]
#   "repository_branches": {"/home/me/dev/agentihooks-bundle": "engineer-a"}

HIVE_REPO_ROOT=/srv/repos agentihooks swarm <id> prepare
# resolves /srv/repos/agentihooks-bundle and returns a worktree from it
# under ~/dev/worktrees/agentihooks-bundle/, continuing origin/engineer-a
```

Delivered in [pull request 5834](https://github.com/the-cloud-clockwork/agentihooks/pull/5834).
The [red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39758053089)
failed with `FileNotFoundError` on a path recorded on another host; the
[green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39758056823)
covers sibling and `HIVE_REPO_ROOT` lookup, a recorded path present here, an
uncloned declared repository, foreign branch records, and zero or duplicate
matches. Tests: `tests/swarm/test_publish_repositories.py`.

### Publishing unchanged files

Repeating `swarm publish` after a successful publication avoids an unnecessary
push when there is nothing new to deliver. After staging the explicit file
list, publish checks the selected branch on `origin` with `git ls-remote`.
If the index has no changes and that remote branch already points at local
`HEAD`, it makes no commit, runs no prepush gate and makes no push.

Run from the task worktree, using repository relative file names after `--`:

```bash
agentihooks swarm <id> publish \
  --message "Document publication behavior" -- docs/pillars/swarm.md
```

Repeat the same command when that file is unchanged. The result includes the
current `head`, the selected `branch` and this `unchanged` field; it has no
`gate` field:

```json
{
  "unchanged": "no changes in the listed files and the remote branch already points at this head; nothing pushed"
}
```

An empty file list also supports publishing a head that is already committed,
without making an empty commit:

```bash
agentihooks swarm <id> publish --message "Publish the committed head" --
```

| Listed files and selected remote branch | Result |
|---|---|
| No staged changes; remote equals local `HEAD` | Skip commit, gate and push; return `unchanged`. |
| No staged changes; remote branch is missing or behind local `HEAD` | Grade the committed head and push it; no new commit or `unchanged` field. |
| Listed files produce staged changes | Commit, grade and push normally. |

No flag, environment variable or additional configuration enables this check;
it is automatic. Repository and delivery branch selection still follow the
[successor publication rules](#publishing-after-a-successor-prepares-a-branch).
For a task with several repositories, use the appropriate prepared worktree;
the comparison applies to that repository's selected delivery branch.

A clean file list alone does not mean nothing needs publishing: a local commit
may still be absent from origin. A different remote head takes the normal gate
and push path, including when histories diverge; the check does not repair a
rejected push. A failed remote lookup is a publication failure, not proof that
the remote matches. Follow its reported `Next:` command after resolving access
or connectivity. Unrelated tracked changes are still refused before staging;
resolve them before retrying, including when passing an empty file list.

Delivered in [pull request 4549](https://github.com/the-cloud-clockwork/agentihooks/pull/4549).
The [red CI proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39139111507)
observed the unnecessary push; the
[green CI proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39139298958)
covered unchanged and empty lists, matching remotes, and missing or behind branches.

### Publishing under panic mode

The panic guard reads Bash command text, so it never sees a push that
`swarm publish` makes from its own process. Publish therefore asks the same
rule itself. When a push is due, after committing the listed files and before
running the prepush gate, it reads the panic of the swarm named on its command
line, `agentihooks swarm <id> publish`. While that panic holds, publish refuses
unless the branch it would push is a registered fix of the worktree's
repository and the worktree's git config cannot route the push elsewhere. A
session on a fix branch follows the same rule for a plain `git push`; see
`agentihooks swarm <id> panic` under [Commands](#commands).

| Situation | Result |
|---|---|
| No panic holds the swarm named on the command line | Grade and push as usual. A panic on another swarm does not hold this publish. |
| Panic holds; the pushed branch is a registered fix of the worktree's repository; git config cannot route the push | Grade and push as usual. |
| Panic holds; no fix registers the pushed branch for that repository | Refuse before the gate; nothing is pushed. |
| Panic holds; the branch is registered, but git config can route the push | Refuse before the gate; nothing is pushed. |
| Panic holds; the only fix that could register the branch is a pull request whose head branch cannot be read from GitHub | Refuse before the gate; nothing is pushed. |
| Nothing new to publish and origin already points at `HEAD` | No panic check: the [unchanged result](#publishing-unchanged-files), nothing pushed. |
| The swarm store cannot be reached, or reading the panic fails with a Redis error | Grade and push as usual: the check fails open, like the guard. |

A registered fix is one `--fix` link of the panic:

- a branch link `https://github.com/OWNER/NAME/tree/BRANCH` whose repository
  is the one the worktree's `origin` names and whose branch is the pushed
  branch, matched without a GitHub read, or
- a pull request link in that repository whose head branch is the pushed
  branch, read from GitHub on each check. A fix pull request whose head
  branch cannot be read registers nothing, so a branch link keeps a fix
  publishing when GitHub is unreachable.

The check tests the branch publish pushes, the
[delivery branch](#publishing-after-a-successor-prepares-a-branch): the
task's recorded branch when an open pull request delivers it and the worktree
descends from it, otherwise the branch checked out in the worktree. A
successor continuing a registered fix pull request from a worktree on its own
branch still publishes to that pull request's branch. Publish writes that
branch to the task's `branch` field before the check, so the task record
names the branch a refusal tested.

Git config can route the push when the worktree's `git config --list` holds
any of:

- `remote.origin.push`, `remote.origin.pushurl` or `remote.origin.mirror`;
- `remote.pushDefault`, or any `branch.<name>.remote` or
  `branch.<name>.pushRemote`, naming a remote other than `origin`;
- `push.default` other than `simple` or `current`;
- a `url.<base>.pushInsteadOf` rewrite;
- `push.followTags` set to anything but `false`, `no`, `off` or `0`.

More than one push url on `origin` also counts, since git pushes to every one,
and so does a config git cannot read.

The check applies to every caller, the swarm's master included: the master
is never frozen by panic, but its publish of an unregistered branch is
held like any other session's. No flag or environment variable enables it.
The panic is read from the swarm store every `agentihooks swarm` command uses:
`AGENTIHOOKS_HIVE_REDIS_URL` when it is set and the deployment is not local,
otherwise `AGENTIHOOKS_SWARM_REDIS_URL`, or the local default.

#### A refused publish

The command exits with status 1 and prints the panic refusal with the command
to repeat:

```text
swarm: BLOCKED: panic mode holds swarm rig-grade-swarm (60 errors in the last hour). Its sessions' pushes, reruns, dispatches and deploys wait until the master's fix brings it back to business as usual; agentihooks swarm rig-grade-swarm panic status shows the level.; Next: agentihooks swarm rig-grade-swarm publish --message 'Fix the stale tick' -- scripts/swarm/tick.py
```

The parenthesis carries the panic reason: `<count> errors in the last hour`
for an automatic panic, `pressed on swarm <id>` for one engaged by hand. A
hand press on an automatic panic keeps the automatic reason. The refusal is
also logged to syslog as a `swarm_publication_refused` event with the swarm,
the task, the reason and the branch the task recorded for that repository
before this publish.

A refused publish leaves:

- the commit of the listed files in the worktree, since publish commits
  before it checks;
- the task's branch record written, as on any publish;
- no prepush gate run and nothing pushed to origin.

Repeat the `Next:` command once the panic clears, at business as usual or on
`panic off`, or once the master registers the branch as a fix. When the listed
files are unchanged since the refusal, the committed head is then graded and
pushed with no new commit.

#### Publishing a fix during panic

The master registers the fix, then the fix's engineer publishes it:

```bash
# master: register the fix branch, or its pull request
agentihooks swarm <id> panic on --fix https://github.com/the-cloud-clockwork/agentihooks/tree/engineer-323133-42
agentihooks swarm <id> panic on --fix https://github.com/the-cloud-clockwork/agentihooks/pull/12345

# confirm the panic and its level
agentihooks swarm <id> panic status

# engineer, in the fix worktree: publish to the registered branch
agentihooks swarm <id> publish --message "Fix the stale tick" -- scripts/swarm/tick.py
```

`panic on --fix` adds fixes to a panic already on. The publish result is the
usual one, with `branch`, `gate` and `head` among its fields.

#### Troubleshooting

| Symptom | Check |
|---|---|
| Refused although the fix is registered | Compare the task's recorded `branch` (`agentihooks ledger --slug <id> get tasks/<task>`), which publish wrote before the check, with the fix link's branch or the fix pull request's head branch; they must match exactly. Compare `git remote get-url origin` in the worktree with the fix link's `OWNER/NAME`: a fix in another repository does not register this one. For a pull request fix, check that `gh pr view <url> --json headRefName` answers from that host, or have the master add the branch link. |
| Refused on a registered branch with matching names | Read the worktree's routing config with `git config --list` and `git remote get-url --push --all origin`. Remove the routing key, or the extra push url, then repeat the `Next:` command. |
| Publish pushed while a panic was on | Check that the panic holds the swarm named in the publish command (`agentihooks swarm <id> panic status`), that the pushed branch is not a registered fix, and that the swarm store was reachable from that host: an unreachable store lets the push through. |
| A plain `git push` is denied but publish pushes the same unregistered branch | A release from before [pull request 11718](https://github.com/the-cloud-clockwork/agentihooks/pull/11718) has no publish check. With the Python that runs `agentihooks` on that host, `python -c "import inspect; from scripts.swarm import publish; print('held_push' in inspect.getsource(publish.grade_and_push))"` prints `True` when the installed release holds publish; `False` means it predates the check. |

Delivered in [pull request 11718](https://github.com/the-cloud-clockwork/agentihooks/pull/11718).
The tests mapped to feature `panic-publish-holds` in `feature-map.json` cover
the refused publish that pushes nothing, the check of the pushed branch from
another checkout branch, the routing config refusal and the unreachable store.

### Publishing through the lab

`--via lab` grades the committed head on the CI lab before origin sees it, so the task branch on
GitHub moves only after a green lab grade. `--direct` keeps the lab push but does not wait for its
grade.

```bash
agentihooks swarm <id> publish --via lab --message "Fix the stale tick" -- scripts/swarm/tick.py
agentihooks swarm <id> publish --via lab --direct --message "Fix the stale tick" -- scripts/swarm/tick.py
```

The publish needs `AGENTIHOOKS_LAB_REMOTE` naming the lab remote of the worktree's repository, and
`AGENTIHOOKS_LAB_REMOTE_TOKEN` in the same environment for the push to authenticate.
[Workspaces that carry the lab remote](../reference/ci-lab.md#workspaces-that-carry-the-lab-remote)
describes both and the repository name rule. The commit, the panic check, the prepush gate and the
merge queue check run first, as for any publish. Then publish:

1. Gives the worktree's repository the `lab` remote, or points it at the current URL, and refuses
   when the URL names another repository or is unset.
2. Runs `git -c push.negotiate=true push -o branch=<branch> lab HEAD:refs/grade/<task>`, where
   `<branch>` is the [delivery branch](#publishing-after-a-successor-prepares-a-branch) and `<task>`
   the agent's task. Push negotiation makes git find the commits it shares with the lab first, so a
   worktree behind the lab's history sends only the objects the lab lacks. Git's output is copied
   to standard error, so the publish log shows the lab's `remote: lab grade: <url>` line before any
   push to origin. A failed push, or one whose output
   names no grade url, refuses.
3. Without `--direct`, reads the grade url at once and then every 15 seconds, on the lab's
   [metrics port](../reference/ci-lab.md#grades-of-a-commit) whatever port the url names, each read with a 10
   second timeout, until the newest grade it lists has a conclusion. The wait gives up after 1800
   seconds. Only `success` lets publish continue.
4. Pushes `HEAD` to `origin` and sends the [lab head notice](../reference/ci-lab.md#send-a-head-notice)
   as any publish does.

With `--direct`, step 3 is skipped: origin is pushed as soon as the lab accepted the head and named
its grade url. The lab still grades the head, and the relay acts on that grade as for any pushed
`refs/grade/*` head.

A publish log through the lab, with the result's lab field:

```text
remote: lab grade: http://<lab host>:9108/grades/<sha>
To http://<lab host>/agentihooks.git
 * [new reference]   HEAD -> refs/grade/<task>
```

```json
{
  "lab_grade": "http://<lab host>:9108/grades/<sha>"
}
```

The result carries `branch`, `gate` and `head` as usual, and `lab_grade`, the url publish waited on
or, with `--direct`, the url the lab named. When nothing new is due, the
[unchanged result](#publishing-unchanged-files) pushes neither the lab nor origin.

Every refusal exits 1 with `swarm: ` and the reason, and leaves origin untouched:

| Situation | Reason printed |
|---|---|
| `--direct` without `--via lab` | `publish --direct goes with --via lab`. Nothing is committed |
| `AGENTIHOOKS_LAB_REMOTE` unset, or naming another repository | `publish --via lab needs AGENTIHOOKS_LAB_REMOTE naming the lab remote of this repository` |
| The lab push fails, or names no grade url | `the lab push named no grade url; origin was not pushed: <git output>` |
| A grade read fails: unreachable, not JSON, or no `grades` field | `the lab grade <url> could not be read, so origin was not pushed: <error>`. A single failed read refuses; there is no retry |
| No conclusion within 1800 seconds | `the lab grade <url> has not concluded after 1800 s; origin was not pushed` |
| The newest grade concludes other than `success` | `the lab grade <url> concluded <conclusion>; origin was not pushed` |

Every refusal after the commit keeps the commit in the worktree, and one after the lab push keeps
the head on the lab's `refs/grade/<task>` ref. A red grade relays nothing, so the branch on GitHub
stays where it was. Fix the cause, then run the `Next:` command the refusal prints: it repeats
`--message`, the same `--via lab` and `--direct` flags and the files, so the retry takes the same
lab route.

The lab grades a head when the push moves its grade ref. A head the lab already holds on
`refs/grade/<task>` moves nothing: git answers `Everything up-to-date`, the lab prints no grade url,
and publish refuses with `the lab push named no grade url`. After a refusal that left the head on
the lab, such as a wait that ran out or an unreadable grade, read the url from the log until it
concludes, then either publish the same head without `--via lab` or commit the next change and
publish it through the lab.

A plain `git push` to `lab` meets the same guards as a push to origin; see
[Guards on a lab push](../reference/ci-lab.md#guards-on-a-lab-push).

Delivered in [pull request 11983](https://github.com/the-cloud-clockwork/agentihooks/pull/11983).
The tests mapped to feature `lab-remote-in-workspaces` in `feature-map.json` cover the grade before
origin on green, origin left alone on red, `--direct`, the missing remote, a push with no grade
url, the wait running out, an unreadable grade and the refused `--direct` alone.

### Fallback gate for repositories without their own

When publication requires a push, `publish` runs the repository's own gate
when the worktree holds
`scripts/ci_prepush.py` or `scripts/ci_prepush/__main__.py`. Otherwise it runs
the AgentiHooks touched Python fallback, and the publish result names it in
its `gate` field:

```json
{"gate": "AgentiHooks touched Python fallback"}
```

The fallback reads the repository's own ruff configuration for lint and
format; its size and complexity limits are fixed and ignore that
configuration. It grades against the merge base of the worktree's local
`origin/dev` ref and `HEAD`; `publish` does not fetch that ref first. It looks
only at `.py` files that the branch adds, copies, modifies, renames or changes
type and that still exist. A branch with no such file passes with
`Graded 0 changed Python files`.

The gate runs three stages over the whole set of changed files. A stage runs
only when every earlier stage found nothing:

| Stage | What fails |
|---|---|
| Lint | A `ruff check` finding whose lines meet a line the branch added or changed. Every line of a new file counts as changed; a renamed file counts only its edited lines. A syntax error fails wherever it sits in the file. |
| Format | A line that `ruff format` would rewrite, when that line is a changed line. A blank line `ruff format` wants to insert before a changed line counts. |
| Size and complexity | A touched function over 300 lines or over the complexity limits (`C901` above 12, `PLR0912` above 12 branches, `PLR0913` above 7 arguments), or a changed file over 3000 lines, unless the unit was already that large at the merge base and did not grow, or the base allowlist permits it. A function is touched when its syntax tree differs from the merge base; moving it without changing its body does not touch it. |

Changed lines come from `git diff -U0` between the merge base and the
worktree, which matches `HEAD` once `publish` has committed the listed files.
Findings on lines the branch never touched pass, so an old offender in a file
does not block every push that edits that file. For example, with
`label = f"plain"` already on dev, a branch that changes only the line above
it publishes and the result carries the fallback `gate` and the new `head`.
The same `F541` on a line the branch adds, here line 3, fails the
publication:

```text
AgentiHooks touched Python fallback for /home/me/dev/worktrees/litellm-state/eng-1: ... publish_gate.py failed: AgentiHooks touched Python fallback: /home/me/dev/worktrees/litellm-state/eng-1
mod.py:3:9: F541 f-string without any placeholders; Next: agentihooks swarm <id> publish --message ... -- mod.py
```

#### Suppressions

The fallback runs ruff with `--ignore-noqa`, matching its complexity rules, so
a `# noqa` comment does not clear a finding on a changed line. Fix the line
instead. For an intentional re-export, write `import name as name` or list the
name in `__all__`; ruff accepts both without a suppression. Old suppressed
lines outside the diff still pass, because they are not changed lines.

#### Touched functions

The size and complexity stage grades a function only when its syntax tree
differs from the same named function at the merge base. The comparison
ignores line and column positions, so reformatting, rewrapping or reindenting
a function, moving it within the file, or editing comments inside it leaves it
untouched and ungraded, however far over a limit it already is. A change to
its statements, arguments, decorators, default values or docstring touches
it, as does a change to a function nested inside it. Every function in a new
file, and a function new to a file, is touched. File length is graded for
every changed file.

Function names are qualified by their enclosing classes and functions
(`Reconciler.apply`, `outer.inner`); a repeated name in one file gets a
counter (`handler#2`).

#### Shrink only allowlist

The fallback reads `tests/SIZE_ALLOWLIST.json` from the merge base, never from
the worktree, so an entry added or raised on a branch has no effect on that
branch's push. A repository without the file has no allowlist. The file uses
the `scripts.size_limits` format: function entries are keyed
`<path>::<qualified name>`, file entries by path.

```json
{
  "scripts/reconcile.py::reconcile_unit": {"C901": 25, "PLR0912": 25},
  "scripts/reconcile.py::Reconciler.apply": {"PLR0913": 9, "function-lines": 340},
  "scripts/reconcile.py": {"file-lines": 3400}
}
```

`C901`, `PLR0912` and `PLR0913` grade the rule of that name, `function-lines`
the function length and `file-lines` the file length. A listed unit's cap is
the smaller of its listed value and its merge base value when the unit is
already over its limit at the base, and the listed value otherwise. An
allowlisted offender that is over its limit at the base can therefore stay
the same size or shrink, never grow, and raising its entry gives it no extra
room. Over its cap it fails with `grew from <cap> to <head>`.

Measured in [pull request 4082](https://github.com/the-cloud-clockwork/agentihooks/pull/4082)
on litellm-state `origin/dev` 53949d4, `scripts/reconcile.py`, a file with ten
existing complexity offenders, among them `reconcile_unit` at `C901` 25:

| Change | Result |
|---|---|
| A format only rewrite of 175 lines, including `reconcile_unit` | Passes: no function's logic changed |
| A new 8 argument function carrying `# noqa: PLR0913` | Fails: `proof_wide PLR0913 ... (8 > 7)`; the suppression is ignored |
| One extra branch planted in `reconcile_unit` | Fails: `C901` and `PLR0912` grew from 25 to 26 |

#### Reports and failures

A failed gate stops the publication. The error names the fallback and the
worktree, carries the gate's report together with anything ruff itself writes
to its error stream, and ends with the `Next:` command to repeat after the fix. Each
finding is one report line:

| Report | Meaning |
|---|---|
| `path:row:column: CODE message` | A lint finding on a changed line, or a syntax error anywhere in the file. |
| `path:row: would reformat a changed line` | `ruff format` would rewrite that changed line; `row` is the first such line. Run `ruff format path` and review the diff. |
| `path: name RULE message` | A touched function over a complexity limit. |
| `path: name exceeds 300 lines` or `path: file exceeds 3000 lines` | A touched function or changed file over its size limit. |
| `path: name lines grew from N to M`, `path: file lines grew from N to M` or `path: name RULE grew from N to M` | A function, file or complexity measure already over its limit at the merge base, or listed in the allowlist, grew above its base value or cap `N`. |
| `ruff check exited N` or `ruff format exited N` | Ruff could not run, usually an invalid ruff configuration in the repository. When ruff writes its own error, the publication error shows that text too. |

On a pass the gate records the passing head, which `publish` requires before
it pushes, and the publish result is printed without the gate's report. To see
the full report, ending in `Graded N changed Python files`, run
`python -I <agentihooks>/scripts/swarm/publish_gate.py` from the worktree with
a Python that has ruff installed. A passing manual run records the head too.
Tests never run in the fallback; they run in CI.

The changed line grading was delivered in [pull request 4116](https://github.com/the-cloud-clockwork/agentihooks/pull/4116).
Before it, a one line change to the litellm-state drift script failed on five
old findings it never touched; with it, the same change graded and passed.
The test that an old offender outside the diff passes failed before the fix
([red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39044563913))
and passed after it
([green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39045831977)).

## First read before seated work

The `first-read` gate applies to swarm members and quick seats on Claude Code
and Codex. It defaults to `enforce`, refusing ordinary calls until the
session runs `agentihooks seat brief`. The successful command sets a local
session marker; compaction clears it. Standalone sessions are outside the gate.
Seat brief, the profile canary, the opening prompt Read, ToolSearch and condition
tools stay available before the marker exists.

The gate catalogue exposes `first-read-gate` through the normal swarm gate
controls. `observe` permits calls and records denials, `enforce` blocks them
with a reason naming seat brief, and `off` disables the check. The package
conditions and marker lifecycle are described in
[First read for seated sessions](../hooks/conditions.md#first-read-for-seated-sessions).

## One push per pull request

In a repository whose checks start on a pull request, every push to an open pull
request can cancel the checks in progress and start others. In this repository
no pull request starts the Tests workflow. The `one-push` gate keeps a swarm worker's
pull request to one push in the normal case: the pull request opens only after
review closes and the reviewed work is on origin, and no push lands while its
checks still run unless one is already red.

The gate ships as the condition `pre-bash.git+bash.gh-one_push.py` in the
`engineer`, `cicd` and `qa` package roles. It runs on every Bash call whose
command runs `git` or `gh`, and acts only on calls that run `git push`,
`gh pr create` or `gh pr ready`, including inside a chain such as
`cd <checkout> && git push`. The directory it checks is the session's working
folder joined with the call's `workdir` and any `cd` or `git -C` in the command.
Codex 0.162.1 sends no `workdir` in its shell hook payload; the hook reads
the folder the model gave `exec_command` from the session's rollout, as
described in [Shell working folder](../reference/CODEX-COMPAT.md#shell-working-folder).

### Who it applies to

The gate decides only for a session pinned to a swarm task: it has a swarm and
an agent name (`AGENTIHOOKS_SWARM`, `AGENTIHOOKS_AGENT_NAME`, or the session
registry), a task (`AGENTIHOOKS_SWARM_TASK`), and its agent name is in the `eng`
or `ci` lane. The lane comes from the agent name, never the role, so a session
running the `qa` or `cicd` role is gated when it holds an `eng` or `ci` seat.
The master, planners, the operator's own sessions and any session outside a
swarm pass every call.

### Opening a pull request after review

`gh pr create` and `gh pr ready` are refused until both of these hold:

- **One reader ran for the task.** A `standards-reader` or a `spec-reader`
  sub-agent was launched for the current task; either one is enough. The
  `subagents` gate counts a launch through the Agent or Task tool when its `name` or
  `subagent_type` is one of those two. This part applies to Claude sessions
  only (`AGENTIHOOKS_TARGET` unset or `claude`); Codex and Copilot sessions skip
  it.
- **The checkout is saved on origin.** `git status` in the checkout shows no
  modified tracked files, and `HEAD` has no commits missing from every
  `origin` remote branch. Untracked files are ignored. A folder that is not a
  git checkout passes.

A draft stays open for the block path: `gh pr create --draft` (or `-d`) and
`gh pr ready --undo` pass. The refusal names what is owed and the draft path.
The gate prints each refusal on one line; the examples here are wrapped for
width:

```text
agentihooks and agentihooks-bundle take no pull request into dev: land the
branch as your opening prompt says. In any other repository open the pull
request once review closes, so one push carries it: launch one reader
sub-agent, named standards-reader or spec-reader, on the committed diff and
close its findings; commit and push the uncommitted changes. A draft pull
request for a block stays allowed there: gh pr create --draft, then agentihooks
swarm <swarm> block "<why>"
```

The usual order for a worker in a repository that takes pull requests is therefore:

```bash
agentihooks swarm <swarm> publish --message "<commit message>" -- <files>
agentihooks swarm <swarm> review        # start the review
# launch the standards-reader sub-agent, fix every finding, publish the fixes
gh pr create --base dev --title "<title>" --body "<body>"
agentihooks swarm <swarm> pr <pull request url>
```

### Review round counters

Each `swarm review` call spends one round from a counter the task's state
chooses. Every counter allows three rounds. The third round on any counter
returns the closed review text as `notice`; a fourth call on the same counter
is refused with `task <task> gets no fourth review round.` followed by that
text.

| Task state when `review` runs | Counter spent |
|---|---|
| No pull request recorded (`pr_url` empty) | `rounds-before-pr` |
| The recorded pull request is the task's first one | `rounds` |
| A later pull request, such as the second half of a split | `rounds-<sha256 of the pull request URL>` |

The first pull request is written once, on the first `review` that sees a
recorded pull request: the first entry of `split_pulls` when the task is split,
otherwise its `pr_url`. Later calls read it back under a file lock, so two
reviews racing on a fresh pull request agree on which one is first. The first
pull request is the one the first review sees: when `swarm pr` records one
pull request and then another before any review, the second one is the first
pull request and counts as `rounds`; the replaced one spends no rounds.

Rounds spent before a pull request exists therefore never count against the
first pull request recorded later. A worker who runs three review rounds, then
opens and records its pull request with `swarm pr`, starts that pull request at
round one:

```bash
agentihooks swarm <swarm> review   # {"task": "t1", "round": 1}       rounds-before-pr
agentihooks swarm <swarm> review   # {"task": "t1", "round": 2}
agentihooks swarm <swarm> review   # {"task": "t1", "round": 3, "notice": "..."}
agentihooks swarm <swarm> review   # refused: no fourth review round
agentihooks swarm <swarm> pr https://github.com/<org>/<repo>/pull/12
agentihooks swarm <swarm> review   # {"task": "t1", "round": 1}       rounds
```

The counters live as files under
`~/.agentihooks/swarm/<swarm>/gates/reviews/counts/<task>/`, beside the
`first-pr` file. The proof loop health finding in `agentihooks swarm <swarm>
status` reads every counter of a task and judges its largest one against
`AGENTIHOOKS_HEALTH_REVIEW_ROUNDS`, so three rounds before the pull request
and one after it count as three, never four.

Rounds a task spent before the separate counter shipped sit in `rounds`, which
stays bound to the task's first pull request; only rounds started afterwards
with no pull request count apart.

### Pushing while checks run

A `git push` from a task session is refused when all of these hold:

1. The task records a pull request URL (`swarm pr`).
2. The push goes to that pull request's repository. The remote is the first
   positional argument, as a URL or a remote name, and `origin` when none is
   given. A push to another GitHub repository passes; a remote that is not a
   GitHub URL is treated like the pull request's repository.
3. The push writes the task's recorded branch. Each refspec's destination
   counts; no refspec, or `HEAD`, means the current branch. A task with no
   recorded branch skips this test. A push to the `lab` remote writes the
   branches its `-o branch=<name>` push options name, which the lab relays to
   GitHub on a green grade; a lab push without one writes no branch and always
   passes. See [Guards on a lab push](../reference/ci-lab.md#guards-on-a-lab-push).
4. The pull request is open and nothing is red: no required check failed, and
   the required gate job did not end skipped with nothing left running.
5. The pull request waits in the merge queue, or its checks are running. Checks
   run while a current workflow suite has not completed, a check result is
   pending, or a required check has not reported yet.

`git push --dry-run` (`-n`) and `git push --delete` (`-d`) always pass. A red
check lifts the refusal at once, so the agent can push its fix without waiting
for the other checks to finish. The push also passes when the task's pull
request URL is not a GitHub pull request link or GitHub cannot be read: the gate
refuses only on a pull request state it has seen.

While checks run, the refusal points to a checked wait:

```text
checks still run on <pull request url> and none is red: a push now cancels them.
Wait with agentihooks swarm <swarm> wait --on checks <pull request url>, then push
once they resolve, or as soon as a check goes red
```

```bash
agentihooks swarm <swarm> wait --on checks <pull request url>
# the tick ends the wait when the checks resolve; push then
git push
```

While the pull request waits in the merge queue, a push would drop it from the
queue, so the refusal asks for an explicit dequeue first:

```bash
agentihooks swarm <swarm> merge dequeue <pull request url>
git push
```

### Configuration

The gate's swarm mode is set by the operator or the master, on the ledger
page's Gates controls or from the command line:

```bash
agentihooks swarm <swarm> set one-push-gate=deny        # default: refuse and log
agentihooks swarm <swarm> set "one-push-gate=log only"  # let the call through, log the would-be refusal
agentihooks swarm <swarm> set one-push-gate=skip        # do not run the check
```

`swarm status` reports the mode in `gate_modes`. Inside a swarm the gate reads
only the swarm config; `AGENTIHOOKS_GATE_ONE_PUSH` picks the mode only outside a
swarm or when the config cannot be read.

To let an agent past the gate, the operator or the master runs
`agentihooks swarm <swarm> lift <agent> one-push`. When the agent's task records
a pull request, the lift belongs to the task and holds until that pull request's
head moves; the push that moves the head ends it. The command prints the
head it is bound to. A task with no pull request gets a one hour lift. The
operator can also type `lift the one-push gate` in the agent's pane, outside a
pasted block, which lifts the gate for that session for one hour.
Every refusal, logged would-be refusal and lift is a row in the swarm gate log.
A gate that raises lets the call through and records a `fail-open` row.

### Troubleshooting

| Symptom | Cause and action |
|---|---|
| `gh pr create` refused although a reader reviewed | The reader was launched under another name. Launch it with `name` or `subagent_type` set to `standards-reader` or `spec-reader`. A launch is counted only while the `subagents` gate runs: with `subagents-gate=skip` no reader is counted and every non draft open is refused, so set `one-push-gate` to `log only` or `skip` too. |
| Refused for `uncommitted changes` with nothing to commit | A tracked file changed in the checkout the command runs in. Check `git status` in the folder named by `workdir`, `cd` or `git -C`, not the session's starting folder. |
| Refused for `commits not on origin` | `HEAD` holds a commit no `origin` branch has. Publish it with `swarm publish`, then open the pull request. |
| A Codex agent is refused for `commits not on origin` or `uncommitted changes` while its worktree is clean and on origin | The refusal ends with `Checked worktree: <folder>`. When that is the session's starting folder while the command was meant for a worktree, the hook may have found no `workdir` for the command in the rollout's newest `exec` program. Print that program as shown in [Shell working folder](../reference/CODEX-COMPAT.md#shell-working-folder): the decoded `cmd` must equal the shell command exactly, every matching call must name the same `workdir`, and every string in the program must decode. Otherwise put `cd <worktree> &&` at the start of the command. |
| A push is refused although the checks look finished | The gate counts as running a required check that has not reported yet, a check result still pending, and a current workflow suite that has not completed, including one still queued. Wait with `--on checks`. |
| A push to another branch is refused | The task records no branch, so every push to the pull request's repository is checked. Once the task records its branch (`swarm publish` records it; the `push-stop` gate only names it in a ledger comment), a push whose destination is another branch passes. A push to another GitHub repository always passes. |
| The gate never refuses | The session is not pinned to an `eng` or `ci` task, the mode is `skip` or `log only`, or a lift holds. Check `swarm status --json` for `gate_modes` and the agent's `gates`. |

The gate was delivered in [pull request 2116](https://github.com/the-cloud-clockwork/agentihooks/pull/2116);
[pull request 4736](https://github.com/the-cloud-clockwork/agentihooks/pull/4736)
made it count commits in the folder the command runs in, and
[pull request 4804](https://github.com/the-cloud-clockwork/agentihooks/pull/4804)
gave Codex shell calls their `exec_command` folder, and
[pull request 5676](https://github.com/the-cloud-clockwork/agentihooks/pull/5676)
read JSON quoted keys and added the checked worktree to readiness refusals.

## Promotion fixer intake

The tick runs the promotion watch for every swarm, each pass. The watch reads the newest finished gate run of Tests on
`dev`. For a red run it files one urgent `ci` task per failed job with a new cause. When it files, or no promotion
alert is live, it raises a promotion alert on the ledger, and it sends the master an inbox item for the new tasks. The
tasks are named `promo-<run id>-<n>`. For a later green run whose release run succeeded it closes
those tasks and the alert; a green run whose release was cancelled or is missing leaves them open. While the release runs the watch waits and reads the gate again;
a red release raises the alert and files its task like a red gate job.
Several swarms can watch one repository, a watched swarm and its Doctor most often. Only one of them, the intake
owner, files and closes promotion fixer tasks for that repository. A failed check of one run is filed once, in the
owner's ledger.

### Choosing the owner

Each repository has one owner record in Redis, `agentihooks:swarm:promotion-owner:<identity>`. The identity is the
SHA-256 of the repository's git common directory (`git rev-parse --path-format=absolute --git-common-dir`). The
primary checkout and all of its worktrees share one identity, and separate clones get separate ones. When `git` is
missing or the path is not a repository, the resolved checkout path is the identity. `AGENTIHOOKS_SWARM_KEY_PREFIX`
replaces the leading `agentihooks`.

Each pass works under the record's lock, `<record>:lock`, held for at most 300 seconds. A swarm that finds the lock
taken skips the pass and tries again on its next tick. Under the lock the watch elects the owner:

1. The candidates are every running swarm whose repository has the same identity. Proof swarms (`proof-…`) are
   never candidates and never run the watch.
2. While the recorded owner is still a candidate, it stays the owner, even when a swarm it would lose to starts
   again.
3. Otherwise the new owner is the first candidate by name that is not a Doctor of its linked swarm, so a watched
   swarm wins over its Doctor even when the Doctor's name sorts first. When only Doctors run, the first Doctor by
   name owns intake. When no swarm is running, the swarm running the pass takes it.
4. A new election writes `owner`, the former owner as `previous` (empty on the first election), and a
   `swarm:<owner>` field, which is never removed. The `swarm:` fields are the history of every swarm that has owned
   intake for the repository.

Every other swarm returns from the watch with no action. Its ledger gets no promotion task or alert.

### Handover

An owner that stops, pauses, drains or is removed stops being a candidate. The next pass by another running swarm on
the repository elects a new owner with no command from anyone. The new owner continues from the old one's state:

- **Handled runs.** The record's `seen` field holds the newest run the owners have handled. The new owner starts from
  the higher of that value and its own, so it does not file a run the old owner already handled again.
- **Active repairs.** Before it files, the owner collects the causes held by promotion tasks that are not done in its
  own ledger and in the ledger of every swarm in the history. A cause is the failed job and its failure text with
  hashes and numbers masked, so the same failure on a later run matches. A cause already held by such a task in a
  former owner's ledger is not filed again. That task, its claim, comments and proof stay where they are.
- **Green runs.** A green run closes the open or blocked tasks whose id starts with `promo-` and whose failure a test
  pins, and the live promotion alerts, in the owner's ledger and in every former owner's ledger. It then releases every
  held cause that is not claimed, in `pr` or left open, so the next red run with the same cause files a fresh task
  ([Held causes and the green run](#held-causes-and-the-green-run)).

### Repeated observations and failed writes

The watch reads GitHub at most once a minute per swarm and handles a run only once. A run already handled, a task id
already in the ledger and a cause held by a task that is not done are all skipped, so every pass over the same red run
files nothing new.

The owner records a task's cause in its held causes before it writes the task to the ledger. When the ledger refuses
the write, the tick prints `scripts.swarm.promotion_watch.refresh skipped, the ledger refused its write: <reason>` to
its standard error: the user journal
(`TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now`),
or `swarm-tick.log` in the runtime directory for a scheduled tick. The run is not marked handled, and the held cause
is dropped on the next pass because no live task carries it. The next pass by the owner, or by a new owner after a
handover, files the same `promo-<run id>-<n>` task once.

When the log of a failed unit job cannot be read, the watch leaves the run unhandled and reads it again on the next
pass. It counts those passes per run and job in `<prefix>:swarm:<id>:promotion:unread-logs`. After three passes it stops
reading that log, files the fixer by job name with the words `its log could not be read in 3 passes`, and raises the
promotion alert naming the run and the job. A job whose annotations carry an outage sign also keeps its own fixer;
the alert classifies its [infrastructure outage](#runner-outage-runs) as diagnostic evidence. Until the third pass the other failed jobs
of the run wait too. The counts are deleted when the run is marked handled. The number of passes is fixed in
`scripts.swarm.promotion_watch` (`UNREAD_PASSES`). No setting changes it.

A gate run grades its own commit even after `dev` has moved on, so a newer commit alone excuses no failed job: a `sonar`
job that failed on its own files its fixer like any other. Failed jobs that lost their runner, or failed on another CI
infrastructure fault, retain their own job fixers and share an [infrastructure outage](#runner-outage-runs)
classification in the alert.

### Held causes and the green run

Every promotion task the watch files maps its id to its cause in the swarm's promotion jobs record,
`<prefix>:swarm:<id>:promotion:jobs`. Before it files for a red run, the owner reads that record in its own ledger and
in every former owner's ledger. A cause counts as held while its record entry survives and its task is not done in that
ledger. A failed job whose cause is held files no task, so a fixer already at work is not filed twice.

A green dev gate run clears that hold. A run whose release run succeeded counts as green when its only red jobs are
mutation jobs and the `Gate — Required` summary. For the owner and for each former owner, the watch:

1. Closes the promotion tasks that are `open` or `blocked` and need no further test, with the comment `A later dev gate
   run of Tests passed, so the swarm closed this promotion task.` and the link of that run, and clears the live promotion
   alerts. One pass closes at most 50 tasks over all these ledgers, in one write and one write for their comments. The
   rest keeps its held causes and closes in the next passes, and the run counts as handled once no task waits.
2. Removes from the promotion jobs record every task id that it did not leave open and that is not `claimed` or `pr` in
   the ledger as the watch read it at the start of the pass.

Every fixer carries the regression contract (`contract.regression` is `yes`), and so do both tasks the Doctor files for
a health finding. A fixer with that contract closes on a green run in one of these cases:

- **A commit of its own.** A commit on `dev` after the red commit names the fixer or its issue and adds or changes a
  test file.
- **The failed test itself.** A unit test failed, and any commit on `dev` after the red commit changed that very test.
- **No new test is due.** The `lint` job or the Sonar quality gate found it, so the check that found it stays, or no
  runner took the job, so no code failed. The comment says which.

Any other fixer stays open with a comment that names the missing test, and keeps its cause. Lost coverage lines, a
missing coverage shard and a failure the watch cannot tell apart are among those. A fixer without the contract was filed
before it and closes on any green run. No release waits on a fixer: the alert clears and the release is announced
either way.

The watch reads at most the newest 1,000 commits for this (`PAGES` in `scripts.swarm.fixer_pin`), since an earlier green
run judged the older ones. When GitHub does not answer, no fixer that needs the read closes, and the watch judges the
run again on the next pass, for at most three passes.

The removal does not depend on the close. A task the ledger keeps `blocked` through the close, or one closed by hand,
keeps its state and its comments but no longer holds its cause. The next red run that fails on the same cause files a
fresh `promo-<run id>-<n>` task, an alert and a master item as for any new cause.

A task that is `claimed` or in `pr` keeps its record entry through the green run, so a later red run of the same cause
files nothing while someone works it. Once that task is done, the next pass that handles a run drops its entry.

The states are fixed in `scripts.swarm.promotion_watch` (`CLOSABLE` for the close, `WORKING` for the kept entries). No
setting changes them.

#### The 18 October coverage ratchet runs

Before this rule, the green run only closed tasks and the record dropped an entry only when its task reached `done`.
A task the ledger left `blocked` held its cause for good.

| Run | Conclusion | Created (UTC) | What intake did |
|---|---|---|---|
| [39090224669](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39090224669) | failure | 18 October 02:28 | Filed `promo-39090224669-0` for `coverage-ratchet` in the watched ledger. The master blocked it at 02:44 |
| [39101112212](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39101112212) | success | 18 October 05:36 | Closed nothing for that task, which stayed `blocked`; its cause stayed in the record |
| [39137430735](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39137430735) | failure | 18 October 14:45 | First of four red `coverage-ratchet` push runs. Each was skipped as held and filed nothing, though the promotion alert was open |
| [39153983422](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39153983422) | success | 18 October 18:24 | Same as the first green run |

The tick journal showed `scripts.swarm.promotion_watch.refresh` ending with outcome success for both swarms on every
pass, because skipping a held cause is a normal outcome. The watched master filed the fixer, watched task `t1116`, by
hand.

#### Checking a silent red run

When a red dev gate run files no fixer while its alert is open, compare the held causes with the task states:

```bash
SLUG="<swarm id>"
P=${AGENTIHOOKS_SWARM_KEY_PREFIX:-agentihooks}
agentihooks swarm-key "$P:swarm:$SLUG:promotion:jobs"   # task id, then its held cause
agentihooks ledger --slug "$SLUG" show | jq -r '.tasks[] | select(.id | startswith("promo-")) | [.id, .state] | @tsv'
```

Run both for the owner and for every swarm in the owner record's `swarm:<id>` fields
([Checking the owner](#checking-the-owner)).

| Symptom | Cause | Action |
|---|---|---|
| A red run filed nothing, and its job's cause is held by a `claimed` or `pr` task | Expected. The fixer is at work | Let its holder finish it; the next red pass after it is done files again |
| A red run filed nothing, and its job's cause is held by an `open` or `blocked` task | No green dev gate run has been handled since the task was filed or left `claimed` or `pr` | Expected. Work the task, or wait for a green run, which releases the hold |
| A red run filed nothing, and the record holds nothing for its job | The run was already handled (`seen` at or above its id), or a newer gate run whose commit contains this one already passed its failed checks | Read `seen` in the owner record and the tick journal line for the run |
| A red run filed nothing for up to three passes, and the tick journal says reading dev gate runs failed | The log of a failed unit job cannot be read | Expected. The third unreadable pass files the job by name |
| A held entry belongs to a `blocked` task after a green run | The task was `claimed` or in `pr` when that green run read the ledger, and was blocked later | The next green dev gate run releases it |

#### Delivery evidence

Delivered in [pull request 4964](https://github.com/the-cloud-clockwork/agentihooks/pull/4964), with
[issue 4963](https://github.com/the-cloud-clockwork/agentihooks/issues/4963) as the spec. Its tests cover a fixer the
ledger keeps `blocked` through a green run, which no longer holds its cause, both alone and after a handover from the
watched swarm to its Doctor, and a `claimed` or `pr` fixer, which keeps holding its job. Red: Tests run
[39338933506](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39338933506) on the tests only commit
failed both `unit-selected` jobs on `assert [] == ['promo-902-0']`. Green: Tests run
[39339647440](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39339647440) passed on the final head.
The watched swarm's task blocked before the merge kept holding until the first green dev push run after it.

### Runner outage runs

Each failed promotion job retains its own fixer. Infrastructure outages, shared failed tests and missing shard
outputs classify the evidence; they do not merge different jobs into one task or remove their tasks. Several failed
tests in one job belong to that job's single fixer. The same test failing in different jobs leaves each job its own
fixer. A live task holding the same job and normalized cause still suppresses a repeated observation of that job.

This preserves the original one-fixer-per-failed-job promise. The verified later words about fast development
landing and minimum checks do not replace fixer cardinality. Intake still runs in the local tick, using the same
ledger writer. A fixer is no authorization to change runners, capacity, execution locations or CI write locations.

#### How a job is judged lost

The watch reads the failed jobs of the run, leaving out `Gate — Required` unless it is the only failed job. For each
job it builds a cause from the names of its failed steps and its failure annotations, without `Process completed with
exit code 1.` and empty messages.

A unit shard whose `Run tests` step failed and whose log names a failed test is a code red, and no sign below applies to
it. The runner turns every `##[error]` line a test prints into an annotation, so annotations can quote an outage that
never happened. Only a pytest result line that starts with `FAILED` or `ERROR`, after an optional timestamp, worker and
percentage, names a failed test; a test id printed inside another test's name does not.

Any other job failed on infrastructure when any of these holds:

| Sign | Example annotation or step state |
|---|---|
| The cause contains `Failed to resolve action download info` | The runner could not reach the actions download service |
| The cause contains `Failed to download action` or `Failed to download archive` | `Failed to download archive after 3 attempts.` |
| The cause contains `lost communication with the server` | `The self-hosted runner: anton-x lost communication with the server.` |
| The cause contains `The operation was canceled` | A spot drain or node loss stopped the job |
| The cause contains `The requested URL returned error: ` with 408, 502, 503 or 504 | `RPC failed; HTTP 408 curl 22 The requested URL returned error: 408` on checkout |
| The cause contains `this is not a code verdict` | The Sonar or PyPI retry script gave up on a server that did not answer |
| The `Set up job` step failed or timed out | The runner died before any workflow step ran |
| The job has a `Run tests` step that neither passed nor failed, and no step of the job failed | `Run tests` ends `skipped`, `cancelled` or with no conclusion |

A job whose `Run tests` step was skipped because an earlier step such as `Install dependencies` failed is not lost: the
failed step is a real cause and gets its own fixer. A job whose tests passed and that failed on a later check, such as a
coverage floor, carrying no sign above, also gets its own fixer.

The signs are fixed in `scripts.swarm.promotion_watch` (`OUTAGE_SIGNS`, `SETUP_STEP`, `TEST_STEP`). No setting
changes them.

#### What the watch files

- One fixer per failed job whose job and cause are not already held. Failed test names appear in that job's cause;
  parameter identities remain distinct when the cause is normalized.
- One promotion alert for the run when new fixers are filed. Its diagnostic summary groups infrastructure jobs
  and missing output consumers under the outage, and shared failed tests under their test identity.
- One inbox item for the master naming the new tasks.

The diagnostic summary can therefore name fewer causes than there are tasks. It is not a task count. An
infrastructure-only run files job fixers as well as raising the alert. Repeated held jobs remain quiet; a different
failed job gets its own fixer even when it shares the same infrastructure incident.

#### Jobs that failed for want of shard output

A consumer of output from a lost unit shard keeps its own task. Its missing input is also recorded as an outage
consequence in the alert. The classifier recognizes the exact unit job name before its matrix, the known consumers
and the signs below. A failed Sonar quality gate remains an independent diagnostic cause even when coverage is
missing. A lost split job similarly explains consumers missing its split or collected artifacts without removing
those consumers' fixers.

| Missing shard sign | Printed by | Example failure annotation |
|---|---|---|
| `Missing coverage for shard ` | `.github/coverage/combine.sh`, the coverage merge before `sonar` | `Missing coverage for shard 4` |
| `No shard durations at ` | `tests/shard_check.py` in `shard-check` | `No shard durations at shard-durations/*/durations.json, so those shards cannot be graded.` |
| `collected tests did not run in exactly one of ` | `tests/shard_check.py` in `shard-check` | `<n> collected tests did not run in exactly one of <shards> shards.` |
| `head shard coverage missing: ` | `tests/coverage_ratchet.py` in `coverage-ratchet` | `The coverage ratchet cannot grade: head shard coverage missing: <path>` |
| `No lost line is proven beside the red shards ` | `tests/coverage_ratchet.py` in `coverage-ratchet` | `No lost line is proven beside the red shards 4 and <n> lines are not judged.` |
| `baseline shard coverage missing: ` | `tests/coverage_baseline.py` in `coverage-baseline` | `Cannot record the coverage baseline: baseline shard coverage missing: <path>` |
| `No flake reports under ` | `tests/flake_budget.py` in `flake-budget` | `No flake reports under <folder>` |
| `Require every planned shard to pass` | the failed step name in `shard-check`, its last step, after `scripts.ci_gate_shards` found a unit shard that did not succeed and the job ran its own checks | `A planned unit shard did not pass; the step Wait for every planned shard names it.` |
| `Wait for every planned shard` | the same in a run from before the closing step existed, where `scripts.ci_gate_shards` stops on a unit shard that did not succeed | the step fails with `Process completed with exit code 1.` |
| `kept no samples from durations-` | `tests/refresh_durations.py` in `refresh-durations` | `refresh durations: ...; run 900 kept no samples from durations-3.11-2, durations-3.11-6` |

The consumer names and signs are fixed in `scripts.swarm.promotion_watch` (`SHARD_JOB`, `SHARD_CONSUMERS`,
`MISSING_SHARD_SIGNS`, `REFRESH_JOB`, `LOST_SAMPLES_SIGN`). No setting changes them. A consumer error that changes its
wording stops folding until the sign in the watch changes with it.

#### Independent consumer failures beside a lost shard

Each pair of a lost unit job and a failed consumer has two job owners unless an existing task already holds one of
the causes. Missing input and independent quality, split or budget failures differ in their diagnostic evidence,
not in their right to a fixer. A missing shard sign printed by a real regression cannot hide its job owner.

#### Later outages and the green run

Infrastructure job fixers hold their normalized causes in the same promotion jobs record as other job fixers.
A later run with the same held job and cause files nothing new. A new job or cause files its own fixer and replaces
the alert. Green promotion cleanup and regression pin requirements remain as described in
[Held causes and the green run](#held-causes-and-the-green-run).

#### Checking a run

Read the failed jobs and their step states, then each failed job's annotations:

```bash
gh api 'repos/{owner}/{repo}/actions/runs/<run id>/jobs?per_page=100' --paginate \
  --jq '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out") | [.name, .check_run_url] | @tsv'
gh api '<check run url>/annotations' --jq '.[] | select(.annotation_level == "failure") | .message'
```

Compare each job with its fixer description or an existing task holding that job's cause. The aggregate
`Gate — Required` is omitted when another job failed, and beside-release mutation jobs retain their existing
exclusion. Classification is not a reason to omit an otherwise eligible job. The existing per-job, repeated-cause,
linked-owner, partial-write, failed-test and infrastructure regressions protect this boundary.

Earlier outage suppression and per-test task splitting are historical implementations, not replacement authority
for the original count. The diagnostic classifiers remain useful; task creation now keeps job identity through them.

### Checking the owner

Find the identity of a checkout and read its record. Like the code, the commands fall back to the resolved path when
the checkout is not a git repository or `git` is missing:

```bash
REPO=~/dev/tcc-ecosystem/agentihooks
COMMON=$(git -C "$REPO" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || echo "$REPO")
COMMON=$(realpath "$COMMON")
ID=$(printf %s "$COMMON" | sha256sum | cut -d' ' -f1)
P=${AGENTIHOOKS_SWARM_KEY_PREFIX:-agentihooks}
agentihooks swarm-key "$P:swarm:promotion-owner:$ID"
agentihooks swarm-key "$P:swarm:promotion-owner:$ID:lock" --life   # nothing is kept when no pass holds the lock
```

| Field | Meaning |
|---|---|
| `owner` | The swarm that files and closes promotion fixer tasks for the repository |
| `previous` | The owner before the last election; empty after the first one |
| `swarm:<id>` | One field per swarm that has ever owned intake; former owners' ledgers are read for held causes and closed on green |
| `seen` | The newest dev gate run any owner has handled |

An owner that is a Doctor while its watched swarm also runs took intake while the watched swarm was not running, and
keeps it until it leaves the running state. Its ledger holds the repository's promotion fixer tasks meanwhile.

Read the causes a swarm holds, keyed by task id, and the newest run it handled:

```bash
agentihooks swarm-key "$P:swarm:<id>:promotion:jobs"
agentihooks swarm-key "$P:swarm:<id>:promotion:seen"
```

To count fixer records for one run across linked ledgers, list the promotion tasks in each one:

```bash
RUN=<run id>
for slug in rig-grade-swarm rig-grade-swarm-doctor; do
  agentihooks ledger --slug "$slug" show | jq -r --arg run "promo-$RUN-" \
    '.tasks[] | select(.id | startswith($run)) | [.id, .state, .title] | @tsv'
done
```

A failed check of one run appears in one ledger only. A task with the same run in a second ledger was filed before
intake ownership, or by a swarm on a different repository identity.

| Symptom | Cause | Action |
|---|---|---|
| A running swarm never files promotion tasks | Another running swarm on the same repository owns intake | Read `owner` in the record. Promotion tasks and alerts for the repository live in that swarm's ledger |
| A Doctor files promotion tasks | Its watched swarm was not running when an owner was last elected, and the Doctor keeps intake while it runs | Expected. The watched swarm takes intake back only after the Doctor stops running |
| A new owner did not refile an open repair | The cause is held by a task that is not done in a former owner's ledger | Expected. Work the task in that ledger; a green run closes it there |
| Two swarms on one repository both file | Their checkouts resolve to different git common directories, for example two separate clones | Compare `git rev-parse --git-common-dir` for both `repo` settings; point both swarms at the same clone or its worktrees |
| No promotion task for a red run | The lock was held, a newer gate run whose commit contains this one already passed the failed checks, its jobs failed only on CI infrastructure, or its causes are held by tasks that are not done | Check the lock `TTL`, the tick journal line for the run, the promotion alert, and `promotion:jobs` for every swarm in the history |
| The same task id appears after a ledger outage | The first write was refused and the pass was retried | Expected: the retry files the task once, and later passes skip the id because the ledger already holds it |

Delivered in [pull request 3937](https://github.com/the-cloud-clockwork/agentihooks/pull/3937), with
[issue 3917](https://github.com/the-cloud-clockwork/agentihooks/issues/3917) as the spec. Its tests run two linked
swarms on the real ledger operation schema and cover one fixer for a watched and Doctor pair, concurrent observers,
independent repositories, worktree aliases, handover after a refused write and on a newer run, and green
reconciliation across owners. A live count of fixer records per failed check, before and after the change over equal
windows, is not recorded yet.

## Red dev workflows outside the promotion gate

Promotion fixer intake files tasks only for the Tests workflow, the promotion gate. Every other workflow that runs on a
`dev` push, such as an image build or a smoke test, can stay red with no task owning it. The Doctor's `dev workflow`
detector covers that gap: it raises one `red dev workflow` finding per workflow whose latest five finished `dev` push
runs all failed.

This detector exists because the Worker hive pod workflow failed 93 of its last 100 `dev` push runs, last green on
17 October 15:29 UTC, and no task owned it until the Doctor master asked the watched swarm's master on 18 October
05:12 UTC.

### What the detector reads

The detector runs with the other detectors on every Doctor detection pass, against the watched swarm's repository.
When that swarm's settings store a GitHub origin, it calls `gh api` with that repository name and needs no checkout
folder, so it also runs in the deployed controller. A swarm with no stored origin needs its checkout: the name comes
from the checkout's `origin` remote. When neither names a GitHub repository, the detector fails and says so; it never
reads through the checkout folder. Each call has a 60 second timeout. A pass makes these reads:

1. The newest 100 completed `dev` push runs of every workflow:
   `repos/{owner}/{repo}/actions/runs?branch=dev&event=push&status=completed&per_page=100`.
2. For each workflow with a red streak only: its newest successful `dev` push run, through
   `actions/workflows/<file>/runs?branch=dev&event=push&status=success&per_page=1`. This read is not limited to the
   100 runs of the first read, so it finds a green run older than that window.
3. For each workflow with a red streak only: the jobs of the newest run in the streak, through
   `actions/runs/<run id>/jobs?per_page=100`.

A pass where no workflow has a red streak makes only the first read.

### When a finding is raised

Runs are grouped by workflow file and ordered newest first by run id. Within each workflow:

| Run conclusion | Effect on the streak |
|---|---|
| `failure`, `timed_out`, `startup_failure` | Counts as a failed run and extends the streak |
| `success` | Ends the streak; runs older than it are not counted |
| Any other, such as `cancelled`, `skipped`, `neutral` or `action_required` | Ignored: it neither ends nor extends the streak |

The streak is the run of failed runs counted from the newest finished run. A workflow whose streak is five or longer
raises one finding. A workflow whose newest finished run passed raises none, however many runs failed before it.
Runs of the promotion gate, the workflow file `test.yml`, are skipped, because promotion fixer intake already owns
them. The file name is matched, not the workflow's display name.

The detector does not check whether a ledger task already owns the workflow. The Doctor judges each finding like any
other: an owned repair gets a verdict instead of a second task.

### The finding

| Field | Value |
|---|---|
| id | `red-dev-workflow/<workflow file>`, for example `red-dev-workflow/hive-worker.yml` |
| summary | `<workflow name> failed its last <n> dev push runs`, using the name of the newest run |
| evidence, first line | `last green <created at> <run url>`, or `no green dev push run found` |
| evidence, second line | `failing jobs in run <run id>: <jobs>`: the newest run's jobs whose conclusion is `failure`, `timed_out` or `startup_failure`, sorted by name, or `none read` when none qualify |
| evidence, remaining lines | The URL of every run in the streak, newest first |
| threshold | `5 consecutive failed dev push runs outside the promotion gate` |
| number | The streak length |

Workflows are reported apart, so two red workflows raise two findings. The streak length is fixed at five; no
setting or environment variable changes it.

### Usage

Measure a finding before and after its fix. Pass the watched swarm's id:

```bash
agentihooks doctor rig-grade-swarm measure red-dev-workflow/hive-worker.yml
```

It prints the finding id and the streak length, for example `red-dev-workflow/hive-worker.yml 7`. After a green
`dev` push run of that workflow it prints 0, provided the Doctor saw the finding earlier. An id the Doctor never saw
is refused with `no finding red-dev-workflow/<file> has been seen`.

Judge it and file a fix task:

```bash
agentihooks doctor rig-grade-swarm verdict red-dev-workflow/hive-worker.yml established \
  --note "Worker hive pod red on dev since 17 October, no task owns it"
agentihooks doctor rig-grade-swarm task red-dev-workflow/hive-worker.yml --fix code
```

Use `false-positive` or `resolved` instead when the workflow already has an owning task, or when a later green run
broke the streak.

The task command derives the pair's ids from the finding. A finding that returns after its earlier pair is done
gets the next free ids, for example `fx-daacd9d6-2-cause`, and the new troubleshoot task names the earlier pair.
While any task of the earlier pair is open the command refuses with `already has tasks ... still open`.

Read the same runs by hand from the watched repository's checkout:

```bash
cd ~/dev/tcc-ecosystem/agentihooks
gh api 'repos/{owner}/{repo}/actions/runs?branch=dev&event=push&status=completed&per_page=100' \
  --jq '.workflow_runs[] | [.id, .path, .conclusion, .created_at] | @tsv' \
  | grep -v '/test.yml' | sort -k2,2 -k1,1nr
gh api 'repos/{owner}/{repo}/actions/workflows/hive-worker.yml/runs?branch=dev&event=push&status=success&per_page=1' \
  --jq '.workflow_runs[] | [.id, .created_at, .html_url] | @tsv'
gh api 'repos/{owner}/{repo}/actions/runs/<run id>/jobs?per_page=100' --jq '.jobs[] | [.name, .conclusion] | @tsv'
```

### Troubleshooting

| Symptom | Cause | Action |
|---|---|---|
| A workflow is red on `dev` and no finding appears | Fewer than five failed runs follow its newest green run, or fewer than five of its runs fall within the newest 100 completed `dev` push runs | Count its runs with the first `gh api` command above. A workflow that runs rarely may have fewer than five runs in that window |
| A red workflow with cancelled runs between failures | Cancelled and skipped runs are ignored | Expected: the failures on either side still form one streak |
| The Tests workflow is red and no finding appears | `test.yml` is the promotion gate and is skipped | Expected: promotion fixer intake files its tasks |
| `failing jobs in run <id>: none read` | No job of the newest run ended `failure`, `timed_out` or `startup_failure`, for example a run that failed before any job started | Open the run URL in the evidence |
| `no green dev push run found` | The workflow has no successful `dev` push run in its whole history on GitHub | Expected for a new workflow that never passed |
| The Doctor tick prints `the dev workflow detector failed: CalledProcessError: ...` | A `gh api` call failed or timed out | Check `gh auth status` on the machine that runs the Doctor. The other detectors of the pass still report |
| The Doctor tick prints `the dev workflow detector failed: ValueError: ... names no GitHub repository` | Neither the swarm's stored origin nor its checkout's `origin` remote is a GitHub address | Give the checkout an `origin` remote with a plain `github.com` address |

Delivered in [pull request 4679](https://github.com/the-cloud-clockwork/agentihooks/pull/4679), with
[issue 4678](https://github.com/the-cloud-clockwork/agentihooks/issues/4678) as the spec. Its tests cover five
consecutive failures raising one finding, a longer streak with no green run, no finding when the newest run passed,
with four failures or with only four runs, the promotion gate skipped, cancelled and skipped runs ignored, and
workflows judged apart.

## Plan tracing for promotion fixer tasks

Promotion failures create fixer tasks whose identifiers include the Actions run
number, for example `promo-38842603017-0`. Plan tracing accepts any task
identifier registered in the swarm ledger, matched as a whole token, in the
follow-up text it generates. Free text run numbers are still refused.

### Trace the fix plan

Work as the agent claiming the promotion fixer task. Write `plan.md` in the task
work folder supplied at launch, with one piece per line:

```text
- Repair coverage accounting | scripts/ci_coverage.py | Restore the promotion coverage check
- Add a coverage regression case | tests/test_ci_coverage.py | Prove the reported failure stays fixed
- Add an unrelated feature | scripts/unrelated.py | Extend another service
```

Use the actual areas needed by the fix. Then run:

```bash
agentihooks swarm example-swarm trace-plan
```

The command resolves the agent and claimed task from the session. Before any
classifier call it checks each piece's follow-up text,
`Cut from the plan: <what>`, against the ledger's plain words
rules. Its report names the verdict, kept pieces and cut pieces. If the
classifier cuts the unrelated piece and the plan passes, the filed follow-up
reads:

```text
Cut from the plan: Add an unrelated feature
```

Classifier scope and size judgments still apply; accepting the identifier does
not make every plan pass. The command reference above also describes
authorization handling and the separate build and intent gates.

### Configure enforcement

The operator or master selects the gate mode, as described in the
`<gate>-gate` row of the command reference:

```bash
agentihooks swarm example-swarm set trace-plan-gate=deny
agentihooks swarm example-swarm set "trace-plan-gate=log only"
```

The mode governs what follows a failed verdict. `deny` logs each failed plan as
a denial, and a second failed plan with different content sets the task to
blocked, comments the reasons on it and retires the agent. `log only` logs each
failed plan as a would-be denial. `skip` writes no failure row and never blocks
the task, though a refused follow-up still stops the trace; the classifier still runs, the verdict
is still saved, and unchecked verdicts and filed cuts are still logged.

### Plain words limits and refusals

The exception covers a token that exactly equals a task identifier registered
in the swarm ledger. It exempts that token from the commit hash and run or job
identifier checks; other prose rules still apply.

With `promo-38842603017-0` registered and no other promotion task:

| Text | Plain words result |
|---|---|
| `Cut from the plan of task promo-38842603017-0: Add an unrelated feature` | Accepted by the identifier checks. |
| `Run 38842603017 failed` | Refused: a free text run number. |
| `promo-38842603017-1` | Refused: the token is not a registered task identifier. |
| `promo-38842603017-0 Run 38842603017 failed` | Refused: the separate run number remains in the prose. |

A piece whose follow-up would be refused stops the trace in every gate mode,
with `plan line <n>: the ledger would refuse its follow up` and the named
violation. No passing verdict exists for the current `plan.md`; the build gate
parses it again, reports the same refusal and refuses the task's edits under `build-gate=deny` and logs them under `log only` until
the piece is rewritten and a trace passes.
Rewrite the piece's description in plain words; a registered
identifier does not authorize bare run numbers elsewhere in a plan piece or
comment. Put run evidence in the task proof and link the Actions run when
referencing it in ledger prose. If only the generated task token is refused,
confirm the claimed task appears in the swarm ledger under that exact
identifier. Retrying unchanged text does not resolve a validation refusal.

### Plan refusals in the gate log

Every plan `trace-plan` refuses before tracing writes one `trace-plan` row to
the swarm gate log, `~/.agentihooks/swarm/<swarm>/gates/log.jsonl`, before the
command prints the refusal. These refusals are:

| Refusal | Reason text |
|---|---|
| No `plan.md` in the task work folder | `write the plan first: <work folder>/plan.md, one piece per line: - what \| area, area \| why` |
| A line starting `- ` that is not three non empty fields | `plan line <n> is not a piece; write one piece per line: - what \| area, area \| why` |
| A piece whose follow-up the ledger would refuse | `plan line <n>: the ledger would refuse its follow up, write what in plain words: <violations>` |
| No piece lines | `the plan holds no pieces; write one piece per line: - what \| area, area \| why` |
| More than 100 pieces | `the plan holds <count> pieces, at most 100` |

The row carries the refusal text as `reason`, with the agent, the task and the
time; `tool` is empty. Its `kind` follows `trace-plan-gate`, the same as a
failed verdict:

| Mode | Row kind |
|---|---|
| `deny` | `deny` |
| `log only` | `observe` |
| `skip` | no row |

A refusal stops the trace in every mode: no classifier call, no saved verdict,
no failed plan counted toward the block and no filed follow-up. The previous
`plan-verdict.json` stays as it was. Each run on a refused plan writes another
row, so an agent retrying unchanged text shows up as repeated rows. A plan that
parses writes the same rows as before: a `deny` or `observe` row for a failed
verdict, `fail-open` for an unchecked one, `count` for each filed cut, and none
for a rerun on an unchanged plan with unchanged authorizations.

A plan whose second line reads `- Rerun 38842603017 after the fix | scripts/ci_coverage.py | Confirm the fix`
writes this row under `deny`:

```json
{"at": 1792652269698, "gate": "trace-plan", "kind": "deny", "agent": "engineer@d44a5a-0566", "task": "promo-38842603017-0", "tool": "", "reason": "plan line 2: the ledger would refuse its follow up, write what in plain words: run or job id '38842603017'"}
```

List the refusals of one swarm:

```bash
jq -c 'select(.gate == "trace-plan" and (.kind == "deny" or .kind == "observe"))
  | {at, agent, task, reason}' ~/.agentihooks/swarm/example-swarm/gates/log.jsonl
```

`agentihooks doctor <swarm> rates` counts these rows under `gate trace-plan`
with the failed verdicts, in the same `deny` or `observe` column. Given a
Doctor swarm, it reads the gate log of the swarm that Doctor watches. To compare
before and after a fix, pass the fix time and a window:

```bash
agentihooks doctor example-swarm rates --at 2026-10-17T19:40:58Z --hours 24 --json
```

Refusals raised before the trace reads the plan write no row: the session is
not a swarm worker or is the master, or the ledger or swarm config read failed.
Rows begin with [pull request 4173](https://github.com/the-cloud-clockwork/agentihooks/pull/4173);
plan refusals before its merge survive only in agent comments.

| Symptom | Cause and action |
|---|---|
| `trace-plan` printed a refusal and the gate log has no row | The mode is `skip`, or the refusal came before the plan was read. Check `gate_modes` in `swarm status --json`. |
| Many identical refusal rows for one task | The agent reran `trace-plan` without changing `plan.md`. Rewrite the line the reason names. |
| A refused plan never blocked the task | Refusals are not failed plans. Only a traced plan with a failed verdict counts toward the block. |

## Local host room

On a local host (`AGENTIHOOKS_DEPLOYMENT` unset or `local`) the tick reads
`/proc` before each spawn pass and computes how many more agents fit. The room
is the smaller of a load limit and a memory limit. It gates every spawn in
manual and auto scaling; `swarm status` and `swarm autoscale` print it as
`host room N: <reason>`.

### Load limit

The one minute load is divided by the CPU count:

| Load per CPU | Room |
|---|---|
| Above `load-high` (default 1.5) | 0, reason `... is above the high watermark 1.50, no room`. |
| From `load-low` (default 1.0) up to `load-high` | The previous room holds, unless the memory limit is lower; then the memory limit applies. |
| Below `load-low` | The smaller of the memory limit and a load projection: the load per live agent, Claude and Codex, sets how many more agents bring the load to `load-high`. |

### Memory limit

The memory limit reads `MemAvailable`, `SwapTotal` and `SwapFree` from
`/proc/meminfo`:

- **Swap counts against available memory.** Swap in use (`SwapTotal - SwapFree`)
  is subtracted from available memory before the division.
- **Full swap is no room.** When swap in use is above `swap-full-share` of total
  (default 0.9) and available memory is below `swap-floor` (default 4096 MB), the
  memory limit is zero.
- **Stale swap is ignored.** When swap in use is above the share but available
  memory is at or above `swap-floor`, the pages sitting in swap are not being
  used; the limit divides available memory alone and the reason says the swap
  reads stale.
- **The per agent figure is measured.** The divisor is the larger of the mean
  resident memory of the live Claude agent process trees (each session process
  plus every descendant, `VmRSS` summed) and the configured `memory-per-agent`
  (default 700 MB). With no tree readable, the configured figure applies. Only
  Claude session trees are measured; Codex agents count in the load projection
  only. Processes outside a session tree, such as the Serena backends that run
  under the router, are not counted, so the configured figure stays the floor.

Room is `(available - counted swap) // per agent figure`, floored at zero, where counted swap is swap in use, or zero when the swap reads stale.

### Reading the host room line

Each memory reason names swap in use against swap total and the per agent
figure it used. With 9000 MB available, 1000 of 4096 MB swap in use and 18
Claude trees averaging 820 MB:

```text
host room 9: one minute load 0.80 per CPU is below the low watermark; 9000 MB available memory less 1000 of 4096 MB swap in use fits 9 at 820 MB each, the larger of 820 MB measured over 18 Claude agent trees and the configured 700 MB
```

A full machine, 3997 of 4096 MB swap in use with 2794 MB available:

```text
host room 0: one minute load 0.80 per CPU is below the low watermark; swap 3997 of 4096 MB in use is above the 90% share and 2794 MB available memory is below the 4096 MB floor, no memory room
```

Swap above the share on a machine with free memory, no trees measured:

```text
host room 12: one minute load 0.80 per CPU is below the low watermark; swap 4000 of 4096 MB in use is above the 90% share but 9000 MB available memory is at or above the 4096 MB floor, so the swap reads stale; 9000 MB available memory fits 12 at 700 MB each, the configured figure
```

`host room None: host unknown: the process files cannot be read, so spawns pass`
means `/proc` was unreadable; spawns pass and the last known room is kept.

### Configure the host budget

All five values are per swarm and take effect on the next tick:

```bash
agentihooks swarm example-swarm set load-high=1.5 load-low=1.0
agentihooks swarm example-swarm set memory-per-agent=900
agentihooks swarm example-swarm set swap-full-share=0.8 swap-floor=6144
agentihooks swarm example-swarm status --json   # config shows load_high, load_low, memory_per_agent_mb, swap_full_share, swap_floor_mb
```

| Setting | Default | Accepted values |
|---|---|---|
| `load-high` | 1.5 | Load per CPU, at least `load-low` and at most 10. |
| `load-low` | 1.0 | Load per CPU, above 0. |
| `memory-per-agent` | 700 | Whole MB above 0; the floor under the measured figure. |
| `swap-full-share` | 0.9 | Share of swap total in use, above 0 and at most 1. |
| `swap-floor` | 4096 | Whole MB above 0; available memory under it makes full swap count. |

Raise `memory-per-agent` when agents carry heavy helpers outside their own
process tree. Lower `swap-floor` only on a host with little memory, where a
4096 MB floor would hold every spawn once swap fills.

### Host samples

Each metrics collector pass writes one `host_samples` row to the swarm metrics
outbox (`~/.agentihooks/swarm/metrics-outbox.sqlite`, relayed to the ClickHouse
`swarm` database): `available_mb`, `load_per_cpu`, `live_agents`,
`swap_used_mb`, `swap_total_mb`, `agent_mb` (the measured mean, 0 when no tree
was read), the held spawn count and its reason. Each row covers the span to the
next row, up to twenty minutes; sum those spans for minutes with swap above
ninety percent while room was above zero. The `reason` column and the tick's
`holding spawns: host memory room N` line name the hold.

`room`, `room_known` and `room_reason` carry the room and reason of the status
line `host room N: reason`, as the tick last granted it; an unknown room is
`room` -1 with `room_known` 0. A deployed controller (`AGENTIHOOKS_DEPLOYMENT`
other than `local`) never samples its own node: memory, load, swap, `agent_mb`
and `live_agents` read 0 there, as they do when a local node cannot be read.
Leave out rows with `available_mb` 0 when you chart a machine and read `room`
instead.

The tick row is written every pass. The ledger and swarm collectors, host
samples included, run at most once per `AGENTIHOOKS_METRICS_EVERY_MINUTES`
(default 10) per swarm, and a held sample counts for up to twenty minutes or
until the next sample.

The same pass samples the live agent registry into `agent_samples`: one row per
`lane`, `harness` and `account` with the count in `live`, or one row with empty
names and `live` 0 when no agent is registered. Count live agents from the rows
of the newest `ts_ms`, not from `agent_events`: an agent that left the registry
without a retire event stays open there.

The same pass writes the ledger probe's latest pass to `ledger_probes` and one
`hive_samples` row per registered hive. See
[Ledger response time and hive recovery](#ledger-response-time-and-hive-recovery).

Agent, ledger and hive collection continues when the health findings step stored
no result or the pull request view is unavailable. It stays ordered after health
work, including a failure or a dropped step, and keeps its own budget within the
pass deadline. The metrics step names each unavailable input in its output. Missing pull data produces no merge, queue or
claim-to-merge duration sample. A gap in tick coverage remains missing even if
a later pass recovers individual historical events; never fill its hours with
zero.

### Ledger response time and hive recovery

Each metrics collector pass writes two tables to the outbox, both with the
common outbox columns (`event_id`, `ledger`, `ts_ms`, and empty `plan`,
`phase`, `slice` and `task`).

**`ledger_probes`** holds the ledger probe's latest pass, one row per probe
pass. The tick's ledger probe step times one ledger read and one ledger
write; the row keeps the probe's own time in `ts_ms`, so a pass already
exported is written again under the same `event_id` and collapses in a `FINAL`
read.

| Column | Meaning |
|---|---|
| `read_s` | Seconds the ledger read took, failed or not. |
| `write_s` | Seconds the ledger write took, failed or not. |
| `read_failure` | Empty when the read answered or the ledger refused it; otherwise `timed out`, `gave no answer` or `answered with a server error`. |
| `write_failure` | The same for the write. |
| `wall_s` | Seconds the whole probe pass took. |

A refused request, such as a 4xx answer, is not a failure: the server
answered, so its failure column stays empty.

**`hive_samples`** holds one row per registered hive at each pass, from the hive's own record. A
[masters member](hives.md#the-masters-member-of-a-hive) has no row; a health finding names it when it is down:

| Column | Meaning |
|---|---|
| `hive` | The hive id. |
| `name` | The hive name, for example `anton-1`. |
| `live` | 1 when the hive's last heartbeat is within 90 seconds and its last finished beat within 5 minutes of the pass, else 0. |
| `heartbeat_age_s` | Seconds from the hive's last heartbeat to the pass time. 0 when the beat landed after the pass took its time, -1 when the hive never beat. |

Hives beat on their own clock, so a beat often lands between the moment the
pass reads its time and the moment it reads the hive registry. That beat is
newer than the sample and reads age 0, never a negative age. A hive recovery
is a `hive_samples` row with `live` 1 after one with `live` 0 for the same
hive.

Check the latest rows for one swarm:

```sql
SELECT ts_ms, read_s, write_s, read_failure, write_failure, wall_s
FROM swarm.ledger_probes FINAL
WHERE ledger = 'example-swarm'
ORDER BY ts_ms DESC LIMIT 10;

SELECT ts_ms, name, live, heartbeat_age_s
FROM swarm.hive_samples FINAL
WHERE ledger = 'example-swarm'
ORDER BY ts_ms DESC, name LIMIT 20;
```

#### Ledger and hives panels

The Swarm Ledger Grafana dashboard, defined in the antoncore observability
stack, groups eight panels under the **Ledger and hives** row. Each is filtered
by the dashboard's `ledger` variable and the time range.

| Panel | Source | Shows |
|---|---|---|
| Ledger read, p95 | `swarm.ledger_probes` | 95th percentile of `read_s` over passes whose read did not fail. |
| Ledger write, p95 | `swarm.ledger_probes` | 95th percentile of `write_s` over passes whose write did not fail. |
| Ledger timeouts | `swarm.ledger_probes` | Reads plus writes whose failure is `timed out`. |
| Hive recoveries | `swarm.hive_samples` | Rows with `live` 1 whose previous row for the same hive had `live` 0. |
| Ledger response time | `swarm.ledger_probes` | `read_s` and `write_s` per pass, failed passes included. |
| Ledger read and write timeouts per hour | `swarm.ledger_probes` | Read timeouts, write timeouts and passes with any failure, per hour. |
| Hive heartbeat age | `swarm.hive_samples` | `heartbeat_age_s` per hive name; hives that never beat (-1) are left out. |
| Hive recovery per hive | `swarm.hive_samples` | Per hive: recoveries, samples with `live` 0, `live` at the latest sample and the last sample time. |

The panels draw a point only per metrics pass, so they update at most once per
`AGENTIHOOKS_METRICS_EVERY_MINUTES` (default 10). A recovery counts only when
both the down and the up sample fall inside the time range; a hive that went
down and came back between two passes shows no recovery.

#### Task counts on the dashboard and in status

`agentihooks swarm <slug> status` and the dashboard count the same task set.
The `tasks` line of status, and the `tasks` object of `status --json`, count
only in scope tasks by state: `open`, `claimed`, `blocked`, `pr` and `done`.
The `ledger_snapshots` rows the dashboard reads (measure `tasks`) count an out
of scope task under the state `out_of_scope` and never under its own state.
The two therefore agree on each state at the same minute, apart from tasks
that moved between the snapshot and the status read. A snapshot is written at
most once every five minutes, on a metrics pass.

Compare them side by side. Read the latest snapshot:

```sql
SELECT max(ts) AS at,
       argMaxIf(value, ts_ms, state = 'open') AS open,
       argMaxIf(value, ts_ms, state = 'claimed') AS claimed,
       argMaxIf(value, ts_ms, state = 'blocked') AS blocked
FROM swarm.ledger_snapshots FINAL
WHERE ledger = 'example-swarm' AND measure = 'tasks' AND item = '' AND lane = '';
```

Then read status within the same minute:

```bash
agentihooks swarm example-swarm status | grep '^tasks'
```

```text
tasks  open 617  claimed 3  blocked 14  pr 2  done 1480
```

Matching `open`, `claimed` and `blocked` figures confirm the counts agree; a
difference of a task or two means a task changed state between the two reads.

#### Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Hive heartbeat age is empty while hives are live. | The metrics collectors are on a release older than the zero clamp, which wrote a negative age for every beat newer than the sample. Update agentihooks on the host that runs the tick. |
| Hive heartbeat age is empty for one hive. | The hive never beat, so its age is -1. Check the hive's registration and its heartbeat with `SELECT name, live, heartbeat_age_s FROM swarm.hive_samples FINAL WHERE ledger = 'example-swarm' ORDER BY ts_ms DESC LIMIT 20`. |
| Ledger read or write p95 is empty. | Every pass in range failed, or the probe never ran. Read `ledger_probes` for the failure columns. |
| Ledger timeouts stays above zero. | The ledger server is slow or down; the probe also raises a slow ledger notice to the master after two slow passes. Check the server's process and its database. |
| Status shows more open or blocked tasks than the dashboard. | The status side is on a release that still counted out of scope tasks. Update agentihooks, then compare again. |
| The dashboard shows no snapshot for the last minutes. | Snapshots are written at most every five minutes, and only when the metrics outbox has a ClickHouse sink. Compare the snapshot `at` time with the status time. |

### Admission and hive headroom samples

The same metrics collector pass writes two more tables to the outbox. Both
carry the common outbox columns (`event_id`, `ledger`, `ts_ms`, and empty
`plan`, `phase`, `slice` and `task`).

**`admission_samples`** copies the swarm's running pending admission totals,
one row per outcome that has ever counted, with the columns `outcome` and
`total`. Pending admission increments a counter per outcome as it decides and
ends reservations:

| Outcome | Counted when |
|---|---|
| `admitted` | A task got a pending reservation. |
| `deferred` | A pending cap or the free provider sessions held the task. |
| `impossible` | The task's resources exceed every approved template, or are unreadable. |
| `expired` | A reservation passed its deadline before it was activated or released. Counted when the next admission decision for the swarm prunes it, which may be after the deadline. |
| `activated` | The launch took up its reservation. |
| `released` | The reservation was given back without a launch. |

A task that already holds a live reservation is replayed and not counted.
`total` is a running total, so a rate is the difference between two
consecutive rows for the same outcome; a smaller total than the previous row
means the counter was reset and starts a new count. A swarm whose admission
never ran writes no rows.

**`hive_headroom`** writes up to four rows per registered hive from the
headroom the hive publishes every heartbeat. The `pod` rows add the limits of the hive's
[masters member](hives.md#the-masters-member-of-a-hive), the `host` rows count the server once:

| `scope` | `resource` | `total` | `available` |
|---|---|---|---|
| `host` | `cpu` | CPUs on the node | CPUs minus the five minute load average |
| `host` | `memory` | Node memory in MB | Available memory in MB |
| `pod` | `cpu` | The pod's CPU limit | The limit minus the average CPUs the pod used over the interval since its previous reading |
| `pod` | `memory` | The pod's memory limit in MB | The limit minus the pod's used memory, in MB |

Each row also carries `hive`, `name` and `measured_at_ms`, the time the hive
measured the reading. CPU headroom is not clamped: a host whose load average
exceeds its CPU count writes a negative `available`, which shows the overload.
A reading older than 30 seconds, two hive heartbeats, writes no rows for that
hive. A pod resource the hive could not measure, for example a hive on a bare
host with no cgroup limit or a first reading with no earlier CPU sample, writes
no row; the hive's other rows and every later hive are still written.

Check the latest rows for one swarm:

```sql
SELECT ts_ms, outcome, total
FROM swarm.admission_samples FINAL
WHERE ledger = 'example-swarm'
ORDER BY ts_ms DESC, outcome LIMIT 12;

SELECT ts_ms, name, scope, resource, available, total, measured_at_ms
FROM swarm.hive_headroom FINAL
WHERE ledger = 'example-swarm'
ORDER BY ts_ms DESC, name, scope, resource LIMIT 16;
```

### Swarm Ledger capacity history panels

The Swarm Ledger Grafana dashboard, defined in the antoncore observability
stack, groups five panels under **Admission and scaling**. Each is filtered by
the dashboard's `ledger` variable and the time range.

| Panel | Source | Shows |
|---|---|---|
| Admission outcomes per tick | `swarm.admission_samples` | Each outcome's increase between consecutive metrics passes. The first sample is the baseline; a reset starts a new count. |
| Master scale decisions | `swarm.master_scaling`, metric `master_seat_count` | One row per change to the master seat count, written when the tick recounts the seats. Written only when the swarm has a master-per rule or a masters step and is not stopping or stopped. See [Several master seats](#several-master-seats). |
| Hive CPU headroom | `swarm.hive_headroom`, resource `cpu` | `available` as a percentage of `total`, one series per hive name and scope. Negative values show overload. |
| Hive memory headroom | `swarm.hive_headroom`, resource `memory` | `available` as a percentage of `total`, one series per hive name and scope. |
| Freeze changes over time | `swarm.ledger_events`, kinds `frozen` and `unfrozen` | Each focus that ended, as an `unfrozen` event with its target, actor and reason. `frozen` events stopped with the freeze command on 24 December; the ones before it stay in the history. |

The admission and headroom panels draw a point only per metrics pass, so they
update at most once per `AGENTIHOOKS_METRICS_EVERY_MINUTES`. The master scale
panel draws a point each time the master seat count changes, and the freeze
panel gets one row per focus that ends, delivered at the next metrics pass. A gap in a headroom series means the hive
sent no fresh reading at that pass, or the pod resource was not measured.

| Symptom | Cause and fix |
|---|---|
| Admission outcomes per tick is empty. | The swarm never ran pending admission, so it has no totals to copy. Check `admission_samples` with the query above. |
| A hive is missing from a headroom panel. | Its latest headroom reading was older than 30 seconds at every pass in range. Check the hive's heartbeat in `hive_samples`. |
| Only the `host` series shows for a hive. | The hive runs without cgroup limits, so it reports no pod scope. |

### Spawn holds in the stage report

A host sample with held spawns records who holds them. The stage report and
the bottleneck remedy read that record.

**Who holds the spawns.** Each collector pass picks the first match:

| Condition | `held_by` | `held_harness` | `reason` |
|---|---|---|---|
| The tick holds spawns for host room | `host` | empty | The tick's hold, for example `host memory room 0` |
| A lane with held spawns has an open hive placement wait | `host` | empty | `hive placement: <wait reason>`, for example `hive placement: no hive for eng has room` |
| Neither | `quota` | The harness every held lane is pinned to, else empty | The capacity reason, then one note per held lane pinned to a harness |

A pin note reads `<count> <lane> spawn held on the <lane> lane pinned to <harness>`,
plural `spawns` above one, in lane name order and joined with
`; `. A lane set to `auto` gets no note. Example:

```text
accounts have quota; 2 eng spawns held on the eng lane pinned to codex
```

That reason says accounts have quota and the lane pin holds the spawns. A
`host` reason says host or hive room holds them, so no harness change helps.

**How a hold is charged.** The `top stages` line charges each second of a
hold span to at most as many waiting tasks as the sample held spawns. The
tasks that became ready earliest are charged first. Their other claim wait
seconds, and every second of the remaining waiting tasks, stay claim wait and
are reported as seat wait or queue wait. Two held spawns over one wall hour
therefore read at most 2.0 task hours of `quota hold`, however many tasks
wait. The hold count is one total per sample across lanes, so a hold can be
charged to a waiting task on a lane that held nothing.

**When the remedy moves a pinned lane.** A standing `quota_hold` or
`launch_failure` finding over its threshold runs the bottleneck remedy at
autonomy `delegate` or `full`, once per stage per window:

1. The stuck harness is the one the finding names. A `quota_hold` finding
   that names both harnesses resolves to the one an `eng` or `ci` lane is
   pinned to; with both or neither pinned, the remedy proposes a task with
   `the finding names no single stuck harness`.
2. No `eng` or `ci` lane pinned to that harness: `no lane is pinned to
   <harness>`.
3. For `quota_hold`, accounts of the stuck harness with placeable room keep
   the pin: `<harness> accounts still have room`.
4. Under hive placement, a move to Claude needs a live hive that hosts the
   lane's role and profiles (neither excluded), is not draining and reports room above 0. Without one, or
   for any move to Codex, the workstation must run the hybrid deployment with
   a herdr server, host the lane and fit the lane cap within
   `local-max-agents`. Otherwise the remedy proposes a task with `no eligible
   host places <target> for the <lane> lane`. Free Claude quota seats alone
   never move the lane.
5. The lane moves to the other harness with model `auto`, and the remedy
   records `Moved the <lane> lane from <source> to <target> after <stage> at
   <value> <unit>, over its <threshold> threshold.`

Without hive placement the room check passes. Below autonomy `delegate`, every
step is replaced by a proposal to the master.

**Inspect.** Read the two lines from the status command, and the recorded
holds from the ClickHouse `swarm.host_samples` table:

```bash
agentihooks swarm example-swarm status | grep -E "bottleneck|top stages"
```

```sql
SELECT ts_ms, held_spawns, held_by, held_harness, reason
FROM swarm.host_samples
WHERE ledger = 'example-swarm' AND held_spawns > 0
ORDER BY ts_ms DESC LIMIT 20
```

The bottleneck line reports `host held spawns` and `quota held spawns` as
percent shares. The remedy's last action shows on the status line that starts
`Top bottleneck`.

**Measured effect.** Delivered by pull request
[6030](https://github.com/the-cloud-clockwork/agentihooks/pull/6030) for issue
[6026](https://github.com/the-cloud-clockwork/agentihooks/issues/6026). On the
`rig-grade-swarm` swarm, `quota hold on codex` read 71.2 task hours over four
hours before the fix (21:46 UTC, 22 October 2026) and 114.3 when the fix
landed with quota held spawns at 26 percent. At 04:50 UTC on 23 October, with
the whole window after the fix, it was below the third top stage at 13.5 task
hours and quota held spawns read 0 percent.

| Symptom | Cause and action |
|---|---|
| `quota hold on codex` leads while Claude accounts have quota | Read `reason` on the held samples. A pin note means the lane pin holds the spawns; the remedy moves the lane once a hive or the workstation has room for Claude. |
| Remedy proposes `no eligible host places claude for the eng lane` | No live hive hosting the lane has room and the workstation cannot take the lane. Free hive room or end idle agents; the remedy retries in the next window. |
| A hold reads `hive placement: …` | Hive room, not account quota, holds the spawns. Read the hive placement waits and the hive room before changing lane pins. |

### Troubleshooting

| Symptom | Cause and action |
|---|---|
| Room 0 with `no memory room` while agents look idle | Swap is above the share and available memory is under `swap-floor`. Free memory or end idle agents; raise the floor only if the host never reaches it. |
| Room fell after more agents started | The measured per agent figure rose above `memory-per-agent`; the line names the measured mean and tree count. |
| Room reads high on a loaded machine | Codex agents and helpers outside session trees are not measured. Raise `memory-per-agent`. |
| `swap reads stale` | Swap filled earlier and memory is free now; the swap is not subtracted. Expected. |

## Quota paced scaling

`scaling=auto` counts every open subscription account as free room until its week is nearly spent, so a swarm can use
a week of quota in a few days. `scaling=quota` spreads what is left of the week over the hours to the weekly reset:

```bash
agentihooks swarm <id> set scaling=quota
agentihooks swarm <id> set max-agents=30
agentihooks swarm <id> status
```

The quota button of the scaling control on the ledger page sets the same mode.

### How the paced budget is computed

The tick stores one sample per Claude and Codex subscription account whenever its quota has a newer reading: the week
left, the weekly reset and the live sessions. An account keeps its last 288 samples, and a passed weekly reset clears
them. From the samples of the current week the tick computes two figures per account:

| Figure | How |
|---|---|
| Burn | Percent of the week spent between the first and last sample, divided by the session hours between them: each hour counts once for every session live on the account, so ten sessions over two hours are twenty session hours. |
| Paced budget | (week left - 5) / (hours to the weekly reset x burn), rounded down, never above the account's normal session cap. The 5 is the week floor, in percent, under which an account takes no new session. |

For example, an account with 65 percent of its week left, 60 hours to its reset and a burn of 0.1 percent per session
hour has a paced budget of (65 - 5) / (60 x 0.1) = 10 sessions. The sessions already live on the account, from any
swarm, count against that budget, and what remains is its free seats.

An account keeps its normal session cap, with no pacing, while it has no burn figure: its samples span less than two
hours, no quota was spent or no session was live between them, a later sample shows more week left than an earlier one,
or the week left or its reset is unknown.

### What pacing changes and what it never touches

Autoscale reads the paced free seats in place of the normal ones; everything after that is as under `auto`. Host room,
ready work, the lane caps you set and `max-agents` still apply on top. A higher target waits two passes and then rises
by at most two seats a pass, but the total always covers the running agents plus one seat for each lane with ready
work its own cap leaves room for, up to the target, with no wait. A lower one applies at once. Pacing alone never
takes the ceilings below the agents already running: they finish, and no new one takes their place until the budget
has room.

Pacing never touches:

- **The master login reservation.** The [reserved headroom](load-balancing.md#master-accounts-and-reserved-headroom)
  is applied before pacing. An account it closes to workers stays closed, because pacing only ever lowers a session
  cap, and master seats are placed from the readings without the reservation or the pacing.
- **Which account an agent gets.** Pacing sets how many agents the lanes may hold. Placement still picks an account by
  its normal session cap.
- **API key accounts.** They have no week to pace and never count as free quota seats.

### Reading it in status

Under `quota` the scaling line of `agentihooks swarm <id> status` adds the pacing of each harness:

```text
paced budget claude 14 and codex 6, burn per session hour claude 0.1 and codex 0.25 percent of the week, hours to reset claude 60.0 and codex 101.5
```

| Part | Meaning |
|---|---|
| `paced budget` | The sessions the harness's open accounts may hold together. An account with no burn figure adds its normal session cap. For an open Codex account that is one million, so a very large number means pacing has no estimate yet. For an open Claude account it is `AGENTIHOOKS_HIVE_SESSION_CEILING`, 12 by default, where `AGENTIHOOKS_RUNTIME_BACKEND` names a backend other than `local`, and one million otherwise. |
| `burn per session hour` | The mean over the accounts that have a figure, `unknown` when none has. |
| `hours to reset` | The hours to the nearest weekly reset among the harness's accounts, `unknown` with no reset ahead. |

`agentihooks swarm <id> autoscale --json` carries the same figures under `pace`. It previews `quota` only while the
swarm runs it; under manual scaling it previews `auto`.

## Deployed host capacity

When `AGENTIHOOKS_DEPLOYMENT` is unset or `local`, host room and the host pressure
alert use the local host. Any other value, including `compose` and `distributed`,
selects deployed behavior: neither check nor the live `autoscale` command reads
the controller's own node for worker capacity.

The Kubernetes runtime supplies host room from the worker namespace's
ResourceQuota and the Pod policy's optional `worker_pool` budget. It uses the
smallest known room from those sources. The pool reading lists every Pod in the
policy namespace without a swarm label selector, counts unfinished Pods and
their CPU and memory requests, and subtracts those requests from the declared
budget. The next worker's selected profile supplies its CPU request (or CPU
limit when no request is set) and memory limit. The smallest remaining Pod,
CPU or memory allowance determines how many more workers fit, with a floor of
zero. This measures declared capacity and requests, not node load or live CPU
and memory utilization; it does not add Kubernetes nodes.

### Configure the worker reading

Use the deployed controller's existing Kubernetes runtime configuration. These
Helm values map to the runtime environment:

| Helm value | Environment variable | Purpose |
|---|---|---|
| `deployment` | `AGENTIHOOKS_DEPLOYMENT` | `distributed` enables Kubernetes worker placement. |
| `controller.workers.apiUrl` | `AGENTIHOOKS_CONTROL_API_URL` | Worker registration API URL; an empty value leaves the worker runtime unconfigured. |
| `controller.workers.podPolicy` or `podPolicyConfigMap` | `AGENTIHOOKS_POD_POLICY_FILE` | Approved Pod policy, including namespace, profiles and optional pool budget. |
| `controller.workers.imageTag` | `AGENTIHOOKS_WORKER_IMAGE_TAG` | Worker image tag, never a digest. |
| `controller.workers.profile` | `AGENTIHOOKS_WORKER_PROFILE` | Profile present in the policy; determines the next worker's requests. |
| `controller.workers.cap` | `AGENTIHOOKS_LAUNCH_CAP` | Positive whole-number launch cap. |
| `controller.workers.projects` | `AGENTIHOOKS_LAUNCH_PROJECTS` | Nonempty project list, rendered as comma-separated project names. |
| `controller.workers.brain` | `AGENTIHOOKS_LAUNCH_BRAIN` | Required brain setting for worker launches. |

For example, merge this fragment into an already valid Pod policy, retaining
its namespace, selected profile and other required fields:

```json
{
  "worker_pool": {
    "pods": 4,
    "cpu_millis": 8000,
    "memory_mib": 12288
  }
}
```

The values declare a four Pod budget with eight CPUs and 12288 MiB of memory.
Use the [Pod policy schema](../swarm-v2/schemas/pod-policy.json) for the complete
policy contract. The chart can read that policy from an existing ConfigMap:

```yaml
deployment: distributed
controller:
  workers:
    podPolicyConfigMap: approved-worker-policy
```

The ConfigMap must contain `pod-policy.json`; retain the deployment's existing
API URL, image tag, profile, cap, projects, brain and service account settings.
The controller needs Kubernetes access to list Pods and ResourceQuotas in the
policy namespace. A missing `worker_pool` still permits a known namespace quota
to supply room. If only one source is readable, that source supplies the room.

### Inspect capacity and off reasons

Run the live command in the deployed controller environment, so it receives the
same deployment flag and worker settings:

```bash
agentihooks swarm example-swarm autoscale
agentihooks swarm example-swarm autoscale --json
agentihooks swarm example-swarm status
```

`autoscale` computes a read-only decision; it neither refreshes account quota nor
writes the stored capacity decision. `status` shows the stored host room from
the last capacity decision. A pool reading reports Pods, CPU and memory requested
against the declared budget and how many more fit. A zero room holds new spawns;
manual scaling still obeys the host room gate.

Both commands print each hive by its registry name, such as `hive-jr63`, or
`unnamed hive` while it has none, in the host room, hive, binding limit, refusal and exit
hold lines and the Hive column of the agent rows. `--json` keeps the hive id.

The host pressure alert is always off in deployed mode, even when worker room is
available. After the pressure check records that state, `status` prints:

```text
host pressure alert off: a deployed controller's own node says nothing about worker capacity; the host room line shows the worker pool reading or why it is off
```

If the Kubernetes runtime is absent, autoscale instead reports:

```text
host room None: host room off: the Kubernetes runtime is not configured on this deployed controller, so the worker pool cannot be read and spawns pass
```

Refused worker settings append the settings refusal to that reason. If no worker
reading is wired into the controller tick, its host room is also off with an
explicit reason. If neither namespace quota nor pool budget yields known room,
the reason names the missing budget or failed reading. Unknown room permits
spawns through the host gate; quota and launch controls still apply. Check the
runtime settings, policy profile, declared pool and namespace API permissions
when room is unknown. Do not use the controller node's load to infer worker room.

## Context recycle

When its context reaches `AGENTIHOOKS_COMPACT_LIMIT` thousand tokens (default 500), a swarm agent receives a handoff preparation directive. Its deadline is twenty five minutes later or the hard gate, whichever comes first. The hard gate sits `AGENTIHOOKS_HANDOFF_MARGIN`
thousand tokens above the limit (default 50, so 550 by default); there a hook tells it to write a handoff document and a recap and run
`agentihooks swarm <id> handoff <doc> --recap <recap>`, then stop. From that point PreToolUse denies every tool call except
reading files (in the shell too: cat, head, tail, ls, wc, grep, git status, log, diff, show), writing or
editing files under `~/scratchpad`, `agentihooks swarm <id> handoff <doc> [--recap <recap>]`,
`agentihooks swarm <id> learned <text> [--maturity <level>]` for a level below canon, `agentihooks swarm <id> learned <text> --maturity canon --warrant <text>` with its two options in either order, and the `agentihooks ledger` comment, say, leave and ack commands, each as one command with no chaining; the deny
reason repeats the handoff command. The task stays claimed, and the next tick starts a
successor on the same task with the document in its opening prompt. A task that already has a pull request
keeps it and stays in `pr` state under its successor. `agentihooks swarm <id> set compact-limit=N`
sets the limit of one swarm, so swarms on one computer can have different limits. A running session follows a change
at its next tool call; the last limit read holds while Redis cannot be reached. With 0 the swarm has no limit of its
own and `AGENTIHOOKS_COMPACT_LIMIT` of the session's process holds, which for a session launched while the swarm had
a limit is that limit.

A number of 1 to 99 is refused, because it would block every running session of the swarm at once.

Every agent's opening prompt carries its seat's priming chain, in order: the handoff document, the swarm
culture, the latest recap, the learned notes, then up to three older recaps (the count of any further ones is
stated). A missing piece is named, not skipped; a seat with no history and a swarm with no culture get a prompt
that says so. Recaps and learned notes live in Redis under the seat and are append-only.

Each learned note has a maturity: `data`, `note`, `insight` or `canon`, ranked in that order; notes written
before maturity existed read as `note`. Each write retires the oldest active noncanon notes beyond
`AGENTIHOOKS_SEAT_LEARNED_CAP` (default 200), preserving canon and note numbers; blank, noninteger and negative
caps are refused before any write. The priming chain lists canon first, then insights, then notes, and
shows data only as a count. The seat brief, `seat notes` and the MCP seat resource print each note of a swarm seat with its
age in whole days since its stored `at`; a note older than 14 days is marked to check before acting on it. A canon
note that carries a warrant prints it after its text as `(warrant: ...)`; a note with no warrant, and a note that
is not canon, prints as before.
A canon note and a seat note have no end by time: only enforcements have a time to live. A note goes only by a
retirement on purpose that names its reason, or, below canon, by the count limit of its seat. The age of a note is
still shown, and an old note still carries the cue to check it before acting. `python -m
scripts.swarm.time_retired_restore SLUG` lists the notes the seven day rule retired before 2 January 2027 and,
with `--apply`, puts them back: canon always, the others newest first for as many as the seat's count limit has
room.
`agentihooks seat brief` prints culture, handoff, latest recap, canon and the
seat's newest own notes. Culture, handoff and canon print whole every time; only the own notes page, newest
first, within `AGENTIHOOKS_SEAT_BRIEF_MAX_BYTES` (default 16000 bytes). Its footer
names `agentihooks seat notes`, which pages the notes the brief left out. `promote` only raises a note, never lowers it, and records each step with its
reason. A note becomes canon only with its warrant, the operator's quoted words or the evidence that earned it. The culture is one text per swarm, kept in Redis outside the swarm's own keys, so like seat memory it
survives `remove` and a swarm created again under the same id reads it.

### Keep going past the limit

The operator can open a window without a limit for one master session, of a ledger swarm or of a quick swarm, by
typing in its pane. The first compaction of
that session closes it, so after each compaction he has to open it again.

| He types | What happens |
|---|---|
| `keep going` or `keep pushing`, anywhere in a message, in any case | No preparation directive, no hard gate and no `context overrun` finding for this session and its sub agents, and the tick resumes it in its own conversation when its pane ends. A handoff that was accepted and still waits is taken back: the master stays, also when the handoff had already finished its record and no successor sits. The master confirms it in one line. |
| nothing, and the session is compacted | The window closes: the limit and its directives are back, and one line tells the master to say so, to start no new sub agents and to let the running ones finish and hand off before the hard gate. |
| `continue with handoff`, `do the handoff now`, `handoff on` or `handoff now` | The limit is back at once and the master gets the directive to hand off now, whatever its size. A handoff his keep going took back counts again and completes 300 seconds after that word, once its answer has ended. |

Keep going and the 300 second hold are two things. Keep going lifts the context limit and takes a waiting handoff back;
the hold keeps a live master in its seat while he talks to it, whatever wants to end it: his handoff word, the context
limit, an account move, scaling down, a recycle, a hive drain, the stray reaper or `terminate-agent`. It lasts while his
last message waits for its answer and 300 seconds from that answer, with Remote Control too.
The answer is the end of the first turn after his message, so a turn of a cron or a delivery makes the hold no longer.
After his handoff word it is 300 seconds from that word. The hold running
out never ends keep going, and keep going never holds a master against another reason than a handoff or the context
limit. A handoff given after keep going counts. A master that handed off and is held keeps its tools past the hard gate
to answer him. A dead master is replaced at once, whatever he typed, and the word `stop` ends no seat. His word and its
time are kept beside the time he last typed, in a file on the master's machine first and then in the swarm's store; a
quick master keeps them in its seat folder.

Text he wrote and has not sent holds a live master too, for as long as it stands in the input line and 300 seconds more,
so the counter starts again when he deletes it. It starts at the first look that finds the text gone, never at the last
one that saw it, so a master stays a little longer than 300 seconds and never shorter. Text he sent counts from when he
sent it. A faint suggestion of Claude Code, a choice on screen and a text the swarm
typed hold nothing. A pane that cannot be read holds; one that is gone, and a master whose process ended, do not. The
line is read on the master's machine, by whoever asks there and by the hive at each heartbeat, which sends the time to the
store for a tick that runs elsewhere. No hook reads the pane. The exit record of a session, in
`~/.agentihooks/session-exits/`, names what stood in the input line: `input_text` when he wrote it, `input_suggestion`
when it was a faint suggestion.

`tests/acceptance/test_master_seat_words.py` holds the table of every combination of the master's state, keep going, the
hold, the reason for the end and the kind of swarm. `scripts.swarm.operator_grace` is the one place that decides, and a
Semgrep rule refuses a second.

`agentihooks swarm <id> seat-words-smoke [--kind normal|quick]` plays the chain live, in about twenty minutes: a message,
a handoff that is held, keep going, five quiet minutes, the handoff word, six minutes with unsent text in the input line,
five quiet minutes and the successor. Then it
asks the real gate about the successor's session: no keep going, and the context limit back at its normal value. The same
question while keep going stands has to find the limit lifted and the first master listed as live. It uses a throwaway ledger
swarm and a throwaway quick swarm with real Claude sessions, each with its own home, herdr server, store and ledger
server. Its masters start on the stored claude ai login that is valid longest, an hour at least, and that no live master
holds, on this host or on any hive, without the part that renews it. No program of the run gets the secret store's
address or token, so a run cannot renew or publish a login. The run holds its login alone, by the lock the masters of
the host take a login with, from before its start until its end or the death of its process, so a master that starts
meanwhile takes another one; a master of another hive is seen only when the run starts. The last login with room is left
to the masters. When no login is free, or while a master is starting and its login is not known yet, it plays nothing,
says why and tries again later. At its end, a red or a stopped one included, it ends its programs and removes its folders
with the login in them; a red run keeps the end of each log and the screen in its record, and one that is red before
its first pane exists keeps the logs. Of a killed run the next look
of the hive, every ten minutes, removes the home with the login in it and leaves the logs in the scratchpad for reading. The fresh
session check `seat-words-leave-no-login` holds this. It keeps its record in the swarm and
tells the front door master when it is red. Each new image is played once, never from a checkout, by one claim all hives
and swarms share. The claim ends after 30 days, and a run that played nothing frees it when it is its own swarm's. The
run logs to `~/.agentihooks/logs/seat-words-smoke.log`. The fresh session check `master-seat-words` passes only on a
green run of both kinds on the code the session loaded.

`python -m scripts.swarm.hand_start_smoke` plays a cut master start on the same kind of throwaway computer, usually in
about eight minutes: `master up` is killed once its session runs, and the hive that runs the session has to make the
record whole in its next round after the launch lock ends. Then the slave has to sit within two ticks and the page has to count
both under the hive `root` alone. No hive plays it by itself. It prints its record and ends with 1 when it is red. Its
master runs on Codex, so the session that plays it needs a Codex quota token: a Claude front door master takes a stored
claude ai login, which a throwaway computer must not share with a live master. The Claude case has tests but no live run.

`python -m scripts.swarm.revive_smoke` plays a dead front door master brought back by its slave on the same kind of
throwaway computer, in 208 seconds in its run of 26 December and eight to nine minutes before the launch of the next
master ran detached: `master up` runs whole, the slave sits, then every
process of that master on that computer is killed and nothing else, but only once its launch is over: its launch check
has passed, no start of it is pending and the two minutes of its start deadline are gone. A master that ends inside its
launch is a failed launch, which the tick starts again by itself with no word to the slave, so a run that ended it there
would not show the slave. The tick has to open the down record of the seat
with its one wake item in the slave's inbox, and one other master has to be at work in a pane of the seat with a start
earlier than the two minutes after which the tick revives the seat itself; a start at or after them is red and says
the tick did it. The launch of the next master runs detached, so its record gets its pane as soon as the session sits:
the run gives it four minutes, less than the five of the master launch lock, and is red after them. In the run of
26 December the master was ended at second 121, the slave was woken at second 149 and the next master was whole at
second 200, with the launch lock free again within 20 seconds. Then the down record has to be closed, the wake item done, the same slave still seated and the
page has to count both under the hive `root` alone. No hive plays it by itself. It prints its record, with both master
names, their harness and the seconds from the wake to the start, and ends with 1 when it is red. Its masters run on
Codex for the same reason, so the session that plays it needs a Codex quota token and the Claude case stays with its
tests.

The last order wins, and common typing slips such as `keep goin` and `hand off now` count. Only words he typed
count: a pasted block, a quoted line, a scheduled prompt, an inbox item and the text of another agent never do. A phrase
inside quotation marks, after an article ("the keep going") or spoken of ("this keep going is") is a mention, and one asked about ("why did you keep
going", "is keep going still on?"), a denied one ("don't keep going") or a handoff meant for another agent ("tell
inbox6 to do the handoff now") changes nothing.

The state is one file, `~/.agentihooks/keep_going/<session id>.on`. It survives a restart, needs no
Redis, and belongs to that session alone: a successor starts with the limit on. The model's own window stays: once the
harness reports less than 5 percent of it left, the master gets one warning line and nothing is blocked.

Claude Code reports the compaction of a sub agent with the session id of its master (`SessionStart`, source `compact`).
The hook therefore only notes the event, in `<session id>.compacted`, and at the master's next step reads its transcript
from that point on: a `compact_boundary` of the master's own conversation closes the window, one of a sub agent does not.
On another harness, or without a transcript, the event alone closes it.

### Sessions that lose their swarm identity

A hook knows a session belongs to a swarm from its environment: `AGENTIHOOKS_AGENT_NAME` names a swarm lane and
`AGENTIHOOKS_SWARM` (or the slug inside the name) names the swarm. A session can lose those variables partway
through its life. When the launch wrapper dies, the agent is reparented and `swarm_pin.unpin` strips those variables from
its later hooks. Without the session pin described below, those hooks treat the session as an ordinary one: no preparation directive, no
hard gate and no marker, however large the context grows. One tick spawned master reached 930 thousand tokens this
way before the operator shut it down.

The first time a hook sees a swarm session that already has a context usage snapshot, it writes a pin beside the
markers: `~/.agentihooks/context_usage/<session id>.swarm`, a JSON object with the swarm slug and the compact limit.

```json
{"swarm": "rig-grade-swarm", "compact_limit": 500}
```

Each tick pass writes the same pin for every live agent whose pane reports a conversation, with the swarm's
configured `compact-limit`. The swarm of a pin never changes; its limit follows
the setting, from the tick and from the session's own tool calls, and 0 stands for a swarm with no limit of its own. A later
hook in that session that finds no swarm identity reads the slug from the pin, so the session still gets the
preparation directive at the compact limit and, past the margin, the hard gate with its handoff command.

| Session | Preparation and hard gate |
|---|---|
| Swarm identity in its environment | Yes; pinned once a usage snapshot exists |
| Identity lost after a hook or the tick pinned it | Yes, from the pin |
| No identity on any hook and never pinned by the tick | No |
| Operator lane (`AGENTIHOOKS_SWARM_LANE=operator`) | No, and never pinned |
| Nested session started from a swarm agent | Not from the parent's pin: it has its own session id |

The preparation directive, the hard gate and the Doctor detector below use the limit stored in the pin, and
`AGENTIHOOKS_COMPACT_LIMIT` where the pin holds none. The margin is `AGENTIHOOKS_HANDOFF_MARGIN` of the hook process.

### Doctor context overrun detector

The Doctor's `context overrun` detector runs with the other detectors on every Doctor pass. For each agent of the
watched swarm with a recorded conversation, it reads that session's context usage snapshot and raises a finding
when the context is at or over the compact limit plus `AGENTIHOOKS_HANDOFF_MARGIN` and neither a `prepare` nor a
`recycle` marker exists for the session. That state means the recycle directive never reached the session.

The compact limit comes from the session's pin; a session with no pin uses the swarm's configured limit, else
`AGENTIHOOKS_COMPACT_LIMIT` (default 500). The finding id is `context-overrun/<agent name>`, its evidence names
the session, the context in thousands of tokens and the agent state, and its number is the context in thousands
of tokens. Measure it before and after a fix:

```bash
agentihooks doctor rig-grade-swarm measure context-overrun/master@323133-0175
```

The command prints 0 once the finding is gone.

### Troubleshooting context recycle

| Symptom | Check | Cause and action |
|---|---|---|
| A swarm agent is past the hard gate and keeps working | `ls ~/.agentihooks/context_usage/<session id>.*` | No `.prepare` or `.recycle` marker and no `.swarm` pin: the session lost its identity before any hook or tick pinned it. The `context overrun` finding reports it; ask the agent for a handoff through the inbox. |
| The snapshot reads under the limit while the pane shows more | `<session id>.json`, field `used_tokens` | The statusline has not refreshed the snapshot; the directive fires on the next hook after it does. |
| A `context overrun` finding names the wrong limit | `<session id>.swarm`, field `compact_limit` | The pin follows `swarm set compact-limit` at the session's next tool call; a session that makes none keeps the old number until the tick or its next call. |
| An operator lane session gets no directive | `AGENTIHOOKS_SWARM_LANE` | Expected: operator sessions are never recycled or pinned. |

[Pull request #4024](https://github.com/the-cloud-clockwork/agentihooks/pull/4024) delivered the pin and the
detector; its red Proofs run reproduced a stripped identity master whose directive returned nothing.

### Doctor master prompt detector

The tick records when each agent entered the input prompt its pane waits on, kept while the same prompt holds and
cleared once the pane leaves it. The Doctor's `master prompt` detector reads every watched master row with an input
prompt and that time, and raises a finding once the wait reaches fifteen minutes. The finding id is
`master-waiting-on-input/<seat>`; its evidence names the seat, the prompt, the minutes waited with the time the wait
began, and the agent. Its number is the minutes waited rounded down to fifteen minute steps, so a judged finding
returns only when the wait grows by another fifteen minutes. The Doctor never types into the master pane; the
operator answers the prompt.

### Doctor missing headroom detector

The tick admits a launch onto a worker hive only on that hive's fresh headroom reading, so a live hive whose reading
lapsed refuses every launch with `missing telemetry: no fresh headroom reading` and the Doctor otherwise sees it only
as a failed spawn. The `headroom` detector reads every registered hive at the pass time and raises
`missing-headroom/<hive id>` for each live hive, other than the interface hive, with no headroom reading inside its
expiry. Its evidence names the hive, its last heartbeat and its version; its number is 1. The workstation measures its
own room at each launch, so the interface hive is left out.

### Doctor hive pool detector

A release roll under the Recreate strategy drains every pod of a hive deployment at once, so launches meant for that
kind of hive spill onto whatever hive is left, which then refuses them for room. The `hive pool` detector groups the
worker hives into pools by their measured shape, CPUs and memory limit, as `<cpus>cpu-<mb>mb`, and remembers each
hive's pool by its id so a hive that stops publishing headroom stays in it. A hive is ready when it is live, not
draining and has a fresh headroom reading. Each Doctor pass keeps, in the watched swarm's `doctor-hive-pools` key,
the first pass that found each pool with no ready hive and every task whose launch the tick refused for room in any
swarm since then (a placement wait whose reason says `has room`), counted once per task however many ticks refuse it
again. A pool down for ten minutes raises `hive-pool-down/<pool>`; its summary
names the minutes down and the tasks refused a launch meanwhile, its evidence names the pool, the down start and its hives,
and its number is the minutes down. A ready hive in the pool clears it, and a pool whose hives lost their records is
forgotten.

### Doctor slot census detector

Six parallel local slot claims once passed a cap of six with nine agents local, and nothing kept what each claim had
counted. Each claim now journals its names (see [The local agent cap hold](#the-local-agent-cap-hold)), and the
Doctor's `slot census` detector checks them on every Doctor pass.

It reads the tick journal's `local slot claim` lines of the last hour whose prefix is the watched swarm, and the
agents of every swarm in the store: current agent records and the ended ones in each swarm's history. For each claim
it lists the agents live at the claim's instant that the claim did not name, by bare name or `<slug>/<name>`. An agent
is live when all of these hold:

| Condition | Field |
|---|---|
| Runs on the local backend | `runtime_backend` is `local` or absent |
| On the claiming machine | `hive` is empty, absent or the claim's machine |
| A worker | `lane` is not `master` |
| Not done | `state` is not `finished` or `ended` |
| Holds a pane | `pane_id` is set |
| Started by then and not ended | `started_at` at or before the claim, `ended_at` unset or after it |
| Not the claim's own task | another swarm, or another task in the watched swarm |

A claim that left out one or more live agents raises one finding:

| Field | Value |
|---|---|
| kind | `local slot census` |
| id | `local-slot-census/<agent>@<claim time in ms>` |
| summary | `the local slot claim for <agent> left <n> live local agents out: <names>` |
| evidence | `journal at <ms> pid <pid>: <journal line>`, then `<name> of <slug> on task <task>` per agent left out |
| number | the count of agents left out |

The detector compares recorded agents only. The claim also counts named Claude or Codex sessions on the process table,
so a pane with no agent record never raises a finding. A journal that cannot be read fails the detector with
`local slot claims unavailable: <error>`, and the other detectors of the pass still report.

Measure a finding before and after a fix:

```bash
agentihooks doctor rig-grade-swarm measure local-slot-census/engineer@d44a5a-1999@1793000000000
```

It prints 0 once a finding the Doctor saw is gone, and refuses an id it never saw. The claim time is part of the id, so
a finding also leaves once its claim is older than the hour the detector reads. To compare a fix, measure the class
instead of one id, the same way before and after:

```bash
agentihooks doctor rig-grade-swarm measure local-slot-census
```

It prints `local-slot-census count <findings> unknown <failed detectors> max <most agents left out>`, and refuses
with `no finding of the class local-slot-census has been seen` until the Doctor has seen one. With no current finding
and a failed detector it prints `local-slot-census is unknown because <failures>` instead of a count of 0.

[Pull request 7995](https://github.com/the-cloud-clockwork/agentihooks/pull/7995) delivered the journal line and
the detector.

### Doctor unclaimed launch detector

A launch path that skips the local slot claim writes no journal line, so the slot census cannot see it. The
`unclaimed launch` detector reads the same claim lines and agents as the slot census and counts the watched swarm's
agents started in the last hour that hold a pane on the local backend, on this machine's hive or none, outside the
`master` lane, whose name no `local slot claim` line of the watched swarm carries. Ended agents in the swarm's history
count too.

When one or more such launches exist it raises one finding, kind `unclaimed local launch`, id
`unclaimed-local-launch/<slug>`, summary `<n> local launches of <slug> in the last hour held a pane with no local slot
claim: <names>`, evidence `<name> on task <task> started at <ms> on <hive>` per launch, with `the workstation` for
an empty hive, and the launch count as its number. An unreadable journal fails it with
`local slot claims unavailable: <error>`. Measure it with `agentihooks doctor rig-grade-swarm measure unclaimed-local-launch`.

### Doctor handoff detectors

The Doctor's handoff detectors (`scripts.doctor.handoffs`) run with the other detectors on every Doctor detection
pass, timed as the `doctor.handoff` step. They read two kinds of handoff record from the watched swarm:

- **A started successor.** A prompt the tick wrote for a successor carries the handoff document, its seat and its
  task. The sender is the seat's previous occupant in the seat history, and the successor is the prompt's agent.
- **A waiting handoff.** A handoff document stored for a task whose successor has not started yet. The seat is the
  one stored with the handoff, and the sender is the `agent` field of its envelope.

Each record is checked by `missing_recap`, then by `reasked`:

| Record | Finding id | Raised when |
|---|---|---|
| A seat or a sender, or both | `missing-recap/<sender, else seat>` | No recap on the seat comes from the sender |
| No seat and no sender | `unattributed-handoff/<task>` | Always: there is no seat or sender to name |
| A started successor | `reasked-handoff/<successor>` | The successor sent a message with a question mark and at least four distinct words of four or more characters, at least 60% of them in the handoff document or the sender's recaps |

A record with an empty seat and an empty sender is reported apart, as an `unattributed handoff` naming its task.
Before [pull request #5126](https://github.com/the-cloud-clockwork/agentihooks/pull/5126) the same record raised
`missing-recap/` with an empty subject: the finding named nothing to judge, and every such record shared that one
id. A record with only a seat or only a sender stays a missing recap, named by what it has.

An unattributed handoff finding has this summary, evidence and threshold, and its number is 1:

```text
unattributed-handoff/doc-79030d0c5613b0f2
  handoff record names no seat and no sender
  task doc-79030d0c5613b0f2 with no seat on record
  no sender on record
  successor not started yet
  threshold: every handoff names its seat or its sender
```

The successor line reads `successor <agent>` once a successor has been recorded. Measure one finding, or every
current finding of the class, the same way before and after a fix:

```bash
agentihooks doctor rig-grade-swarm measure unattributed-handoff/doc-79030d0c5613b0f2
agentihooks doctor rig-grade-swarm measure unattributed-handoff
```

The first command prints the finding id and 1 while the finding stands and 0 once it is gone. The second prints
`unattributed-handoff count <n> unknown <failed detectors> max <largest number>`; it refuses with `no finding of the
class unattributed-handoff has been seen` until the Doctor has seen one.

| Symptom | Check | Cause and action |
|---|---|---|
| An `unattributed-handoff` finding names a task | `agentihooks ledger --slug <watched slug> show`, the task's claim history | The task's waiting handoff was stored without a seat, and its envelope names no agent. Judge the finding against the task's last claimant; the handoff itself still reaches the successor. |
| A `missing-recap` finding names a seat, not an agent | The evidence line `handed off by an occupant the seat history predates` | The seat history has no previous occupant for that generation, so the seat is the only name on record. |
| A finding id ends in `/` with nothing after it | `git -C <agentihooks checkout> merge-base --is-ancestor 8cdc1475c1 HEAD` | The Doctor runs code from before pull request #5126; apply it with `agentihooks doctor <watched slug> intervene pull-dev`. |

The red [Tests run 39373109267](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39373109267) on the
test only head failed on the empty subject; the green
[Tests run 39373777928](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39373777928) passed with
the fix.

### Doctor failed spawn detector

The Doctor's `failed spawn` detector (`scripts.doctor.spawns.failed`) reads the watched swarm's tick actions, the
lines the swarm timer journal prints with the swarm's slug in front. It counts these three shapes:

```text
<slug>: spawn failed for <task>: <reason>
<slug>: spawn failed for <task>, task <task> reopened: <reason>
<slug>: master spawn failed: <reason>
```

Each failed task raises `failed-spawn/<task>`, and a failed master `failed-spawn/master`. The evidence lists every
reason in journal order, the number is the count of failures, and the threshold is at least one failed spawn.

The task id stops at the first space, comma or colon. An optional `, task <task> reopened` clause may follow it, and
everything after the next `: ` is the reason, colons included. A reason from a hive or from `init-agent` usually
holds several colons:

```text
<slug>: spawn failed for dt2: hive launch failed: refused: agentihooks init-agent: canary timeout
  id        failed-spawn/dt2
  evidence  hive launch failed: refused: agentihooks init-agent: canary timeout
```

A failure whose reason says `account reservation is full` counts only when the account had room at the refusal.
When the reason carries `sessions=<n> cap=<m>`, as the hive's refusal does, it counts when `n` is below `m`.
Otherwise it counts when the last `spawn capacity for <task>` line the tick printed for that task shows an open
account of the same harness with fewer sessions than its cap.

Measure one finding the same way before and after a fix. The reading counts the spawn journal over the window, so 0
is a real reading for a task on the watched ledger or for the master:

```bash
agentihooks doctor rig-grade-swarm measure failed-spawn/t-runners-doc-worker001
```

Both the detector and the measure read the swarm timer's user journal with `journalctl --user`, bounded at thirty
seconds. When `journalctl` is not on `PATH`, exits non zero or times out, the read refuses with the error type and
its message instead of counting nothing, because an unread journal is not a reading of 0. The measure prints the
refusal and exits 1 with nothing on standard output:

```bash
agentihooks doctor rig-grade-swarm measure failed-spawn/t-plan-ref-repoint
```

```text
doctor: tick journal unavailable: FileNotFoundError: [Errno 2] No such file or directory: 'journalctl'
```

A Doctor detection pass reports the same refusal as `the spawn detector failed: SwarmError: tick journal
unavailable: <error type>: <message>`, and its other detectors still report.

| Symptom | Check | Cause and action |
|---|---|---|
| The measure or the detection pass says `tick journal unavailable: FileNotFoundError` | `command -v journalctl` in the shell that runs the Doctor | `journalctl` is not on that `PATH`. Run the Doctor on the workstation whose user journal holds the swarm timer, or add the systemd tools to its `PATH`. |
| The refusal names `CalledProcessError` or `TimeoutExpired` | `TZ=UTC journalctl --user -u agentihooks-swarm.service --since '1 hour ago' --until now -o cat --no-pager \| tail` | The user journal could not be read, for example with no user session bus, or took over thirty seconds. Fix the journal read, then measure again over the same window. |
| The measure ends in a Python traceback that names `journalctl` | `git -C <agentihooks checkout> log -1 --oneline --grep '(#8184)'` prints nothing | The Doctor runs code from before [pull request #8184](https://github.com/the-cloud-clockwork/agentihooks/pull/8184). Apply it with `agentihooks doctor <watched slug> intervene pull-dev`. |
| A finding id ends in `:`, such as `failed-spawn/dt2:`, and its reason is cut short | `git -C <agentihooks checkout> log -1 --oneline --grep '(#8039)'` prints nothing | The Doctor runs code from before [pull request #8039](https://github.com/the-cloud-clockwork/agentihooks/pull/8039), whose task id match kept the colon of a reason that held colons. Apply it with `agentihooks doctor <watched slug> intervene pull-dev`. |
| The reason reads `hive launch acknowledgement expired` | The hive acknowledgement, see [A worker that finishes before the tick collects its acknowledgement](hives.md#a-worker-that-finishes-before-the-tick-collects-its-acknowledgement) | The hive never acknowledged the start before its deadline. A hive that acknowledged a failure is reported as `hive launch failed: <cause>`. |

## One task per agent life

An agent is spawned for one task, told that task in its opening prompt, and ends when the task is done or
blocked. The prompt walks it through a fixed order: open an issue where the repo has issues, create a worktree, red test then green,
the prepush check, then in agentihooks and agentihooks-bundle a rebase and a push straight to `dev` with no pull request, and one reader over the landed diff. It then runs `done --commit`
with the GitHub link of its commit, which closes the task once `dev` contains it. Any other repository keeps its own way in; where that is a pull request, the agent
opens one and releases its seat with `ready`. An agent that cannot finish pushes its branch and calls `block`. A finished agent is retired on the next tick and its pane closed. On an `events` swarm the
tick sends the execution stop for a finished hub admitted agent to the hive that started it, and that hive reaps
the agent's session (see [Stopping an agent whose work ended](hives.md#stopping-an-agent-whose-work-ended)).

That order is for a task of kind `code` (the default) or `ci`. A task's kind (`ledger task add --kind`)
picks its prompt and the proof `done` must carry, and the ledger refuses `done` without it:

| Kind | Ends with | `done` flags |
|---|---|---|
| `code`, `ci` | a merged pull request, or a commit on `dev` | `--pr URL` or `--commit URL` |
| `ops`, `tune` | a verified system state | `--command C --output O`, and for a task that landed by a commit `--commit URL` |
| `troubleshoot` | the root cause shown by evidence, and a fix or a proposed follow-up | `--root-cause R --evidence E`, `--fix URL` or `--filed FOLLOWUP`, and for a task that landed by a commit `--commit URL` |
| `troubleshoot`, cause refuted | the claim, refuted by evidence a judge accepted, and no landing | `--refuted CLAIM --evidence URL` |
| `research` | a written finding | `--finding URL` |

The ledger also closes a `troubleshoot` task whose cause was refuted. Its proof then holds the claim as `refuted` and
one link as `evidence`, with no root cause, `fix` or `filed`. The newest comment that starts with `Cause refuted:` or
`Cause stands:` decides, from the operator, a master or a slave who does not hold the task: it must refute the cause
and carry the same link. The ledger stores its author as `judged_by` and refuses a write that names one. Such a close
waits for no fresh session check, and a reopen clears the claim and the judge and keeps the evidence.

`done --refuted "<claim>" --evidence <link>` writes that close. Until a judge refuted the cause it refuses with the
ledger's reason and two commands to run: the message to the front door master seat, with the claim, the link and the
exact comment to write on the task, and the wait on that reply. The same `done` then closes the task. It refuses a
`--pr` or `--commit`. A recorded pull request that is open has to be closed first; a merged one, or a recorded commit,
means a change landed, so the task closes with its fix. That refusal beside a landing is a registered hold,
`done_gate.refuted_landing`: it leaves after 48 hours unless fewer refuted closes were reopened than in the 48 hours
before. No flag names the judge. An unproven cause is not refuted: it
closes with `--filed` and a proposed follow up, or the task blocks.

The ledger also accepts kind `review`, paired exclusively with lane `review`. Supply both when adding a
task; selecting only the lane leaves the default code kind and is refused. See
[Add and inspect a review task](../reference/swarm-review-lane.md#add-and-inspect-a-review-task) for the API
example. The review kind names no proof fields, so `done` closes a review task with no verdict, proof or pull
request; one that records a pull request closes only after it merges, unless `--filed` names a follow up.

For `code`, `ci`, `ops`, `tune` and `troubleshoot`, `done --commit` refuses unless `dev` contains the commit and its message
names the task or its issue. The number of an issue counts only in the repository of that issue or of the task's recorded
branches, since another repository uses the same number for something else; there the message names the task itself.
An `ops`, `tune` or `troubleshoot` task that already records a commit link needs no `--commit`:
`done` judges that commit the same way. When such a task records a pull request, that pull request must be merged too.
A `troubleshoot` task marked as a fix that records no link is judged by the commit link `--fix` gives. The commit
becomes the link of the task, which its fresh session check reads. While that check still waits for a session started
after the release, `done` leaves the task `open` with no claimant and `awaiting` set to `fresh`, and ends the agent; the
merge pass closes the task, its group members and its recorded issue once the check passes. The login of a hive may not
write the list of pending checks, so for a close from a hive the merge pass registers the check. A landing by a commit
that names no check is left the same way, and the merge pass asks the slave seat of the front door once for the name,
with the checks the task's own commits registered. A `block` the blocker protocol refuses and a `park` with no open
dependency also leave such a task to that wait, once its commit is on `dev` and its worktree holds nothing `dev` lacks;
the note stays as a comment, the handoff with the task. A check that is named and not registered is refused and the
agent stays.

Once the task is saved, `done` closes its wait notices, frees its claim and seat, settles the open inbox items of the
agent and sends the doc item report. A step whose message server misses an answer is tried again for up to 20 seconds,
counted for all steps together. When the server stays silent, `done` still exits 0 and names the open steps in a `left`
field, which the next pass of the swarm settles. A failure before the task is saved is an error and settles nothing.

An open inbox item of an agent that ended is withdrawn and its sender is told. The notice is recorded with the withdrawal
and struck once it is sent, so when the message server goes silent between the two, the next exits sweep of any swarm
sends it. Its id is fixed by the withdrawn item, so no sender is told twice.

For `code` and `ci` without
`--commit`, `done` reads the pull request (`--pr`, else the task's recorded one) with `gh pr view` and refuses unless
it is merged. Both refuse when GitHub cannot be read. The tick backs this up: a `code` or `ci` task an `eng` or `ci`
agent marked done in the last day whose pull request is not merged is reopened, with a task comment naming the pull
request's state. A task closed by its commit stays done beside an older pull request that never merged: the tick reads
the commit link from the stored proof and accepts it when `dev` contains the commit and its message names the task or
its issue. A done from the master or the operator stands, and a pull request seen merged is not read again.
A `code` or `ci` task closed by its commit counts as an outcome in the ceremony finding and the Doctor rates.

`--must`, `--check` and `--judge` on `task add` store a proof contract (what must be true, how it is
checked, who judges it) that the agent's prompt carries.

### Changing the kind of an existing task

The master or the Doctor changes a task's kind when the proof the work needs turns out different from the
one it was filed with, for example a `code` repair whose real proof is a measurement:

```bash
agentihooks api --slug <id> --as <name> task set <task> kind=tune
```

`task set` sends one `task_update` operation to the ledger API, run in process over the shared store ([Ledger write
path](../reference/ledger-write-path.md)). A valid kind is stored on the same task and
nothing else moves: its id, state, claimant, proof contract and comments stay as they were, so a claimed task
stays with its owner. The next `done` then needs the new kind's proof from the table above. A `plan` task
changed to another kind moves to the `eng` lane, because the plan lane accepts only plan tasks.

A kind change also rewrites `steering.md` in the task's work folder so it shows the new kind. On a hosted ledger
the work folder lives on the agent's host, not the ledger server; when the folder is absent on the server the
rewrite is skipped and the kind still changes. The next spawn writes the steering notes on the host that runs
the task.

An unknown kind is refused before anything is stored. The API answers `400` with code `schema_invalid` and a
message naming the accepted kinds, and the task reads exactly as it did before:

```json
{"error": {"code": "schema_invalid", "message": "Operation does not match its domain schema: kind must be one of ('code', 'ci', 'ops', 'troubleshoot', 'tune', 'research', 'plan', 'workflow', 'review')"}}
```

| Symptom | Cause and action |
|---|---|
| `task set <task> kind=<kind>` answers `500 storage_error` `Resource could not be read or written`, while other fields on the same task update | The hosted ledger runs a release from before pull request [#5696](https://github.com/the-cloud-clockwork/agentihooks/pull/5696), which wrote `steering.md` even when the work folder was absent on the server. Wait for the promotion that carries #5696 to reach the hosted ledger, then run the same `task set` again. |
| `schema_invalid` with `kind must be one of` | The kind is misspelt or unknown. Use one of the listed kinds; the task was not changed. |
| `500 storage_error` on a kind change on a release that carries #5696 | The work folder exists on the server but cannot be written, a permission or disk fault. Read the ledger server log line `Ledger API storage failure` for the cause. |

`test_an_owned_task_changes_kind_over_http_and_an_invalid_kind_changes_nothing` in
`tests/swarm_ledger/test_api_v1.py` pins this over the live HTTP API, added by pull request
[#5719](https://github.com/the-cloud-clockwork/agentihooks/pull/5719). It failed against the rewrite from before
#5696 in [run 39719415326](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39719415326) with the
hosted `500` and passed with the fix in
[run 39719418457](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39719418457).

### Shared areas in the opening prompt

When the tick claims a task, it compares the task's territory with the territory of every other task in `claimed`
or `pr` state. Two entries share an area when they are equal or one is a folder holding the other; surrounding
spaces, a leading `./` and trailing slashes are ignored, and the narrower entry is the one named. Sharing an area
never blocks a claim; it moves the task back within its rank. The launch order is queue rank (or the dispatcher's
band), then tasks without an earlier failed launch, then resumed work, then tasks clear of every held territory, then
the S exception, critical path and ledger order described under [Queue rank](#queue-rank). With dispatch active,
the dispatcher's queue position replaces those last three within a band. An `urgent` task that shares an area still
claims ahead of a clear `normal` task.

The opening prompt then carries a header line once, followed by one line per running task that shares an area,
after the task, contract, workspace and group lines. Several shared areas are joined with `and`:

```text
Running tasks share areas with yours. Coordinate with each claimant through the inbox (agentihooks msg send <claimant> "<text>") and rebase on origin/dev before you land:
Task t1, claimed by engineer@a1b2c3-0001, shares hooks.
Task t2, claimed by engineer@a1b2c3-0002, shares docs/a.md and scripts/swarm/tick.py.
```

A task that shares nothing gets no such lines. The agent coordinates with each claimant through the inbox and
merges `dev` into its branch only on a real conflict. The engineer skill adds one case the prompt line leaves out:
where the repo has a merge queue, a green head is queued as it stands, because the merge group tests it on top of
the newest `dev`, and the agent also merges `dev` when GitHub refuses the enqueue.

### Split tasks across pull requests

A delivery is complete and never split (operator ruling, 14 December), and goes straight to dev with no pull request (operator ruling, 22 December): a delivery above the `AGENTIHOOKS_CODEREVIEW_FILELIMIT` cap stays whole and goes to the master with its measured changed file count (see [Configuration](../reference/configuration.md)). Halves are not declared for new work. The rest of this section applies only to tasks that already carry halves.

Such a `code` or `ci` task carries two to four halves, each with its own pull request, and keeps one task and its completion proof. A planned task names each half by a plan line range; a task with no plan names each half by a label (see [Labelled halves for tasks without a plan](#labelled-halves-for-tasks-without-a-plan)). The split was declared before any pull request was recorded. The ranges are ordered, do not overlap and, when the task has `plan_lines`, cover that range completely.

For example, a task covering plan lines 1 through 20 carries two halves, declared with:

```bash
agentihooks ledger --slug <id> --as <agent> \
  task split <task> 1-10 11-20
```

This stores the ranges in `split`. Each half still follows the normal review, checks and merge workflow. Record the first half's pull request on the same task with:

```bash
agentihooks swarm <id> pr <first-pull-request-url> --half 1
```

The task's `pr_url` names the active pull request; `split_pulls` retains the pull requests for its halves. At a worker's next Stop check, when the active pull request is merged, belongs to `split_pulls` and fewer pull requests are recorded than declared halves, the stop guard clears `pr_url`. It moves a task still in `pr` back to `claimed`, preserving both `split` and `split_pulls`. This update is guarded on the task still being in `pr`.

Continue the remaining half and record its pull request with `--half 2`. Half numbers start at 1 and must be recorded in order; a new pull request for a split task requires `--half`. Clearing the old link does not complete the task or permit an idle stop: with no active pull request, the worker must continue work or declare a valid wait. For example, while waiting for an actual dependency:

```bash
agentihooks swarm <id> wait --on task <dependency-task>
```

After every declared half has a recorded, merged pull request, close the task with the final pull request:

```bash
agentihooks swarm <id> done --pr <final-pull-request-url>
```

When the worker keeps the task, the merged final half still requires `done`. Completion refuses a missing half or any recorded pull request that is open, closed without merging or unreadable on GitHub. There is no separate configuration switch for the between-halves reset; the declared split and recorded merge state determine it.

#### Labelled halves for tasks without a plan

Standalone tasks, such as follow ups and operator orders, carry no `plan_lines` and no `plan_slice`, so they have no plan line ranges to split. Such a task names its halves by label instead, for example a compatibility change and a stacked repair:

```bash
agentihooks ledger --slug <id> --as <agent> \
  task split <task> compatibility repair
```

The ledger stores the labels in `split` in the order given, and that order is the half order. Everything after the split works as it does for ranges: record each pull request with `swarm pr <url> --half <n>` in order, `split_pulls` keeps each half's pull request, the stop guard resets the active link between halves, and `done` and `ready` complete the task only when every declared half has a merged pull request.

```bash
agentihooks swarm <id> pr <compatibility-pull-request-url> --half 1
agentihooks swarm <id> pr <repair-pull-request-url> --half 2
```

The ledger reads the halves as labels when any one of them is not a plan line range (`<first>-<last>`, such as `11-20`). Labels follow these rules:

| Rule | Refusal |
|---|---|
| Two to four halves | `halves: 2 to 4` |
| Every half is a non-empty label, or every half is a plan line range; labels and ranges never mix | `halves: plan line ranges` |
| Labels are distinct | `halves: distinct labels` |
| Labels only on a task with neither `plan_lines` nor a `plan_slice`; a planned task with labels is refused | `halves: plan line ranges` |

The first three rules are checked when the ledger receives the split. The last is checked against the task when the split is applied, and its refusal is recorded as a ledger warning that names the task, such as `tasks/t7: halves: plan line ranges`.

A planned task still needs plan line ranges: labelled halves on a task with `plan_lines` or a `plan_slice` are refused, and its ranges must still cover its plan lines. The other split refusals in the [table below](#split-refusals-and-stop-messages) apply to labelled halves unchanged.

The intent check grades a labelled half by the task description with a note naming the half's label and the labels of the other halves, and reads no plan chunk. For the split above, the second pull request is judged on the description followed by:

```text
This pull request is half 2 of 2 of a split task: it carries only repair; half 1 carries compatibility in its own pull request.
```

A labelled split's task contract carries no plan lines, so a `plan_lines` value set after the split does not enter the verdict's contract. Merge matching of each half is the same as for ranged halves; see [Intent grading of each half](#intent-grading-of-each-half).

Delivered by [pull request 4509](https://github.com/the-cloud-clockwork/agentihooks/pull/4509). Its proofs show labelled halves refused with `halves: plan line ranges` before the change ([red](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39127532741)) and accepted with their order kept, while a planned task without ranges is still refused ([green](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39127535288)). The behavior is pinned by `tests/swarm_ledger/test_task_split.py`, `tests/gates/test_intent_split.py` and `tests/swarm/test_split_pr.py`.

#### Ready handoffs for split tasks

A reviewed split task can release its seat with `ready` while checks and merges finish. The ready merge pass applies the same split completion guard as `done`: every declared half needs a pull request, and every registered pull request must have merged. A merge of the watched pull request alone cannot complete the task.

For a two half task declared above, record each half in order as its pull request becomes available:

```bash
agentihooks swarm <id> pr <first-pull-request-url> --half 1
agentihooks swarm <id> pr <second-pull-request-url> --half 2
```

After the work is complete and review is closed, prepare a Handoff v2 document using the installed `handoff` skill, leave the ledger crew and release the seat:

```bash
agentihooks api --slug <id> --as <agent> leave
agentihooks swarm <id> ready <handoff-document>
```

The normal `ready` requirements still apply: delegate or full autonomy, a recorded open pull request, and a clean worktree whose head matches that pull request. No additional environment variable enables split completion; `split` and `split_pulls` supply the configuration. Register all halves before releasing completed work. `ready` does not create a missing half or its pull request.

| Merge observation | Task and cleanup behavior |
|---|---|
| First half merged; another registered half has not merged | The task stays `pr`, with `awaiting` set to `merge` and its active `pr_url` retained, normally naming the remaining half. The ready record, handoff and worktree remain. The released worker does not need to hold its seat. |
| A declared half has no recorded pull request | Completion stays blocked even if the watched pull request merged. Finish and register the missing half; waiting alone cannot supply it. |
| Another half is open, closed without merging or unreadable on GitHub | The split guard refuses completion. Check that half's URL and GitHub state; repair unfinished work or restore the read before expecting completion. |
| Every declared half has a recorded, merged pull request | The merge pass completes the task and its group members, clears `awaiting`, removes the ready record and handoff, and runs normal worktree cleanup. `split_pulls` remains as the history. No worker `done` command is needed. |

Inspect the ledger's task and each registered pull request when completion appears stuck. The split guard does not replace normal ready recovery: red checks, closure or queue ejection of the watched pull request follow the `ready` command's reopening rules above. A different half failing the split guard prevents completion without discarding the handoff.

Delivered by [pull request 3290](https://github.com/the-cloud-clockwork/agentihooks/pull/3290). Its regression proof reproduced premature closure before the fix ([red](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38646452965)); the continuation proof passed 114 focused tests, including ready and split completion ([green](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38679415151)).

#### Intent grading of each half

The [intent check](#commands) judges each half as its own pull request. When `swarm pr` records a half, the intent prompt names that half and its plan lines, notes which plan lines the other halves carry, and reads only that half's plan slice. A labelled half is named by its label and reads no plan slice. Each recorded half keeps its own verdict, head and input fingerprint, so a `gh pr merge` of one half reads only that half's verdict.

Matching starts once the first half is recorded with `swarm pr <url> --half 1`; before that the task has no intent record, and a merge is not checked. From then on the `intent` gate matches every `gh pr merge` of the task to the half it belongs to before it reads a verdict:

- A merge that names a pull request URL is matched to that recorded half. A merge that names a bare number is matched on the number alone, against the recorded halves of every repository; when more than one recorded half has that number, the merge is refused with `Intent requires a pull request registered on this task.`
- A merge that names only a branch, or names nothing and so merges the current branch, is resolved with `gh pr view [<branch>] --json url --jq .url` in the command's working folder. A `-R` or `--repo` option is passed through, so a half in another repository resolves there. The resolved URL is then graded like a named merge.
- A merge that resolves to no pull request, because the view fails, times out after 20 seconds or prints no pull request URL, is refused:

  ```text
  task <task> is split: name the pull request url in the merge so intent matches it to its judged half.
  ```

- A resolved or named pull request that is not one of the task's recorded halves is refused with `Intent requires a pull request registered on this task.`, or, before the task's halves are registered for intent, with `intent for task <task> was judged on <url>, not this pull request. Record this half first: agentihooks swarm <id> pr <pull request url> --half <n>, then wait for its verdict.` After the first message, record the half the same way.
- A half with no verdict yet, or one judged on another head or another task contract, is refused with `Intent must be checked on this pull request head and contract before it can merge.` Wait for the tick to judge the current head. A GitHub error or timeout while reading the half's current head gives the same refusal.

For example, from the worktree of a split task's second half, both of these merge commands are graded against half 2:

```bash
gh pr merge --squash
gh pr merge engineer-example-2 --squash --repo the-cloud-clockwork/agentihooks
```

On a base with a merge queue the prod lockdown guard then refuses both, since a gh that predates merge queues, or a current one with `--admin`, merges past the queue; `agentihooks swarm <id> merge queue <url>` is graded the same way and queues.

The lookup runs only for a task whose intent record carries a split; a merge of an unsplit task reads nothing from GitHub at this step. Name the pull request URL in the merge to skip the lookup. `swarm done --pr <url>` and `ready` are not matched to a half: they read the task's latest verdict, and `done` verifies separately that every recorded half merged.

A split cannot change which pull request a verdict belongs to. Once the task records any pull request, `task split` is refused, as the table below lists, so a half's verdict always grades the plan lines it was judged on.

#### Split refusals and stop messages

| Message or condition | Meaning and action |
|---|---|
| `the task has a pull request outside the split` | A pull request was already recorded before the split. The split is refused without changing the task; declare splits before recording the first pull request. |
| `halves: plan line ranges` | The halves mix labels and ranges, include an empty label, or are labels on a task with `plan_lines` or a `plan_slice`. Give a planned task plan line ranges; give a task without a plan distinct labels only. |
| `halves: distinct labels` | Two labelled halves share a label. Rename one. |
| `halves: ordered, not overlapping` | Plan line ranges are out of order or overlap. List them in plan order with no shared line. |
| `halves: cover plan lines <lines>` | The ranges leave part of the task's `plan_lines` uncovered. Extend them to cover every assigned line. |
| `a half has a pull request` | A split half already has a recorded pull request, so the split cannot be rewritten. Keep the declared ranges and history. |
| No open pull request and no wait, after a half merged | The stop guard has moved past the merged half. Continue the next half or declare the real condition being awaited. |
| A half has no pull request yet | Completion is premature. Record and merge the remaining half before `done`. |
| The final pull request merged; close the task now | All halves have recorded pull requests. Run `done`; it verifies that each one merged. |
| `task <task> is split: name the pull request url in the merge so intent matches it to its judged half.` | The `intent` gate could not resolve the branch or current branch of a `gh pr merge` to a pull request. Rerun the merge with the half's pull request URL. |
| `Intent requires a pull request registered on this task.` | The merged pull request is not a single recorded half: it is unrecorded, or its bare number matches more than one half. Record it with `swarm pr <url> --half <n>` and wait for its verdict. |
| `intent for task <task> was judged on <url>, not this pull request. Record this half first: agentihooks swarm <id> pr <pull request url> --half <n>, then wait for its verdict.` | The merged pull request is not the half the verdict was judged on. Follow the command in the message. |
| `Intent must be checked on this pull request head and contract before it can merge.` | The half has no verdict for its current head or task contract, or its head could not be read. Wait for the tick to judge it, then merge again. |

### Ready on a task of any kind

`swarm ready` releases the seat of any task that records an open pull request, whatever its kind: code, ci, ops, tune, troubleshoot or research. An engineer whose tune or troubleshoot fix waits deep in the merge queue frees its seat the same way a code engineer does, and the tick keeps tracking the merge. The kind decides only what happens after the merge:

| Kind | After the merge |
|---|---|
| code, ci | The task closes like `done`, with its group members, and the worktree is removed. |
| ops, tune, troubleshoot, research, and any other kind | The task returns to `open` with no claimant. Its `pr_url` and the stored handoff stay, `awaiting` is empty, the worktree is removed and the swarm comments: `The swarm merged <url>. This <kind> task stays open for its proof; the next engineer continues it from the handoff its engineer left.` |

A code or ci task that declares post merge proof which is not yet recorded follows the second row too, with `awaiting` set to `verify`; see [Post merge proof](../reference/post-merge-proof.md).

The same requirements apply to every kind. `ready` refuses:

| Refusal | Meaning |
|---|---|
| `this swarm runs at <autonomy> autonomy, where the operator approves each merge` | The swarm runs at `manual` or `assist`; follow the ship steps in your prompt. |
| `record the pull request with swarm pr before swarm ready` | The task has no recorded pull request. A tune or troubleshoot task with no pull request closes with `done` and its proof. |
| `pull request <url> is merged; close the task with swarm done` | The merge already happened; close with `done` and the proof the kind needs. |
| `pull request <url> is <state>; swarm ready carries an open pull request` | The pull request is closed. |
| `pull request <url> is a draft; mark it ready for review with gh pr ready first` | Take it out of draft first. |
| `the worktree holds uncommitted changes; commit and push them first` | Commit and push, then run `ready` again. |
| `the pull request head is not this worktree's head; push your last commit before swarm ready` | Push so the pull request head matches the worktree. |

#### Example: a tune task

A tune engineer has measured the value before, changed the setting through a pull request and wants to free its seat while the pull request waits in the queue:

```bash
agentihooks swarm example pr https://github.com/o/r/pull/812
gh pr ready https://github.com/o/r/pull/812
agentihooks api --slug example --as engineer@ab12cd-0042 leave
agentihooks swarm example ready ~/scratchpad/r/t31/handoff.md
```

The handoff names the measuring command and the value before, so the next engineer can measure the same way. The task stays `pr` with `awaiting` set to `merge` until the merge pass sees the merge, prints `task t31 awaits its proof, https://github.com/o/r/pull/812 merged` and reopens the task. The tick then offers it to the next engineer, who reads the handoff, measures again once the change runs and closes it with the kind's proof:

```bash
agentihooks swarm example done --command "<the same command>" --output "<values before and after>"
```

A troubleshoot task closes the same way with `done --root-cause "<cause>" --evidence "<what shows it>" --fix <pr or commit url>`, and `--commit <commit url>` when the fix landed directly on `dev`.

Red checks, a closed pull request or a queue ejection reopen a task of any kind with `awaiting` set to `fix`, as listed in [Ready merge pass queue exits](#ready-merge-pass-queue-exits).

#### Current limits

- The opening prompt for ops, tune, troubleshoot and research tasks does not name `swarm ready`; those steps end with `done` and its proof. An engineer of those kinds that holds a queued pull request runs `ready` as shown above.
- A task closes only on a registered fresh session check when it is marked as a fix, names a check, or landed a file an agent or the operator sees in agentihooks or a loaded bundle. `swarm done`, the merge pass and `task set state=done` read the landed files; tests, docs, release notes, feature records, GitHub workflows, the Semgrep rules, `test-retirements/`, the rulings in `mutation-clearances/` and the CI scripts in `deploy/helm/agentihooks-swarm/ci/` alone need no check. A landed script that only GitHub workflows start needs none either: it closes on its commit once a job on `dev` was green with the step that ran it, in a run that holds the commit and may be red for another job. Each script is judged alone by who names it in the landed tree. One that a hook, a service, an image, a chart, a profile, the packaging or a session check also names keeps the check, and so does one no workflow step starts. A name put together wholly from outside the tree is not seen. A fix that changed GitHub workflows, actions or CI data files closes the same way: each job its commits changed must have run and passed in a finished run on `dev` that holds the landed commit, a skipped or cancelled job does not count, and the refusal names the job and its workflow. A changed job that no run on `dev` can start, by its own condition or that of a job it needs, is left out and named as left out; a landing of only such jobs stays refused. A job that calls a workflow counts by the last jobs of that workflow, and a changed action by a job that uses it. A CI data file or a removal alone, and a workflow or action no run on `dev` can show, keep the session check. The refusal names the file, says why, and names the command that lists the checks, `agentihooks ledger fresh-checks`, with at most five close names. A landing in a repository no session loads needs no check. For a marked task the live hives decide: each reports the bundle it loads, and the task waits when one names the repository, when one has not reported, or when no hive is live. Only a master, slave, planner or dispatcher sets `fresh_check`, so `swarm done --commit` leaves a landing that names none open with no claimant and the merge pass asks the slave seat for the name; for a pull request of a code or ci task the engineer sends the link to the front door master. A check that cannot see what it asks about on a machine, as `lab-scheduler-first-start` without a cluster login, writes the reason as `cannot_tell` in the receipt, does not pass, and the task waits for a session on a machine that can. A check the host's own package lacks is judged by the hosted ledger service, whose package may be newer: a name it lists waits for its receipt like any other, a name neither knows is looked up on `dev`. One that `dev` registers closes the task at once when its receipt already passed for this task, check and landing. Without that receipt, or when GitHub did not answer, it is refused as not in this build yet, which raises no alert; the refusal says so when GitHub was silent, and the next try asks again. For one `dev` registers, `swarm done` leaves the landed task open with no claimant and the merge pass tries it again after the next update; without an answer the agent keeps the task and runs `done` again. One that `dev` does not register is refused as wrong, with the same command and at most five close names, and raises an alert. The task also stays open while the service does not answer. A session whose store did not answer at its start records its receipts later: its tool calls start up to three tries, 1, 5 and 15 minutes apart, each in a process of its own, and the receipt keeps the original start. A session on a hive has no checkout beside its installed package, so it judges by the commit its image was built from and the history in the hive's own clone; an image that names no full commit, or one the clone lacks, writes no receipt. When two sessions judge one fix, a passing receipt stays: a later answer for the same landing and check that is no pass is not written, and no running build is noted for it again.
- `swarm done` checks a recorded pull request on a task of every kind. A task of a kind other than code or ci closes while its recorded pull request is open only when its proof gives `--filed`, and the merge pass then has nothing left to track.

#### Troubleshooting

- **`swarm ready carries a code or ci pull request; this <kind> task closes with swarm done and its proof`.** This refusal was removed by pull request [4502](https://github.com/the-cloud-clockwork/agentihooks/pull/4502). Seeing it means the `agentihooks` that ran predates that change; update the install and run `ready` again.
- **The pull request merged but the task still reads `pr` with `MERGE`.** The merge pass leaves the task alone while an agent that owns it is still live, and keeps its ready record when another agent holds the task's claim. It retries on each tick once the owner has ended.
- **A tune task reopened with no `FIX` label after its pull request merged.** That is the expected outcome: the task waits for its proof. Read the swarm's comment on the task and the handoff, then close it with `done` and the proof.

`tests/swarm/test_ready.py` pins this behavior: `test_ready_records_the_pull_request_and_head_and_ends_the_agent` runs for code, ci, tune, troubleshoot and ops tasks; `test_a_merged_pull_request_leaves_a_task_of_another_kind_open_for_its_proof` covers the reopen; `test_a_merged_pull_request_of_another_kind_waits_while_its_owner_is_live` and `test_a_merged_pull_request_of_another_kind_keeps_its_record_when_the_claim_release_is_refused` cover the two cases where the task is left unchanged. The tests failed first on [run 39126290206](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39126290206) (seven expected failures) and passed on [run 39126356416](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39126356416).

### Recovering a released task after red checks

An engineer can finish review and release its seat with `swarm ready` while
checks run. The task stays `pr`, with `awaiting` set to `merge`; the ready
record and Handoff v2 document give the merge pass responsibility for the
remaining checks and queue. A normal `wait --on checks` keeps the engineer
responsible and wakes that engineer when checks resolve. Releasing with
`ready` lets a successor take over when a repair is needed.

#### Release and repair example

After the review closes, publish the final change, record its pull request
and take it out of draft. From the task worktree, use the handoff skill to
write a Handoff v2 document naming what was delivered, the evidence, and what
a successor should inspect if checks fail. Replace the example values below
with the recorded swarm, agent, pull request and handoff document:

```bash
agentihooks swarm example pr https://github.com/o/r/pull/812
gh pr ready https://github.com/o/r/pull/812
agentihooks api --slug example --as engineer@ab12cd-0042 leave
agentihooks swarm example ready <handoff-document>
```

`ready` requires delegate or full autonomy, a clean worktree and a worktree
head matching the open pull request. See [ready on a task of any kind](#ready-on-a-task-of-any-kind)
for refusals and the different proof requirements after a merge. An accepted
release ends the engineer's session; the engineer stops working on the task.

When the current head's checks resolve red, the ready merge pass reopens the
task for repair once no live owner holds it. It sets `state` to `open`, clears
`claimed_by`, sets `awaiting` to `fix` and comments on the task. Its action
line identifies the reason, for example:

```text
task t31 reopened, https://github.com/o/r/pull/812 has red checks
```

The pull request, delivery branch and stored handoff remain available, and
the worktree stays in place for repair. The tick offers repair work ahead of
fresh work of the same rank. A successor reads the supplied handoff and task
comments, checks the existing pull request and continues its recorded branch.
If GitHub still has it queued, dequeue it with `swarm merge dequeue <url>`
before publishing a repair:

```bash
agentihooks ledger --slug example show
gh pr checks https://github.com/o/r/pull/812
agentihooks swarm example merge state https://github.com/o/r/pull/812
agentihooks swarm example prepare
cd <returned-worktree>
# Fix the reported failure, then publish the explicit changed files.
agentihooks swarm example publish --message "Fix the failed check" -- <files>
```

Use [continuation publication](#publishing-after-a-successor-prepares-a-branch)
to retain the existing delivery branch and pull request. After review and checks meet
the normal ship requirements, record the existing pull request with `swarm
pr`, then release with a fresh handoff or queue the green head using `swarm
merge queue`. A new claimant does not require a replacement pull request.

#### Recovery rules and configuration

The ready merge pass handles red checks without waiting for the watchdog's
red limit. Its checks stage uses [the same head and resolution rules as a checks wait](#when-a-checks-wait-ends).
Unavailable GitHub reads and unresolved checks hold the ready record for a
later tick, and each hold writes a
[merge pass hold line](#merge-pass-hold-lines). Closure without merge,
conflicts and queue exits can also need repair; green queue exits can be
retried automatically. See [ready merge pass
queue exits](#ready-merge-pass-queue-exits) for those outcomes.

The [stall watchdog](#stall-watchdog) also inspects pull requests on claimed
or `pr` tasks, including tasks released during checks. It alerts after the
configured limit and never reopens or stops a task; task and owner state stay as
they are. The ready merge pass's red check recovery is separate.
A task awaiting a ready merge is exempt from the watchdog's green and missing
owner cases, so its released seat alone does not make it an orphan.

To change the red stall limit, configure the environment of the process that
runs the swarm tick, for example `AGENTIHOOKS_STALL_RED_MINUTES=20`. This takes
a positive whole number of minutes; invalid values keep the 15 minute
default. The other limits and dependency holds are listed under [Stall
watchdog](#stall-watchdog). These settings do not change when the ready merge
pass reacts to resolved red checks.

A fresh claimant gets the full applicable watchdog limit: red, green and
unmergeable clocks are bounded by its current session start, the latest push
and red result, and the tick's last wake of the owner. Time before that claim
cannot immediately exhaust its allowance. Queued red checks do not trigger
the red case, and draft conflicts or conflicts with a live working owner
hold the unmergeable case. Outage time is excluded.

#### Troubleshooting released work

| Observation | Check and action |
|---|---|
| Released task shows `MERGE` while checks run | Expected. Read the current head's required checks; an unresolved result holds the merge pass. |
| Released task stays `MERGE` after its checks turn green | Read the task's [merge pass hold lines](#merge-pass-hold-lines) in the tick process log; each names why the pass did not queue it. |
| Red checks, but no successor yet | Read the task comment, current claimant and swarm capacity. The merge pass waits for an existing owner to end and preserves a changed claim. |
| Task reopens with `FIX` | Read the handoff and failure reason, prepare the continuation and repair the existing pull request. |
| Watchdog alerts without reopening | Expected: the watchdog only alerts. Act on the task the alert names. |
| Newly claimed task is stopped immediately for an old red result | Compare the current claim and push with the recorded watchdog reason; verify the running tick includes the claim timing correction in [pull request 3103](https://github.com/the-cloud-clockwork/agentihooks/pull/3103). |

#### Observed recovery time

The read only [Doctor measurement](https://github.com/the-cloud-clockwork/agentihooks/issues/4562)
compared equal 24 hour windows around the watchdog's application. For released
tasks needing pull request action, excluding dependency holds and drafts,
median unowned time fell from 16 to 3 minutes, waits over 20 minutes from 22
to 5, and waits over 90 minutes from one to zero. Those are cohort results,
not a recovery deadline: dependency holds and drafts changed the overall tail.
In equal windows around the claim timing correction, wrongful stops of fresh
claimants fell from 21 to zero. The source task records the measuring commands,
window boundaries and outputs.

### Ready merge pass queue exits

After `swarm ready` releases a seat, the tick's merge pass queues the pull request once its checks pass and then waits on the merge queue the way `wait --on merge` does. Each tick it reads the pull request again; when the pull request reads open and outside the queue it reads it a second time before judging, so a queue that is still settling is not mistaken for an exit. It is not judged while its checks are still running, nor, for five minutes after the pass queued it, while the pass has never seen it inside the queue. A pull request seen back in the queue, for example after the [Queue retry workflow](../reference/delivery-tiers.md#lost-runner-requeue) put it back for a lost runner, keeps the task waiting.

A pull request that is still open but that GitHub marks unmergeable, inside or outside the queue, follows [Unmergeable entries](#unmergeable-entries) instead, once no dependency of the task holds it.

When the pull request is no longer in the queue, the pass decides from its state and its checks on the current head:

| Observation | Task outcome | Tick action line |
|---|---|---|
| Merged, code or ci task | The task closes like `done`, with its group members. | `task <id> done, <url> merged` |
| Merged, task of another kind | The task returns to `open` with no claimant, its pull request kept, awaiting its proof. | `task <id> awaits its proof, <url> merged` |
| Closed without merging | Reopened for the next engineer with the handoff, `awaiting` set to `fix`. | `task <id> reopened, <url> was closed without merging` |
| Left the queue with a red check | Reopened once its checks have finished, `awaiting` set to `fix`. The pass reads no merge group run and never queues the pull request again. | `task <id> reopened, <url> left the merge queue without merging` |
| Left the queue with every check green, and none of its own merge group runs failed | Queued again at the same head; the task keeps its claim and gets the comment `The swarm queued <url> again: it left the merge queue while green and no merge group run of its own failed, so the task keeps its claim.` | `queued <url> for task <id>` |
| Left the queue green, but one of its own merge group runs failed, the runs could not all be listed, or it was already queued again five times | Reopened, `awaiting` set to `fix`. | `task <id> reopened, <url> left the merge queue without merging` |
| Left the queue green while one of its own merge group runs is still running | Nothing changes; the pass tries again on the next tick. | `could not read the merge group runs of <url> for task <id>: merge group runs still running: <run urls>` |
| Left the queue green and the GitHub runs listing failed | Nothing changes; the pass tries again on the next tick. | `could not read the merge group runs of <url> for task <id>: <error>` |

A merge group run counts as the pull request's own when its branch is `gh-readonly-queue/<base>/pr-<number>-<sha>` for that pull request number and it was created at or after the second the pass last queued the pull request. Runs of other pull requests, and runs on any other branch, are ignored. The pass lists at most five pages of 100 `merge_group` runs; more than that counts as not listed. Each own run is judged by its conclusion:

| Own run conclusion | Judged |
|---|---|
| `success`, `skipped` or `neutral` | Clean. |
| `cancelled`, and every job listed with none concluded `failure`, `timed_out` or `startup_failure` | Clean. GitHub cancels a group's run when it rebuilds the group, for example after a removal or an enqueue ahead of it. |
| `cancelled`, with a job concluded `failure`, `timed_out` or `startup_failure` | Failed. The run was cancelled after a job of its own failed. |
| `cancelled`, and its jobs could not all be listed (at most five pages of 100) | Failed. |
| Any other conclusion, such as `failure`, `timed_out` or `startup_failure` | Failed. |

With no failure of its own, the same head is queued again rather than handed to another engineer. Each requeue adds one to the task's `requeues` count in its ready record; the sixth green exit of the same release reopens the task. A queue refusal while requeueing writes no comment and adds nothing to the count; the pass handles it like any other queue failure of the merge pass.

This path exists because removals with no failure of their own spent claims. On 18 October two Doctor tasks reached the claim cap only through queue removals: pull request 4418 left the queue twice, and pull request 4540 left it after both its merge group Tests runs were cancelled while its checks stayed green. Each removal reopened the task and spawned an engineer whose only work was to queue the same head again. Pull request [4616](https://github.com/the-cloud-clockwork/agentihooks/pull/4616) added the requeue; pull request [5466](https://github.com/the-cloud-clockwork/agentihooks/pull/5466) made a cancelled run with a failed job count as the pull request's own failure.

To read the own merge group runs the pass judged, list the runs created since it queued the pull request, keep the ones whose branch names the pull request number, then read a cancelled run's jobs:

```bash
gh api "repos/<owner>/<repo>/actions/runs?event=merge_group&created=>=<queued at, UTC>&per_page=100" \
  --jq '.workflow_runs[] | select(.head_branch | test("/pr-<number>-[0-9a-f]+$")) | [.id, .name, .conclusion, .html_url] | @tsv'
gh api "repos/<owner>/<repo>/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | [.name, .conclusion] | @tsv'
```

A removal reason of `failed_checks` on the pull request's timeline does not settle the question: GitHub gives that reason even when every own run was cancelled.

`agentihooks swarm <id> merge queue <url>` applies a stricter check before it queues a head by hand. It lists the own merge group runs created since the head commit's committer time, takes the newest group, and refuses when a finished run of that group failed by the judgment above:

```text
head <sha> failed its last merge group run (Tests https://github.com/<owner>/<repo>/actions/runs/<run id>); push a new commit before queueing again
```

When those runs cannot all be listed it refuses with `could not list every merge group run since head <sha> landed`. A head with no own merge group run passes. The merge pass's own requeue does not run this check; it judges only the runs since it last queued the pull request.

The check runs only when the pull request is outside the queue, after the staged compatibility check and the queue intent gate, and before the required checks reading; a refusal enqueues nothing. A group is the set of own runs that share one merge group commit (`head_sha`), and the newest group is the one holding the most recently created run:

| Own runs since the head commit | `merge queue` |
|---|---|
| None | Queues. |
| Newest group finished clean, an older group failed | Queues; only the newest group counts. |
| Newest group still running, an older group failed | Queues; a running run is not judged. |
| Newest group has one finished run that failed while another still runs | Refuses, naming the failed run. |
| Newest group has a finished run that failed: a conclusion other than `success`, `skipped`, `neutral` or `cancelled`, or a cancelled run with a failed job or jobs that could not all be listed | Refuses, naming that run. |
| Runs of another pull request failed | Queues; they are not own runs. |

To clear a refusal, read the named run's failed job, fix it with a new commit on the pull request branch, wait for the pull request checks and queue again. Runs created before the new head's committer time are not read, so a group run of the old head stops counting once a commit made after it lands. To see which runs the check reads, take the head's committer time and list the own runs created since then:

```bash
gh api "repos/<owner>/<repo>/commits/<head sha>" --jq '.commit.committer.date'
gh api "repos/<owner>/<repo>/actions/runs?event=merge_group&created=>=<committer date>&per_page=100&page=1" \
  --jq '.workflow_runs[] | select(.head_branch | test("^gh-readonly-queue/.+/pr-<number>-[0-9a-f]+$")) | [.created_at, .head_sha, .name, .conclusion, .html_url] | @tsv'
```

Raise `page` until the pages cover the listing's `total_count`. The check reads at most five pages of 100 runs and refuses when more exist.

A red exit skips that read because the failure is already on the pull request's own checks. The reopen comment reads `Reopened by the swarm: its pull request <url> left the merge queue without merging. The next engineer continues it from the handoff its engineer left.` The next engineer fixes the failing check with a new commit, waits for the pull request checks and queues it with `agentihooks swarm <id> merge queue <url>`.

To see why a released task reopened or was queued again, read the swarm's comment on the task in the ledger page, then the pull request's checks and its queue state:

```bash
gh pr checks <url>
agentihooks swarm <id> merge state <url>
```

`tests/swarm/test_ready.py` pins each row. `test_a_pull_request_that_leaves_the_queue_red_reopens_without_a_requeue` queues a pull request, lets it leave the queue red and asserts the reopen line, that no merge group run was read and that the pull request was queued only once. It was added by pull request [4733](https://github.com/the-cloud-clockwork/agentihooks/pull/4733) after the green exit test moved to the requeue path and the dev promotion [coverage ratchet](../reference/delivery-tiers.md#coverage-grading) reported the red exit reopen as a line no test ran any more ([red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39218945744)). The production code did not change.

#### Unmergeable entries

Each tick the merge pass reads every task in `pr` state with a pull request, including tasks whose engineer has not yet run `swarm ready`. A pull request is unmergeable when it reads open and either GitHub reports `mergeable: CONFLICTING` (cause `has a merge conflict`) or its merge queue entry reads `UNMERGEABLE` (cause `is marked unmergeable by GitHub`). GitHub can mark an entry `UNMERGEABLE` for a moment while the head still merges cleanly, so the pass separates a real conflict from that transient state:

1. **A live owner fixes it.** When an agent of the task is still running, or not yet finished, the pass does nothing else and sends each such agent one inbox item: `Your pull request <url> <cause>. Restack it onto dev and publish the fix; keep your claim.` The item is sent once per agent execution, head and cause.
2. **A fresh read confirms it.** The pass reads the pull request again without the tick's snapshot. If that read fails or no longer shows a cause, the queue is left alone.
3. **The entry leaves the queue.** When the fresh read still shows the pull request queued, the pass dequeues it. A failed dequeue writes `could not dequeue <url> for task <id>: <error>` and nothing else changes. A dequeue that GitHub still reports as queued or merged writes `dequeue of <url> for task <id> awaits confirmation`, and the next tick judges again.
4. **A transient state is held for a requeue.** For a task released by `swarm ready` whose fresh read is not `CONFLICTING`, the task keeps its claim. Its ready record switches to a `recover` wait on the head (the fresh head, or the head saved at `swarm ready` when GitHub returns an empty one), with the next attempt due after 2 to the power of `recoveries` minutes, one minute on a first episode. The task gets the comment `The swarm took <url> out of the merge queue: GitHub marked it unmergeable without a conflict. It queues the unchanged head again once it reads mergeable and green, so the task keeps its claim.` The action line is `dequeued <url> for task <id>: unmergeable without a conflict; the unchanged head is queued again once it reads mergeable and green`.
5. **Anything else is a repair.** A real conflict, or a task that never ran `swarm ready`, reopens with `awaiting` set to `fix` and the comment `Reopened by the swarm: its pull request <url> <cause>. ...`. The action line is `task <id> reopened, <url> <cause>`.

When the `recover` attempt falls due, the pass reads the pull request again and decides:

| Fresh read | Outcome | Tick action line |
|---|---|---|
| Not yet due, or the read failed | Nothing changes. | none |
| A head other than the saved one | Reopened for repair. | `task <id> reopened, <url> changed its head after leaving the merge queue` |
| `CONFLICTING` | Reopened for repair. | `task <id> reopened, <url> has a merge conflict` |
| A red check | Reopened for repair. | `task <id> reopened, <url> has red checks` |
| Still unmergeable, or checks not all resolved green | The attempt counts; the next one is due later. | `<url> for task <id> is not yet mergeable and green; it retries later` |
| Mergeable and green on the same head | Queued again with the comment `The swarm queued <url> again: its unmergeable state cleared on the unchanged green head.` The record returns to the merge wait described above. | `queued <url> for task <id>` |
| Mergeable and green, but the queue call fails | A `merge` ledger alert `The swarm could not queue <url> again for task <id> after a transient unmergeable state: <error>`; the attempt counts. | `could not requeue <url> for task <id>: <error>` |

The backoff doubles from one minute: attempts fall due 1, 2, 4, 8 and 16 minutes apart, so within a first unmergeable episode the fresh reads come at about 1, 3, 7, 15 and 31 minutes after the dequeue, each on the first tick past its due time. The attempt count is kept in the record's `recoveries` field and lasts as long as the ready record, so it counts across episodes of one release: each attempt, failed or successful, adds one, and a later episode starts its backoff from that count. A reopen deletes the record, and the next `swarm ready` starts the count at zero. When an attempt would take the count to five (`QUEUE_TRIES`), or a new episode starts with five successful requeues already counted, the pass raises the `merge` alert `The swarm gave up queueing <url> again for task <id>: it stayed unmergeable or not green; reopened.` and reopens the task with `awaiting` set to `fix` and the cause `stayed unmergeable after leaving the merge queue`. The `recoveries` count is separate from the `requeues` count of green queue exits.

The `recover` wait lives in the swarm's ready record in Redis, and its due time is an absolute timestamp, so a restarted timer, or a tick from a new process, continues the same backoff. While it holds, the [stall watchdog](#stall-watchdog) treats the task as waiting and does not reopen it as dropped from the queue. A reopen for any cause above still releases the task only when no owner of it is live.

Every dequeue and requeue the pass sends writes a [queue journal](../reference/delivery-tiers.md#the-queue-journal) record that carries `swarm`, `task`, `timer` (the tick process ID) and `by: "merge watcher"`. To see where a held task stands, read its ready record, the pass's queue records for its pull request, and its swarm comments and alerts on the ledger page:

```bash
agentihooks swarm-key "agentihooks:swarm:<id>:ready" "<task id>" | jq '{url, head, on, retry_at, recoveries, requeues}'
jq -c --arg pull "<url>" 'select(.by == "merge watcher" and .pull == $pull) | {at, action, task, timer, expected_head, errors}' \
  ~/.agentihooks/merge-queue-events.jsonl
```

A swarm with `AGENTIHOOKS_SWARM_KEY_PREFIX` set uses that prefix in place of `agentihooks` in the key. `retry_at` is in milliseconds since the epoch.

This path was added by pull request [5049](https://github.com/the-cloud-clockwork/agentihooks/pull/5049) ([issue 4821](https://github.com/the-cloud-clockwork/agentihooks/issues/4821)). Before it, the pass dequeued a pull request whose tick snapshot read `UNMERGEABLE`, reopened its task for repair, never queued it again and wrote no journal record. Pull request 4704 left the queue that way at 09:52 UTC on 19 October, was queued again by hand at 10:29 and merged unchanged at 10:53. Pull request [5137](https://github.com/the-cloud-clockwork/agentihooks/pull/5137) added the fallback to the saved head when GitHub returns an empty head.

The source task counted, from both swarm ledgers, the reopens whose cause was `is marked unmergeable by GitHub` and how many of those pull requests merged later with no commit after the reopen:

| Window (UTC) | Unmergeable reopens | Merged later unchanged, never requeued |
|---|---|---|
| 19 October, before the fix | 14 | 6 (4704, 4680, 4838, 4864, 4819, 4835) |
| 21 October, after the fix | 0 | 0 |

From the merge of pull request 5049 to 23 October, the ledgers hold six `its unmergeable state cleared on the unchanged green head` requeue comments and no give up comment, and neither ledger holds a `requeue` alert.

`tests/swarm/test_ready.py` pins the main steps: `test_a_stale_unmergeable_snapshot_is_not_dequeued_when_a_fresh_read_clears_it`, `test_a_watcher_recovery_requeue_hands_the_queue_its_journal`, `test_a_transient_unmergeable_head_is_requeued_unchanged_after_a_timer_restart`, `test_a_transient_unmergeable_head_waits_with_a_bounded_backoff_then_reopens`, `test_a_failed_requeue_raises_a_ledger_alert`, `test_a_head_that_turns_unmergeable_after_every_requeue_reopens_after_bounded_recoveries` and `test_an_unmergeable_entry_on_a_task_outside_the_merge_pass_reopens_with_its_cause`. `test_a_transient_unmergeable_requeue_backoff_holds_the_dropped_queue_reopen` in `tests/swarm/test_stall_watch.py` pins the stall watch hold.

| Symptom | Check |
|---|---|
| A green pull request left the queue and its task kept its claim | Expected during a `recover` wait; read `retry_at` and `recoveries` in the ready record. |
| A task reopened with `stayed unmergeable after leaving the merge queue` | Five attempts were spent across its episodes. Read the pull request's queue state with `agentihooks swarm <id> merge state <url>`; when it is mergeable and green, queue it with `agentihooks swarm <id> merge queue <url>`. |
| A `merge` alert names a queue error | Read the alert text and the matching journal record's `errors`; the pass retries at the next due time until the attempt count runs out. |
| A dequeue left no journal record | The record write failed on that machine; the tick process printed `merge queue record not written: <error>` on stderr. |

#### Held for the word of a seat

A merge that may only start in a chosen minute is held by a field on its task, not by words in its description. Set it when filing with `agentihooks api task add ... --merge-hold slave@<id>`, or later with `agentihooks api task set <task> merge_hold=slave@<id>`. The value is a seat, never an agent name.

While the hold stands:

- the merge pass queues nothing for the task and writes one [hold line](#merge-pass-hold-lines) that names the seat;
- `merge queue` and `merge priority` refuse with one line that names the seat, for a master too;
- `swarm ready` still hands the review over, also while the pull request is a draft;
- the merge pass takes the pull request out of the merge queue and puts it back into draft when something else queued it or marked it ready, in state `claimed` and `pr`;
- red checks and merge conflicts reopen the task as they do without a hold.

`agentihooks swarm <id> merge release <url>` ends it. Add `--earliest 2027-01-02T14:54:00Z --latest 2027-01-02T15:03:00Z` to restrict the release to an inclusive UTC window. Both bounds are required together, with `Z` or `+00:00`, and earliest cannot follow latest. The command keeps them in the release record. Queue and priority commands and the automatic merge pass refuse admission before or after the window, naming both bounds. When the task awaits its merge, the merge pass marks the draft ready for review and queues it once its checks are green and the window allows it. GitHub controls execution after queue admission. A release without a window keeps its existing behavior, including the operator release. The ledger refuses any other write that clears or moves a standing hold. A task without the field merges as before.

#### Merge pass hold lines

Each time the merge pass leaves a task as it is for one tick, it writes one line to stderr naming the swarm, the task, its pull request and the reason:

```text
<swarm>: merge pass holds task <task id> <pull request url>: <reason>
```

For example:

```text
example: merge pass holds task t31 https://github.com/o/r/pull/812: its required checks have not all finished
```

A hold line changes nothing. The task stays as it was, and the next tick judges it again, so a wait that lasts several ticks writes the same line once per tick. The merge pass runs as the tick step `merge pass` in every pass: its declared 60 second interval is not above one cron minute, so it never rests (see the [tick step catalogue](../reference/tick-step-catalogue.md)). Nothing reads the line back; it is there so an operator or an agent can see why a released pull request has not moved.

The reasons, in the order of the pass stages that write them: the pull request read, a merged split task, a dependency wait, an unmergeable pull request, a hold for the word of a seat or for its release window, a `recover` wait, a checks wait, a merge wait, and the release a reopen or proof release performs:

| Reason | Written when | What to do |
|---|---|---|
| `GitHub did not answer a read of its pull request` | The tick's read of the pull request returned nothing. A checks wait also writes it when its fresh read returned nothing or carried no head, which happens when the newest commit in the reading is not the head. The unmergeable and `recover` paths write it when their fresh read fails. | Nothing when it clears on a later tick. On every tick, check that the tick process reaches GitHub and holds a working token; see [Signed GitHub calls in the merge pass](#signed-github-calls-in-the-merge-pass). |
| `the done gate refuses its split pull requests` | The pull request merged, but the task is split and the done gate refuses to close it. | See [Ready handoffs for split tasks](#ready-handoffs-for-split-tasks). |
| `it waits on its dependency <target>` | The engineer had a declared wait on another task or pull request when it ran `swarm ready`. The ready record keeps that wait, and the pass holds until the task ends or the pull request is no longer open. | Follow the named task or pull request. |
| `its owner was told to restack it: <cause>` | GitHub marks the pull request unmergeable while an agent of the task is still running. That agent gets the restack inbox item. | The owner restacks and publishes. |
| `its merge problem cleared on a fresh read` | The tick's snapshot read the pull request as unmergeable, and the fresh read shows no cause. | Nothing. The next tick judges the pull request as mergeable. |
| `it is held for the word of <seat>` | The task's `merge_hold` names a seat whose word its pull request waits for. The pass queues nothing and keeps the pull request in draft. See [Held for the word of a seat](#held-for-the-word-of-a-seat). | That seat, a master or the operator runs `agentihooks swarm <id> merge release <url>`. |
| `it is held for the UTC window <earliest> to <latest>` | The seat released the pull request with `--earliest` and `--latest`, and the pass runs before or after that window. The pass queues nothing. See [Held for the word of a seat](#held-for-the-word-of-a-seat). | Before the window, nothing: the pass queues the pull request once the window opens and its checks are green. After it, set `merge_hold` on the task again and release it with a later window. |
| `it queues again after its backoff` | A `recover` wait whose `retry_at` has not come yet. | Expected. Read `retry_at` and `recoveries` in the ready record, as [Unmergeable entries](#unmergeable-entries) shows. |
| `its head moved, so its checks are read again on the new head` | The head differs from the one the checks wait recorded, after a push or between the pass's two reads. The pass records the new head and holds for that tick. | Expected once per push. Only the new head's checks count from then on. |
| `its required checks have not all finished` | A checks wait: a required check on the head is still queued, pending, expected or running. | Expected while checks run. Read `gh pr checks <url>`. |
| `its <gate> never passed` | The checks resolved and no check failed, but the gate, for example `Gate — Required`, did not pass. A gate that ended skipped holds this way. | Read the gate job's run and rerun it when it was skipped or cancelled. |
| `GitHub does not read every required check green on its head` | Both reads resolved green, but the [branch rule confirmation](#when-a-checks-wait-ends) did not confirm the head. A check the base branch rules require has not reported or passed; the confirmation's own read of the pull request named another head after a push, carried no head because its newest commit was not the head, or returned nothing during a GitHub read backoff or on an answer it could not parse; or a GitHub call of the confirmation failed. The empty read and the failed call each write a line first, the `unread` lines below. | With an `unread` line before it that names an error, fix that error. One that names an empty read clears once the GitHub backoff or rate limit ends on a later tick. Without one, check whether the head moved with `gh api repos/<owner>/<repo>/pulls/<number> --jq .head.sha`; a new head is judged on the next tick. A backoff clears on a later tick. When the hold stays, compare the required checks with `gh pr checks <url>` as [Troubleshooting a checks wait](#troubleshooting-a-checks-wait) shows. |
| `GitHub did not answer a read of the merge queue` | The swarm's `merge-groups` limit is above 0 and the pass was about to queue or requeue a green pull request, but its one read of the dev merge queue this pass returned nothing. The ready record keeps its green stall timer, so a hold that lasts 20 minutes reopens the task as stalled. | Nothing when it clears on a later tick. Otherwise check that the tick process reaches GitHub and holds a working token. |
| `the merge queue holds <n> entries building or waiting and this swarm allows <limit>` | The pass was about to queue or requeue a green pull request while the dev merge queue held `merge-groups` or more entries building or waiting to build, the pull requests this pass queued included. The task gets one notice per hold and its green stall timer restarts, so the hold never reopens it. | Expected while the queue is full: the pass queues it once an entry leaves the queue. Change the limit with `agentihooks swarm <id> set merge-groups=N`; `0` turns it off. |
| `it waits in the merge queue` | The pass queued the pull request and the merge wait has no outcome yet. The pull request is still in the queue; or its second read, made when it reads outside the queue, returned nothing; or that read shows checks not all resolved; or the pass queued it less than five minutes ago and has never seen it inside the queue. See [Ready merge pass queue exits](#ready-merge-pass-queue-exits). | Expected while queued. Read `agentihooks swarm <id> merge state <url>`; when it shows the pull request outside the queue on several ticks, check that the tick process reaches GitHub. |
| `a live agent still owns it` | The pass was going to reopen the task or release it to its proof, but an agent of the task is still running. | The reopen or release waits for that agent to end. When the refused reopen is the 20 minute green and unqueued reopen described below, the pass carries on with the same tick and can still queue the pull request. Read the task's claimant and its agents. |
| `the ledger or its ready record changed before the swarm could release it` | The pass's guarded release changed nothing. The ledger task no longer matched what the pass read, for example after a new claim, or the ready record changed under it. | Read the task on the ledger. A new claimant owns the work from then on. |

Not all of these lines come from released tasks. The pass also reads every task in `pr` state that has a pull request for an unmergeable state. A task that never ran `swarm ready` can therefore write the restack, cleared, unread, owner and release lines too.

When a GitHub call of the branch rule confirmation fails, `waits.required_green` writes the GitHub error on stderr before it returns not green:

```text
required checks of <pull request url> unread: <error>
```

When the confirmation's read of the pull request returns nothing, during a GitHub read backoff or rate limit or on an answer it could not parse, it writes this line before it returns not green:

```text
required checks of <pull request url> unread: empty pull request read; GitHub backoff or rate limiting may be active
```

Each line comes from every caller of the confirmation, including `wait --on checks`. Before pull request [11992](https://github.com/the-cloud-clockwork/agentihooks/pull/11992), the confirmation swallowed this error and the merge pass returned no line, so a held task left no trace.

A released pull request that stays green, resolved, out of draft and out of the queue while the pass cannot queue it does not wait forever. After 20 minutes, not counting outage time, the task reopens with the action line `task <id> reopened, <url> stayed green and unqueued for <minutes> minutes while the merge pass could not queue it`. While an agent of the task is still running, the reopen is refused with `a live agent still owns it`, and the pass carries on with the same tick: when the checks wait then ends green, the pass still queues the pull request that tick. The hold lines written before it show why the pass could not queue it.

In the swarm controller, the hold lines and the pass's action lines go to the same container log. Action lines go to stdout as `<swarm>: <action>`, for example `example: queued https://github.com/o/r/pull/812 for task t31`. The controller deployment's first container is `jump`, so name the `controller` container when reading its log:

```bash
kubectl -n agentihooks-swarm logs deploy/agentihooks-swarm-controller -c controller --since=1h \
  | grep -E 'merge pass holds|required checks of|: queued https'
```

To count the holds of the last day for each task and reason:

```bash
kubectl -n agentihooks-swarm logs deploy/agentihooks-swarm-controller -c controller --since=24h \
  | grep ' merge pass holds task ' \
  | sed -E 's/^.*: merge pass holds task ([^ ]+) [^ ]+: /\1\t/' \
  | sort | uniq -c | sort -rn
```

When more than one controller pod is running, `deploy/` picks one of them. Read each pod by name from `kubectl -n agentihooks-swarm get pods` when the line you expect is missing. A tick run by the `agentihooks-swarm.service` user unit writes the same lines to its journal; read them with `TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now`.

| Symptom | Check and action |
|---|---|
| A released green pull request is never queued, and each tick writes `GitHub does not read every required check green on its head` after `required checks of <url> unread: To get started with GitHub CLI, please run:  gh auth login` | The merge queue's gh calls ran without the signed token. See [Signed GitHub calls in the merge pass](#signed-github-calls-in-the-merge-pass). |
| The same reason with no `unread` line before it | The head moved between the reads, or a check the base branch rules require has not reported or passed on the head. Read the head with `gh api repos/<owner>/<repo>/pulls/<number> --jq .head.sha`, then compare the rules with `gh pr checks <url>`. |
| The same reason after `required checks of <url> unread: empty pull request read; GitHub backoff or rate limiting may be active` | The confirmation's read of the pull request returned nothing while GitHub reads were backing off or rate limited, or on an answer it could not parse. A backoff clears on a later tick; when the line outlasts it, check that the tick process reaches GitHub. |
| A released task stops writing hold lines and is never queued | Look for `task <id> left the merge pass` in the log. The pass writes it and clears `awaiting` when the task's state is no longer `pr`, or its ready record is missing or names an agent other than the claimant, and the pass no longer holds the task. Read the task's `state`, `awaiting` and claimant on the ledger. |
| `a live agent still owns it` on every tick | An agent of the task is still running. Read the task's claimant and its agents; the pass reopens or releases the task once that agent ends. |
| A task reopened with `stayed green and unqueued for <minutes> minutes` | Read the hold lines of the ticks before the reopen for the reason the pass could not queue it, then queue the head with `agentihooks swarm <id> merge queue <url>` once that reason is fixed. |

`tests/swarm/test_ready.py` pins a line for every reason: `test_a_released_checks_wait_logs_why_it_holds`, `test_a_checks_wait_names_the_hold_of_its_fresh_read_over_a_green_snapshot`, `test_a_green_head_github_does_not_read_green_logs_its_hold`, `test_a_moved_head_logs_that_its_checks_are_read_again`, `test_an_unread_pull_request_logs_its_hold`, `test_a_queued_pull_request_logs_that_it_waits_in_the_queue`, `test_a_dependency_wait_logs_its_target`, `test_a_recovery_wait_logs_why_it_holds`, `test_an_unmergeable_pull_request_with_a_working_owner_logs_the_restack`, `test_an_unmergeable_pull_request_without_an_owner_logs_why_it_holds`, `test_a_red_pull_request_a_live_agent_owns_logs_its_hold`, `test_a_red_pull_request_whose_ready_record_moved_logs_its_hold`, `test_a_red_pull_request_whose_reopen_the_ledger_refuses_logs_its_hold` and `test_a_merged_split_pull_request_the_done_gate_refuses_logs_its_hold`. `tests/swarm/test_waits.py::test_required_green_logs_the_github_error_it_holds_on` pins the `unread` line. The feature map entry `merge-pass-hold-reasons` lists them all.

#### Signed GitHub calls in the merge pass

The merge pass reads required checks and queues pull requests through the merge queue client in `scripts.swarm.merge_queue`. That client hands its GraphQL and REST calls to the GitHub adapter in `scripts.swarm.github_reads`. Whether a call is signed depends on the process:

| Process environment | How gh runs |
|---|---|
| `HIVE_GITHUB_AUTH_MODE=app` and `GITHUB_APP_PRIVATE_KEY` set, as in the swarm controller | The adapter signs the call in the process. It mints an installation token, switches the command to the gh client at `/usr/bin/gh`, and passes the token in the call's `env` option as `GH_TOKEN`. When the process cannot mint a token, or a read finds the token's remaining budget below the shared read reserve (`AGENTIHOOKS_GITHUB_READ_RESERVE`), the call keeps the plain `gh` command and its options, and goes to the gh wrapper. |
| Anything else, such as a workstation | The call keeps its plain `gh` command and the machine's own gh login. |

`merge_queue._port` builds the gh runner the adapter calls. It forwards the caller's `env` option to the runner whenever the adapter sets one, so a signed call runs gh with the token.

Before pull request [11992](https://github.com/the-cloud-clockwork/agentihooks/pull/11992), the runner forwarded only the timeout. In the controller, every merge queue read and queue call then ran the bare gh client with no token and failed with `gh auth login`. The branch rule confirmation swallowed that error, the checks wait never ended green, and the merge pass saved the ready record and wrote nothing, every tick. On 18 November three pull requests released through `swarm ready` while their checks ran sat green and unqueued until a master queued them by hand. A replay of the same code on a workstation queued each at once: a workstation holds no App key, so its calls kept plain gh and its login. A read-only probe in the controller's environment, against pull request 11927, showed the failure and the fix side by side:

```text
A required_view raised SwarmError To get started with GitHub CLI, please run:  gh auth login
A runner saw [('/usr/bin/gh', False)]
B _signed command /usr/bin/gh env passed: True
C required_view with env forwarded ok c05815b3c4 resolved True red False
```

Three guards keep it fixed:

| Guard | What it holds |
|---|---|
| `tests/swarm/test_merge_queue.py::test_a_merge_queue_call_in_a_process_holding_the_app_key_runs_gh_with_its_signed_token` | Two cases, `graph` and `rest`. With the App key environment set, the runner is called with `/usr/bin/gh` and the signed `env`, next to the text output and the 20 second timeout. |
| Feature map entry `merge-queue-signed-token` | Origin `regression`. Its seam is `merge_queue._port` through `merge_queue.graphql` and `merge_queue.rest`, and it names the test above and the Semgrep rule below. |
| Semgrep incident rule `gh-runner-drops-signed-env` in `.semgrep-incidents/` | Refuses a gh runner, defined as `def <name>(argv, **options)` under `scripts/` or `hooks/`, that calls the caller's runner with a `timeout` but neither `env=` nor a spread of options. Its fixture `.semgrep-incidents/gh-runner-drops-signed-env.py` holds one refused runner and two accepted forms. |

The accepted form forwards `env` only when the adapter set it:

```python
signed = {"env": options["env"]} if "env" in options else {}
done = run(argv, capture_output=True, text=True, timeout=round(options["timeout"]), **signed)
```

The Semgrep workflow's step `Outage rules fire on their planted faults and pass their clean cases` runs `semgrep --test` over the incident rules and their fixtures. The new tests failed first on the tests only commit `31ced793a1`, in Tests run [44279662914](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/44279662914). The fix merged as `1aa8d666aa`. Release 2.17.1041, which the controller ran on 19 November, carries it, and that day the log of a controller pod running it held the hold line `rig-grade-swarm: merge pass holds task doc-b139f26a200d33df https://github.com/the-cloud-clockwork/agentihooks/pull/12223: it waits in the merge queue`.

To check that a running controller carries the fix, read its image tag and look for the rule file in that release's tree:

```bash
kubectl -n agentihooks-swarm get deploy agentihooks-swarm-controller \
  -o jsonpath='{range .spec.template.spec.containers[*]}{.name} {.image}{"\n"}{end}'
gh api "repos/the-cloud-clockwork/agentihooks/contents/.semgrep-incidents/gh-runner-drops-signed-env.yml?ref=v<version>" --jq .path
```

A path in the answer means the release carries the fix. A 404 means the controller runs an older release; roll it forward.

### When a checks wait ends

A wait on a pull request's checks ends green only when every required check on the pull request's latest commit has passed. A queued, pending or cancelled required check holds the wait, and a result read from an older commit never ends it. The same judgment runs for `wait --on checks <pull request url>` and for the checks stage of the [`ready` merge pass](#ready-merge-pass-queue-exits). `swarm merge queue` applies only the head match and the branch rule confirmation of step 6.

```bash
agentihooks swarm <id> wait --on checks https://github.com/<owner>/<repo>/pull/<number>
# later, as the tick action line:
#   ended the wait of <agent>: checks on <url>, now green
# and in the agent's inbox:
#   Your wait on checks on <url>, now green has ended. Pick task <id> back up: agentihooks swarm <id> done, block, or wait on the next thing.
```

Each tick judges the wait in this order. A step that does not end it holds the wait until the next tick. A checked wait declared without MINUTES lasts 12 hours, with MINUTES it lasts MINUTES; at expiry it lapses without an inbox item.

1. **Read.** The tick reads the pull request through its per tick view. No answer from GitHub holds the wait. A pull request that is no longer open ends it with `pull request <url>, now merged` or `now closed`.
2. **Bind to the head.** The reading must come from the pull request's head commit (`headRefOid`). When the newest commit in the reading is another commit, the reading carries no head and holds the wait, so checks of an older commit cannot end it.
3. **Follow pushes.** The wait records the head it judges. When the head differs from the recorded one, for example after a push, it records the new head and holds for that tick. Results of the previous head never count.
4. **Resolve.** On a repository whose workflows declare the `Gate — Required` job, the checks are resolved when a required check is red, or when nothing is still running, the gate passed and every required check concluded `SUCCESS`, `SKIPPED` or `NEUTRAL`. A required check that is queued, `PENDING`, `EXPECTED` but not yet reported, or `CANCELLED` holds the wait even after the gate passed; a required workflow run that has not completed counts as running. A gate that ended skipped with nothing red holds it too. Only the newest run of each workflow counts, so a superseded run neither holds nor ends the wait. On a repository without the gate, the required checks, or every check when none is marked required, resolve once nothing runs and either one ended `FAILURE`, `ERROR`, `STARTUP_FAILURE` or `ACTION_REQUIRED`, or all passed with at least one `SUCCESS`; a timed out check alone does not resolve them there.
5. **Read again.** The tick reads the pull request a second time without the per tick cache and repeats steps 2 to 4 on that reading. When the head moved between the two readings, it records the new head and holds.
6. **Confirm green.** A green outcome is confirmed against the base branch's rules: the required status checks of its branch protection and its repository rulesets, read with the pull request's checks on the same head. The wait ends green only when that reading names the same head, every check the rules require has reported, and every one of them passed or was neutral. A check run from an app other than the one a rule names does not count for that rule. When neither names a required check and the repository declares the `Gate — Required` job, this reading grades that gate as step 4 does. A GitHub error during this read holds the wait. A red outcome ends without this confirmation.

The ending outcome is one line, used in the tick action line and the inbox notice:

| Outcome | Text |
|---|---|
| Every required check passed on the head and the branch rules confirm it | `checks on <url>, now green` |
| A required check failed | `checks on <url>, now red; failed: <check names>`, naming every failing check on the head, required or not |
| A check failed and the gate ended skipped | `checks on <url>, now red; failed: <check names>; Gate — Required never passed` |
| The pull request merged or closed | `pull request <url>, now merged` or `pull request <url>, now closed` |

A push of the agent, to any repository, makes the tick set a checks wait on the task's pull request. A live checks wait the agent set itself, on a pull request or an Actions run, stays instead and ends only with the link it was set with, whether the push came before or after it. The claim stop gate grades the task's pull request again once that wait ended. For a draft it sets none when a fresh read, a minute or more after the push, shows the head and outcome of the agent's last ended checks wait, so a held draft wakes its agent once and a wait the agent declared stays. A new head, another outcome or a pull request that is no draft gets the wait again. The tick keeps the last head and outcome for a day. `tests/swarm/test_pr_wait.py` pins this under the feature map entry `swarm-push-wait`.

`swarm merge queue <url>` applies the same branch rule reading before it queues and refuses with `required checks on the current pull request head must pass before queueing`, followed by `; failed: <check names>` when any failed. When it grades the repository's own gate it refuses with `the repository's own gate Gate — Required must be green on the current pull request head before merging; <why>` instead; the merge pass keeps the task on that refusal and tries again on a later tick, and a red gate reopens the task through the checks stage. The `ready` merge pass queues a pull request only after its checks end green this way.

##### When a wait on Actions runs ends

Start every proof run you need, then declare one wait over all of them, `--on checks` once per run:

```bash
agentihooks swarm <id> wait --on checks https://github.com/<owner>/<repo>/actions/runs/<first> \
  --on checks https://github.com/<owner>/<repo>/actions/runs/<second>
```

- **What it waits on.** The stored wait holds one run as `target` and the others as `next`. When the target finishes, its outcome is kept under `finished` and the wait moves to the next run in the same pass. It ends once every run has finished, green or red, with one inbox item naming each outcome. A run named twice counts once. Any second target that is not a checks wait on an Actions run is refused with `one wait covers several targets only when each is a checks wait on an Actions run`.
- **What ends it.** GitHub's own completed check suite event of the run. The [webhook receiver](../reference/ci-lab.md#lab-head-intake) publishes each completed GitHub Actions suite to every swarm the hub has seen a task event of, whether or not it names a pull request, and the hub's `wait-ends-checks` reactor ends the wait whose stored suite id it names. The hub drops the cached running read of the run first. While GitHub still reports the run going, the event is asked for again until it is two minutes old. The hub finds the waits an event names in one batched read of the waits of all live agents. Each completed suite leaves one hub log line, `hub: finished suite <id>: <n> waits held, <n> ended, <s> s old`.
- **What ends it early.** A red test selection. On a Tests run started by hand on a branch other than `dev`, the timed pass also reads the run's jobs, at most once a minute. Once `select` failed, the wait on that run ends with `checks on <url>, now red; its test selection failed while other jobs still run: <reason>`. The other jobs finish and show their results in the run.
- **What the wait is matched by.** The suite id of the run it waits on now, which `swarm wait` reads from GitHub and stores as it declares the wait. A wait over several runs moves past each run that has already finished as it is declared, keeping its outcome, so the stored id is that of a run still going. When GitHub cannot be read then, the timed pass stores the id the first time it reads the run; each later run's id is stored when the wait moves to it.
- **What still needs the timed pass.** The pass ends every wait whose event never came.

`tests/hub/test_wait_ends.py` and `tests/swarm/test_run_wait.py` pin this under the feature map entries `run-wait-ends-on-suite-event`, `run-wait-suite-from-declaration`, `run-wait-several-runs`, `run-wait-declared-past-finished-runs` and `run-wait-ends-with-red-selection`.

#### Troubleshooting a checks wait

| Symptom | Cause and action |
|---|---|
| The wait holds although the gate shows green | A required check is still queued, pending, expected or was cancelled. Read `gh pr checks <url>`. Rerun a cancelled required check; the wait ends on the tick after it passes. |
| The wait holds one tick longer after a push | The head moved, so the wait recorded the new head and holds for that tick. It judges only the new head's checks from then on. |
| Every check on the pull request passed, yet the wait never ends green | The branch rules require a check the head never reports, or one reported by a different app. Compare the required contexts in the rulesets (`gh api repos/<owner>/<repo>/rules/branches/<base>`) and in classic branch protection (`gh api repos/<owner>/<repo>/branches/<base>/protection`) with the check names in `gh pr checks <url>`. The wait lapses at its expiry when nothing changes. |
| The wait holds while GitHub is unreachable | Every read that fails holds the wait; the tick tries again each pass. |

`tests/swarm/test_waits.py` pins the rule: `test_a_queued_required_check_holds_the_wait_after_the_gate_passed` holds the wait for a queued, pending, expected and cancelled required check beside a passed gate; `test_a_result_read_from_an_older_commit_never_ends_the_wait` holds it for a reading whose newest commit is not the head; `test_a_green_wait_holds_until_the_branch_rules_confirm_every_required_check` and `test_a_red_wait_ends_without_asking_the_branch_rules` cover the confirmation. `tests/swarm/test_ready.py::test_the_merge_pass_queues_only_once_a_fresh_read_confirms_green` covers the merge pass. The behavior was delivered in [pull request 4114](https://github.com/the-cloud-clockwork/agentihooks/pull/4114); its tests failed first in [run 39043964843](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39043964843).

### Stop gates and a declared wait

Two Stop gates run when an eng or ci agent holding a claimed task ends its turn. The `claim-stop` gate refuses the stop while the task owes work: a merged pull request not yet closed with `done`, failed checks with nothing pushed, a green pull request not merged, or a claim with no pull request and no wait. For an `ops` or `tune` task with none, the refusal also names the close: the command and output, and `--commit` for work landed on `dev`. The `push-stop` gate pushes the task branch, tells the agent in one line the commit it pushed and the second its next push may go, and refuses the stop over uncommitted changes, a push origin refused, or pushed work with no pull request and no ledger line since the push. It dates the push of each repository from the newest push in the reflog of that clone, never from a fetch, so a push the tick has not marked yet already asks for a line and a mark the tick writes later asks for no second one. The reflog holds whole seconds, so a line counts from the mark where the mark falls in the second of the push, else from the next second. The progress mark alone decides where the clone has recorded no push, and an outcome of another kind recorded after the push lets the stop through. Each gate's mode is set with `agentihooks swarm <id> set claim-stop-gate=...` or `push-stop-gate=...`, as the gate table under [Commands](#commands) lists.

An expert has one Stop gate of its own. The `expert-stop` gate refuses the end of an expert's turn while its lineage runs: an expert works its mission to the end. The turn ends once the lineage ended, on a mission proof or by its starter's order, once the expert handed its seat off, and while a declared wait holds (`agentihooks swarm <id> wait <minutes> --reason "<what>"`). Its mode is set with `agentihooks swarm <id> set expert-stop-gate=...` and it ships at `deny`.

A live checked wait changes what each gate grades. Declare it before the turn ends:

```bash
# a prerequisite pull request this task depends on
agentihooks swarm <id> wait --on checks https://github.com/<owner>/<repo>/pull/<other>
# a workflow run, such as a dispatched proof run
agentihooks swarm <id> wait --on checks https://github.com/<owner>/<repo>/actions/runs/<run id>
# the merge of a queued pull request
agentihooks swarm <id> wait --on merge https://github.com/<owner>/<repo>/pull/<number>
```

#### Which pull request the claim stop gate grades

| Live wait | What the gate grades | The stop passes when |
|---|---|---|
| None, or a wait on `reply` or `task` | The task's recorded pull request, as before | The task owes nothing, or a `task` wait's dependency is still open |
| `checks` on the task's own pull request | The task's own pull request | Its checks still run or it is green; failed checks refuse |
| `checks` on another pull request | That pull request only | It is pending, green, merged, closed or unreadable. Only failed checks on that pull request while it is open, with the required gate not passed, refuse the stop |
| `checks` on one or several Actions runs | Nothing | Always; the wait ends on the conclusion of every run |
| Any `checks` wait while the task's own pull request has merged | The task's own pull request | For a code or ci task, never until it closes: `your pull request <url> merged: close the task now with agentihooks swarm <id> done --pr <url>`. An ops, tune, troubleshoot or research task, which closes on its proof contract, passes while a wait on another target holds |

A wait is live until its `until` time passes; a lapsed wait counts as no wait. A refusal for a named pull request names that pull request and its failed checks, not the task's own:

```text
checks failed on https://github.com/<owner>/<repo>/pull/<other>: tests (1), lint. Fix them and push, or block with agentihooks swarm <id> block "<why>" (stop block 1 of 2; the next one blocks the task)
```

The streak counts refusals for a named target the same way as any other: the third refusal in a row blocks the task. A stop that passes on a named target keeps the declared wait as it was. The gate replaces the wait with a 12 hour checks wait on the task's own pull request only when it grades that pull request, finds its checks running and no `reply`, `task` or run wait holds.

Before this rule the gate always graded the task's recorded pull request. An agent that declared a checks wait on a prerequisite pull request was refused with the old failures of an earlier pull request on the same task. Four `claim-stop` denies on 20 October graded a pull request other than the declared wait target.

#### A merge wait and the push stop gate

The `push-stop` gate lets the stop through, without a refusal, while a live `merge` wait names a pull request still open and no worktree of the agent holds uncommitted changes. A push in that state would drop the pull request from the merge queue, and refusing the stop would leave the agent between a push guard that forbids the push and a stop gate that demands it. The gate reads the named pull request each time. A merged, closed or unreadable pull request, or any uncommitted change, returns the normal refusal:

```text
You cannot leave uncommitted or unpushed changes. Commit them now. If the task is done, land it on dev as your opening prompt says. If not, update the task and record progress on the ledger.
```

A live `task` wait on another task not yet done holds the stop as before.

#### Troubleshooting stop refusals under a wait

| Symptom | Cause and action |
|---|---|
| `checks failed on <url>` names a pull request the agent is not waiting on | The wait lapsed, was declared on `reply` or `task`, or names the task's own pull request. Declare `wait --on checks <prerequisite url>` and stop again. |
| `checks failed on <url>` names the prerequisite pull request | Its checks failed while it is open. Fix it if the task owns it, or `block` naming the prerequisite. |
| `your pull request <url> merged: close the task now` under a checks wait on another pull request | The task's own pull request merged; a named target never defers `done`. Run `swarm done --pr <url>`. |
| The stop is refused with uncommitted changes during a merge wait | A merge wait holds only committed work. Commit and let the gate push, or dequeue first with `swarm merge dequeue <url>`. |
| The stop is refused after the queued pull request merged | The merge wait no longer holds an open pull request. Close the task with `done`. |

Recent `claim-stop` refusals and blocks, with the pull request each one names, are in the swarm gate log:

```bash
jq -c 'select(.gate == "claim-stop") | {at, kind, agent, task, reason}' ~/.agentihooks/swarm/<swarm>/gates/log.jsonl | tail -20
```

`tests/gates/test_claim_stop.py` pins the grading: `test_a_live_checks_wait_on_another_pull_request_grades_that_pull_request_only`, `test_a_live_checks_wait_on_a_run_lets_a_red_pull_request_stop`, `test_a_checks_wait_on_the_task_pull_request_keeps_grading_it` and `test_a_merged_task_pull_request_still_owes_done_while_a_checks_wait_names_another`. `tests/gates/test_push_stop.py` pins the merge wait: `test_a_live_merge_wait_on_an_open_pull_request_lets_a_refused_push_stop`, `test_a_merge_wait_on_a_pull_request_no_longer_open_still_refuses_the_stop` and `test_a_merge_wait_never_holds_uncommitted_changes`. The behavior was delivered in [pull request 5312](https://github.com/the-cloud-clockwork/agentihooks/pull/5312); its new tests failed first in [run 39466142797](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39466142797) and passed in [run 39466488932](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39466488932).

### Wait notice and end of turn

An eng or ci agent that sleeps or polls inside its turn without a declared wait reads to the health check as a stale claim, and on Codex it also keeps the turn open, so the tick's next prompt has no turn to start. Two pieces keep a worker's waits visible and short: a hook notice that tells an agent starting an undeclared wait to declare it, and a `next` field in the output of a checked `swarm wait` that tells the agent to finish its turn.

#### Who gets the notice

The notice fires only when all of these hold:

- the session carries `AGENTIHOOKS_SWARM`, `AGENTIHOOKS_SWARM_TASK` and `AGENTIHOOKS_AGENT_NAME`, so it is a swarm agent holding a task;
- the agent name is in the `eng` or `ci` lane; masters, planners and operator sessions never get it;
- the tool call counts as a wait (next table);
- no wait the agent declared with `agentihooks swarm <id> wait` still holds.

A failed lookup, such as Redis down, writes `swarm wait nudge failed` with the error to the hook log and adds nothing.

#### Which calls count as a wait

| Tool call | Counts when |
|---|---|
| `Bash` or `Monitor` command | A command in it starts with `sleep <arg>` (also after `do`, `then`, `else`, `nohup` or `timeout <n>`), runs an `until …; do` or `while …; do` loop, runs `gh run watch`, or runs `gh pr checks … --watch`. A command starts at the beginning of the text or after `;`, `&`, `\|`, `(`, `{` or a newline. |
| Native `sleep` or `wait` tool (Codex) | Always, whatever its arguments. |
| `write_stdin` (Codex) | It sends no characters: `chars` is empty or missing, which polls a running process. A call that types input, such as `"y\n"`, is not a wait. |
| Codex code mode `exec` program, arriving as a `Bash` command | The program text itself matches the shell rules above, or the `cmd` of any `exec_command({...})` call in it does. |

The reminder uses the polling guard's shared Bash reader to ignore quoted text and here documents that no program runs. Sleep loops passed to a shell or `ssh`, and waits inside command substitutions, still count. A command the Bash parser cannot read is judged whole.

For an `exec` program, each `exec_command({...})` field is read on its own and only double quoted strings are decoded, with JavaScript escapes translated one pair at a time (`\$`, `\v`, a backslash before a line break). A field that cannot be decoded, such as `"\uZZ"`, reads as unknown and is not matched; its sibling fields are still read. A `cmd` in single quotes or backticks is not read. So:

```javascript
// counts: the nested cmd sleeps
const r = await tools.exec_command({ cmd: "cd ~/x && sleep 300", workdir: "/w" });
// counts: the second call watches a run
await tools.exec_command({cmd:"ls"}); await tools.exec_command({cmd:"gh run watch 1"});
// does not count: the sleep is only text, and the exec call runs git status
text("sleep 55"); await tools.exec_command({cmd:"git status"});
// does not count: single quoted cmd
await tools.exec_command({cmd:'sleep 900'});
```

The one push gate's Codex working folder lookup reads the same `exec_command` fields. When any field of the latest `exec` program cannot be decoded, it finds no working folder and counts the session checkout, as it does for a program with no `workdir`.

#### When the notice arrives

| Harness | Hook event | What the agent sees |
|---|---|---|
| Claude Code, Copilot CLI | `PreToolUse` | The notice before the wait runs, once per waiting call. |
| Codex | `PostToolUse` | The notice when the wait call returns, in the same turn. Codex's pre tool event cannot carry context, so a notice sent there would be lost. |

The choice follows `can_inject_context("PreToolUse")` for the running harness: post tool delivery runs only where the pre tool event cannot carry context, so a Claude or Copilot agent never gets the notice twice. The notice is a `refocus` context block:

```text
=== SWARM WAIT ===
You hold task t42 and are starting a wait with no declared wait, which the health check reads as a stale claim. Declare it first: agentihooks swarm my-swarm wait --on checks <pr url> | reply <inbox item> | task <id> when the tick can end it, else agentihooks swarm my-swarm wait <minutes> --reason "<what you wait on>" (at most 60) and agentihooks swarm my-swarm progress --doing "<what>" --ends-when "<what>" at least every 30 minutes, because a bare wait alone still counts as quiet.
```

The notice is context only. It never refuses or delays the call, and no stop gate was added with it.

#### GitHub watch guard

Separately, the `gh run watch` or `gh pr checks --watch` of an eng, ci, expert or slave swarm agent, or of a sub agent of one, in a `Bash` or `Monitor` call is refused before it runs, task or not, because independent watches spend the shared GitHub hourly quota:

```text
Independent GitHub watches spend the shared GitHub hourly quota. Use agentihooks swarm my-swarm wait --on checks <pr url> or <run url>. The swarm tick resolves these waits centrally.
```

The guard reads the command's own words, so `gh -R owner/repo run watch 1` is refused as well.

Masters are not refused, because the wait command ends their turn while the operator may write.

##### Loops over check status

A `while` or `until` loop of the same agents that reads GitHub check status is refused, with the wait to declare instead:

```text
A loop over GitHub check status polls what the swarm already waits on. Run agentihooks swarm my-swarm wait --on checks <pr url> or <run url> and end the turn; the swarm ends the wait when the checks finish or turn red and tells you through the inbox. Single reads such as gh pr checks <pr> or gh run view <id> --log-failed stay allowed.
```

The same poll written as a counted `for` loop, as in `for i in $(seq 1 60); do gh run view 123 --json status; sleep 30; done`, is refused with the same text. A loop counts when it sleeps and repeats the same read, also around an inner loop over several runs. One pass over several runs, a loop with no `sleep`, a log read, and a single `gh run list` stay allowed. A pass counts as a pass when the read names the loop's own variable; a copy of it under another name is not followed.

A `while read` loop can be such a pass too, as in `gh api repos/o/r/actions/runs/123/jobs --jq '.jobs[].id' | while read id; do gh api repos/o/r/check-runs/$id/annotations; done`. It stays allowed when no loop of the command holds a `sleep`, a `gh` command in each loop around a check read names that loop's own item, every check read names an item, and no loop holds the same read twice. Two different reads of one item, such as its status and then its jobs, are one pass, as in a `for` loop. A `read` with a time limit, an `until` loop and a pass that an outer loop repeats stay refused.

The guard judges what the shell would run. Loop text inside a quoted argument or a here document of a command that does not run it, such as a message reply or a page written to a file, is allowed. The text counts as a loop when a shell gets it: through `bash -c`, `sh`, `eval`, `ssh` or a program that runs its text, such as `trap`, `watch` or `tmux`, through a pipe or a here document into one of them, through a variable or a file that a shell of the same command names, or inside a command substitution. A command the bash parser cannot read is judged whole.

The refusal also covers a check read inside quotes with a parenthesis in it, as in `[ "$(gh run view 123 --json status --jq '(.status)')" = completed ]`, in every one of these loops, a `while` or `until` loop with an inner `for` loop over several runs in its condition, and a counted loop with a `sleep` that lists runs, through `gh run list` or the runs of a workflow in `gh api`. A loop that lists runs gets a text of its own:

```text
A loop that lists runs asks GitHub again and again for one run. gh workflow run prints the link of the run it starts; after a push, read the link with a single gh run list. Then run agentihooks swarm my-swarm wait --on checks <run url> and end the turn; the swarm ends the wait when the run finishes and tells you through the inbox.
```

A GitHub command inside a loop counts only when a shell runs it. One that stands in single quotes or in a comment, as in `echo '$(gh run view 123 --json status)'`, is text, and the loop is not refused for it.

##### Full `gh run view` refusal

The same guard refuses a `gh run view` that names none of `--json`, `--log`, `--log-failed`, `--job` (`-j`) or `--web` (`-w`). This rule covers every swarm agent, masters included, from a `Bash` or `Monitor` call, task or not:

```text
gh run view without --json, --log, --log-failed or --job reads the annotations of every job, one REST call per job, from the shared GitHub hourly quota. Ask for what you need: gh run view <id> --json status,conclusion,jobs, --log-failed, or --job <job id>.
```

In `GH_DEBUG=api` traces, a plain `gh run view <id>` read the run, its jobs, its artifacts and its workflow, then called `check-runs/<id>/annotations` once per job. On the agentihooks Tests run that came to 56 REST requests for one command, while the gh call log recorded the command once. The narrow forms cost a few calls:

| Command | REST requests |
|---|---|
| `gh run view <id>` | 56 on the Tests run; 4 plus one per job in general |
| `gh run view <id> --json status,conclusion` | 2 |
| `gh run view <id> --json jobs` | 3 |
| `gh run view <id> --job <job id>` | 4 |

Pick the form by what you need to know:

```bash
gh run view <run id> --json status,conclusion,jobs
gh run view <run id> --log-failed
gh run view <run id> --job <job id> --log
gh run view <run id> --web
```

To wait for a run to finish, declare `agentihooks swarm <swarm> wait --on checks <run-url>` instead of reading it repeatedly.

What the guard counts as a narrow view:

| Refused | Allowed |
|---|---|
| `gh run view 123` | `gh run view 123 --json status,conclusion`, `--json=jobs` |
| `gh run view 123 -R owner/repo --exit-status` | `gh run view 123 --log`, `--log-failed` |
| `gh -R owner/repo run view 123 --verbose`, `gh --repo=owner/repo run view 123` | `gh run view 123 --job 456`, `--job=456`, `-j 456`, `-j456` |
| `cd repo && /usr/bin/gh run view 123 \| tail -n 5` | `gh run view 123 --web`, `-w` |
| `bash -lc 'gh run view 123'`, `env X=1 gh run view 123`, `time gh run view 123` | `gh run list -L 5`, `echo gh run view 123` |

The guard splits the shell command into its commands, skips leading `gh` options such as `-R`, `--repo` and `--hostname`, and reads the first two words after them. Flags such as `--exit-status`, `--verbose` or `--attempt` do not narrow the read. A session missing `AGENTIHOOKS_SWARM` or `AGENTIHOOKS_AGENT_NAME` is outside the swarm and runs a full view unchanged. There is no setting to turn this rule off within a swarm; it fires through the same pre tool shell guards as the watch refusal.

Delivered in [pull request 8620](https://github.com/the-cloud-clockwork/agentihooks/pull/8620) for ledger task t1781. The hourly sampler of the workstation login, over one hour from 05:00 UTC with the tick running, read 3619 REST calls outside the Doctor, 2470 of them not attributed to any caller; agents ran `gh run view` 87 times in that hour. `GH_DEBUG=api` traces gave the request counts in the table. A conditional read answered `304` did not raise `x-ratelimit-used` in four paired reads, so conditional reads were ruled out as the unattributed share.

`tests/context/test_swarm_wait_nudge.py` pins the rule: `test_a_full_run_view_is_refused_to_every_swarm_agent` for the refused forms across engineer, ci and master names and the exact refusal text, `test_a_narrow_run_view_is_allowed` for the allowed forms, `test_a_full_run_view_outside_the_swarm_is_allowed` for sessions outside a swarm, and `test_a_monitor_cannot_start_a_full_run_view` for `Monitor`.

##### Logged reads of a waited run

An eng or ci agent that reads the status of an Actions run its own declared wait covers, with `gh run view <id> --json ...` or `gh api .../actions/runs/<id>`, is not refused. It is told in the same tool call that its wait covers the run and ends by itself. The guard also writes one row to the swarm's gate log, `~/.agentihooks/swarm/<swarm>/gates/log.jsonl`, with gate `waited-run-read`, kind `observe`, the agent, its task and the run. A run named through the variable of a `for` loop, as in `for r in 123 456; do gh run view $r --json status; done`, counts like one named directly. A log read, a read of the job numbers a log is fetched with, a status read beside a log read, a read of another run and a read with no run wait leave no row and bring no notice. When the agent's own wait cannot be read, because the store does not answer, the guard cannot tell whether the wait covers the run: each run read then leaves one row of kind `fail-open` that names the error. Count the rows per agent with:

```bash
jq -r 'select(.gate? == "waited-run-read") | [.agent, .kind] | @tsv' ~/.agentihooks/swarm/<swarm>/gates/log.jsonl | sort | uniq -c
```

Tracked GitHub calls are recorded in `~/.agentihooks/github-reads/charged.jsonl` with their reader (`caller`), machine (`host`) and credential variable name. This is a local call record, not a complete billing ledger: shell intent and subprocess intent can overlap, a gh subcommand can make several requests, and a variable name does not identify a GitHub App installation. The audited REST reader excludes unchanged responses and counts pagination. Compare records from every machine for the same interval; missing controller, CI job or runner records leave their shares unproven.

`python -m scripts.swarm.github_sampler --minutes <n>` samples actual response headers for the login and prints `machines` counts from the local record. Samples spend requests too. The credential wrapper attributes reserve samples to `github.reserve`; CI budget start and end samples count in each job's reported calls. The reserve threshold is unchanged. An observed reserve refusal is retained until its named reset; at that time the wrapper reads a fresh answer.

The credential wrapper keeps the initiating agent's name for ad hoc reads. Each agent may make at most 300 `gh api` requests for run jobs or job logs in a rolling hour. Diagnostic pagination is refused; request a single page instead. The refusal names the agent, count, ceiling and first available time. Explicit internal landing, wait and proof readers are exempt from this diagnostic ceiling and retain the shared reserve guard.

Use `agentihooks github-app read ENDPOINT` for one run jobs or job logs endpoint. It reuses job lists for 60 seconds and immutable job logs when the credential identity is available. Cache misses use the same diagnostic ceiling and reserve guard. `--cached-only` makes no GitHub request and refuses a missing or expired answer. A diagnostic allowance expires as its oldest request leaves the rolling hour; it adds no polling loop.

#### A checked wait ends the turn

A checked wait (`--on checks|merge|reply|task|intent|lab|time|install`) that the command accepts prints one JSON line with a `next` field:

```bash
agentihooks swarm my-swarm wait --on checks https://github.com/<owner>/<repo>/pull/<number>
```

```json
{"agent": "engineer@a1b2c3-0001", "until": "2026-10-23T03:41:07+00:00", "on": {"kind": "checks", "target": "https://github.com/<owner>/<repo>/pull/<number>", "head": "<head sha>"}, "next": "finish the current turn now unless you have independent work; do not sleep or poll, the swarm tick ends this wait and sends your next prompt"}
```

The agent then ends its turn. When the thing resolves, the tick ends the wait and sends an inbox item, which starts a new turn (on Codex through the push pump).

`next` is absent in every other case:

| Command | Output |
|---|---|
| `wait 30 --reason "the after window"` (bare wait) | `agent` and `until` only. When a bare wait ends the tick sends no prompt, so the agent keeps its turn and works through the wait itself, reporting `progress` at least every 30 minutes. |
| `wait --inbox` | The received items and `timed_out`. A message server that misses an answer is asked again once a second until the wait is over; one still silent then ends the wait with its error and prints no `timed_out`. |
| A refused wait | Exit 1 with the reason and no `next`, and no wait is recorded. Reasons include `wait on one of: …` for an unknown kind, `wait on checks needs a pull request url or an Actions run url, not 7`, `no task t9 on the ledger`, `a wait lasts a whole number of minutes above zero` and `cannot read the pull request head; retry the checks wait`. |

A refused wait therefore never tells an agent it has yielded; it fixes the command and declares the wait again.

#### Proof

Delivered in [pull request 5237](https://github.com/the-cloud-clockwork/agentihooks/pull/5237) from the Doctor diagnosis in [issue 3194](https://github.com/the-cloud-clockwork/agentihooks/issues/3194). Over 24 hours from 22:40 UTC on 12 October, 96 of 100 Codex turns longer than 600 seconds carried CI status reads and wait calls.

- Red: [run 39413710558](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39413710558) ran the seam tests before the fix; 10 failed: the native `sleep`, `wait` and `write_stdin` cases, the nested `exec` sleep and watch, the Codex post tool notice and the checked wait `next`.
- Green: [run 39439331701](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39439331701) passed on the merged head.
- Native Codex smoke, codex-cli 0.162.1 with stub swarm and gh CLIs, one run per output. With `next`, the turn completed 6 seconds after the wait with no tool call after it. With the old output, the agent made three more calls in the same turn (`gh pr checks --watch` twice, then `gh pr view`). Both runs started a fresh turn on the tick's wait ended notice.

`tests/context/test_swarm_wait_nudge.py` pins the notice: `test_a_worker_with_no_declared_wait_is_told_to_declare_it` and `test_a_call_that_is_not_a_wait_is_not_told` hold the wait table, `test_only_double_quoted_nested_commands_are_read` the quoting rule, and `test_the_post_tool_hook_carries_the_nudge_where_the_pre_tool_event_cannot`, `test_the_post_tool_hook_leaves_the_nudge_to_a_pre_tool_event_that_carries_it` and `test_the_post_tool_hook_tells_nothing_once_a_wait_is_declared` the delivery. `tests/swarm/test_waits.py` pins `next`: `test_every_checked_wait_tells_the_agent_to_finish_the_current_turn`, `test_a_failed_wait_never_tells_the_agent_it_has_yielded`, `test_a_failed_checks_head_read_never_tells_the_agent_it_has_yielded` and `test_a_bare_wait_keeps_the_turn_open`. `tests/gates/test_one_push.py::test_ready_without_a_codex_exec_workdir_counts_the_session_checkout` covers the undecodable working folder case.

#### Troubleshooting the wait notice

| Symptom | Cause and action |
|---|---|
| A Codex agent sees `=== SWARM WAIT ===` only after its sleep finished | Expected: Codex gets the notice after the tool. Declare the wait before the next one. |
| A worker sleeps with no notice | Check the session environment for all three swarm variables and an `eng` or `ci` agent name, then `agentihooks swarm <id> status` for a declared wait that still holds. Search the hook log for `swarm wait nudge failed`. A `cmd` in single quotes or backticks, or one with an undecodable escape, is not read. |
| A Claude agent gets the notice twice for one call | Not expected: post tool delivery runs only when `can_inject_context("PreToolUse")` is false. Check `AGENTIHOOKS_TARGET` in the session; the codex wrapper sets it to `codex`. |
| A Codex agent keeps polling after `wait --on checks` | Read the command output for `next`. When it is missing, the wait was refused or was a bare wait; fix the target and declare it again. |
| `gh run watch` is refused | The GitHub watch guard. Use `wait --on checks <pr url>` or `wait --on checks <run-url>`. |
| `gh run view` is refused with `one REST call per job` | The [full run view refusal](#full-gh-run-view-refusal). Add `--json <fields>`, `--log-failed`, or `--job <job id>`; to wait for the run, declare `wait --on checks <run-url>`. |
| A master's `gh run view` is refused while its `gh run watch` is not | Expected: the watch refusal covers eng, ci, expert and slave agents, the full run view refusal covers every swarm agent. |

## The tick

One tick pass reconciles one swarm with its agents, panes, ledger and hives. The pass is a fixed sequence of tick
groups, and every piece of work inside a group is a registered step. The step names, the group each belongs to and
the place each group runs in the pass are listed in
[Tick engine steps](../reference/tick-engine-steps.md#groups-and-their-sites); this section covers how the engine runs
them, the three lanes, the declared budgets and intervals, the records a pass leaves, the ports steps reach outside
systems through, and the cadence the passes run at.

In the observe group the execution reconcile step ends any orphan execution still holding a seat (see
[Orphan executions on a seat](#orphan-executions-on-a-seat)). An outage holds the affected idle and delivery
decisions until recovery (see [Outage holds and recovery](#outage-holds-and-recovery)).

### Engine and steps

| Part | What it does |
|---|---|
| Step | Declares a name, a group, a lane, a budget, an interval, the steps it `needs`, and the domains it `reads` and `writes`. A step reads the pass state through a view and returns its writes; it never changes shared pass state in place. |
| Registry | `scripts.tick.registry` holds every step. It refuses duplicate names, unknown or cyclic needs, a budget that is not a finite positive number, a negative interval, and two steps that write the same domain, or where one reads a domain the other writes, with no need between them, whether they share a lane or not. |
| Group run | `scripts.tick.engine.run_group` runs one group. Each step runs in its own daemon thread under a copied context and a child deadline of its budget. |
| Step record | Every step run ends as `ok`, `late` (it ran past its budget, or was left running), `failed` (it raised) or `held` (its previous run has not ended, so no new thread starts). A late or failed step never stops the next one. |

A value a held or late writer never stored raises `Left` when a later step reads it from the pass box, and the tick
raises the held error at the group's site, so a pass never continues on a value no step produced. The pass state
and the exceptions are covered in [Tick engine steps](../reference/tick-engine-steps.md).

Every step follows one pattern, and `python -m scripts.tick.new_step` writes a new step with its budget row, feature
test, scenario index row and feature map entry in one command (see
[Adding a step](../reference/tick-engine-steps.md#adding-a-step)). The
[tick pattern gate](../reference/tick-pattern-gate.md) refuses a pull request that adds a step outside the pattern,
and the [tick step catalogue](../reference/tick-step-catalogue.md), rendered from the registry by
`python -m scripts.tick.catalogue render`, lists every step with its group, lane, budget, interval, needs, effects and
feature.

### Two lanes and fan out

The swarm's `tick-mode` setting picks how a pass runs:

```bash
agentihooks swarm <slug> set tick-mode=parallel
agentihooks swarm <slug> set tick-mode=sequential   # the default
```

| Mode | How a group runs |
|---|---|
| `sequential` | One step at a time in group order. |
| `parallel` | Eagerly: each step starts the moment every step it needs has ended, on at most 8 workers. Records keep group order. |

A parallel pass has three lanes, each with its own deadline:

| Lane | Deadline | Steps |
|---|---|---|
| critical | 110 seconds from the start of the pass | Every step whose lane is neither `slow` nor `closing`. A step declares lane `tick` unless it names another. |
| slow | 400 seconds | Steps that declare lane `slow`: today the eleven report steps of the `wrapper events` and `wrapper metrics` groups, which run after the `tick call` step of the `wrapper reboot` group has spawned. Counted from the start of the pass. |
| closing | 30 seconds from the start of the pass `finally` | Last tick, heartbeat and status publish, the `closing` group the pass runs from its `finally` on every ending. See [The closing lane](../reference/tick-engine-steps.md#the-closing-lane). |

The slow lane holds the ledger event pass, done recheck, progress checks, waits end, merge pass, doc report,
priorities sweep, health findings, findings pass, metrics record and bottleneck status. They call the ledger,
GitHub, the findings checks and the metrics store. The command runner and quota notice run before spawn and stay
critical, as do inbox wake and snapshot job. Last tick, heartbeat and status publish run on the closing lane, so
a pass whose critical lane ran out still writes its heartbeat and publishes its status.

In a parallel pass a group runs its critical steps first and returns their records as soon as they end. Its slow
lane steps, and every step that needs one of them, then start on a daemon thread of their own, which schedules
them eagerly on up to 8 workers, so the next group, and spawn with it, never waits for them. A handed off step
that needs a critical step recorded late or dropped is dropped too and recorded late. When the handed off steps
of a group have all ended, the tick prints their actions, one line per failed step as
`slow lane step <name> failed: <error>`, and `a slow lane step held <repr>` when the pass box holds a held
exception, printed with its repr. When the pass ends it joins each handed off thread in turn for at most what is left of the slow lane
or closing lane deadline, whichever is later, plus one second (`LATER_GRACE_S`), so every extra hung thread adds about one second. A need on a step of
another group is not waited for: a handed off step is ordered only against the steps of its own group. A
sequential pass runs every step in group order, as before.

When a lane's deadline passes, its unfinished steps and every step that needs them are dropped and recorded late.
A parallel pass writes the controller heartbeat at the critical deadline, or when the pass ends if that comes
first, so slow work never delays it.

The share of CPU each lane takes is printed by the tick report (see
[Lane lines](../reference/tick-report.md#lane-lines)); it decides whether each lane later runs in a process of
its own. That is not built: both lanes run as threads of the one tick process, no lane process is spawned or
killed, and a hung slow step keeps running in its daemon thread after the pass has joined it up to the deadline.

Work a step does per agent or per task fans out on the same 8 worker slots the pass holds; a fan out started inside a
fanned out action runs inline. Calls to herdr and GitHub hold one of a fixed number of slots in the tick process,
6 for herdr and 4 for GitHub, so a fan out never floods either.

### Budgets and intervals

Each step's budget is the p95 of its last 60 recorded walls with fifty percent headroom, rounded up to a whole
second, and never under the step's declared floor; with fewer than 60 walls it is the floor. Its declared interval is
60 seconds for a step that belongs in every pass, 120 seconds for a wide sweep and 600 seconds for a slow job. Floors
and intervals live in the checked in timing table `scripts.tick.steps.budgets.FLOORS`; a step the table does not name
is refused when the step is built.
A step whose interval is above 60 seconds rests on every pass that starts before its whole interval has elapsed since
the end of its last `ok` or `failed` run: with passes about a minute apart a 120 second step runs about every third pass. A
resting step starts no thread, ends at once for the steps that need it, and leaves a `skipped` record with `rested`
true. The end of each run is kept in the swarm's `tick:step-ran` hash; a late or held run stores no end, so the step
stays due on the next pass, and a step with no stored end or an unreadable hash is due. A step that writes the pass
state must be declared at 60 seconds, and the registry refuses one above that. The
[tick step catalogue](../reference/tick-step-catalogue.md) shows each step's floor and interval. Timing changes, overlap limits and the
forty second spawn bound are covered in
[Tick engine steps](../reference/tick-engine-steps.md#live-budgets-floors-and-declared-intervals), and the rest rule in
[Interval enforcement](../reference/tick-engine-steps.md#interval-enforcement).

### Records

Every pass appends one record to the swarm's `tick:passes` stream and every finished step one record to
`tick:steps`, each kept to the newest 50,000. A pass record carries its start and end, its wall time, the active
agent count, the steps that failed and its outcome, and is written even when the pass returns early or raises; a
Redis failure leaves a journal event and keeps the pass's own result or error.
Every engine step run, held run and skipped step also appends one row to `tick:records` with its lane, outcome,
start offset and abandoned, held, skipped and dropped write counts, and a pass record carries `critical_end_s`, the
latest end of a step outside the slow lane. `agentihooks swarm <id> tick-report` reads all three streams; see
[Tick report](../reference/tick-report.md) and its [Outcome columns](../reference/tick-report.md#outcome-columns).

Each pass also checks its own speed: when 2 or more of the last 10 passes exceed the target of the rollout stage
named by `AGENTIHOOKS_TICK_STAGE` (`S1` 384, `S2` 240, `S3` 120, `S4` 60 seconds, default `S1`), the tick holds new
spawns and sends the master one notice. The hold clears once fewer than 2 of the last 10 passes are above the
target.

### Ports

The ports in `scripts.tick.ports` name every outside system a step reaches: the ledger server, the swarm store's
coordination keys, source control, the inbox, the decision classifier, metrics, the host, the agent runtime, the
process table and the fenced records store. The first nine each have one adapter and one fake, and every call takes
a deadline and is refused once it has passed; the records port has its Redis adapter. A unit test refuses a module
under `scripts/tick` outside the adapters that imports an adapted implementation directly (see
[The import check](../reference/tick-adapters.md#the-import-check)). Most registered steps still run a call of the tick module, which reaches those systems
itself; every pass already scans processes through the processes adapter and holds one lease heartbeat. Each pass
builds the real adapters once. A step that reads `ctx.tools` gets write access only to the ports its declared effects
name, and a write through another port fails it; the [tick step catalogue](../reference/tick-step-catalogue.md)
lists each step's effects. Call steps only record their effects until they move into step
classes (see
[Effects in a tick pass](../reference/tick-adapters.md#effects-in-a-tick-pass)). See
[Tick adapters](../reference/tick-adapters.md) and [Fencing records](../reference/fencing-records.md).

### Cadence

An agentihooks scheduler cron (`* * * * *`, one per machine) wakes the tick holder, which starts an `agentihooks swarm tick` pass when none runs. `start`
registers it and starts the scheduler runner; each tick pass re-registers it if it is gone, unless no swarm needs the
workstation's tick (see [Workstation tick retirement](#workstation-tick-retirement)). The
`agentihooks-swarm` systemd timer and service an older install left are deleted only after a scheduler running the
installed code has delivered a tick; until then they keep ticking (see
[Scheduled tick delivery guard](#scheduled-tick-delivery-guard)). A minute fires a holder that takes a machine
lock, so a minute that fires while a tick still runs starts no second tick. A pass runs until it finishes, however
long that takes, and the next pass starts only after it ends; the holder stops a pass only once it has made no
progress for 540 seconds (see [The tick holder](#the-tick-holder)). Passes therefore have no fixed interval and no
fixed total limit. With `systemd-cat` on the path each pass logs under the
`agentihooks-swarm` identifier, in the journal of the unit that started it. A fallback pass is read from the swarm
unit: `TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now`. A scheduler cron pass is
read from the scheduler unit: `TZ=UTC journalctl --user -u agentihooks-scheduler.service --since "-1h" --until now`.
Without `systemd-cat` a scheduler cron pass writes to `swarm-tick.log`; a hand run prints to its terminal.
Each pass considers every step the [tick step catalogue](../reference/tick-step-catalogue.md) lists and runs those
whose declared interval has passed ([Interval enforcement](../reference/tick-engine-steps.md#interval-enforcement)); a step added through
[Adding a step](../reference/tick-engine-steps.md#adding-a-step) joins the next pass with no change to the cadence. Every swarm ticks once per
pass in its own thread; a swarm whose tick runs long never makes another swarm tick again within the same pass.

`AGENTIHOOKS_TICK_CADENCE` sets the slow lane cadence in whole minutes, one to five, one when unset; it never
changes when a pass starts or how long it runs. `scripts.tick.engine.interval_s` gives a slow lane step the larger of its declared interval and the
cadence, and leaves critical lane steps at their own interval. Every guard must outlast one missed slow pass, so
`scripts.tick.engine.cadence_s` refuses a cadence when twice it exceeds the 690 second delivery guard or the ten minute
heartbeat limit, when the controller lease TTL is below twice `AGENTIHOOKS_CONTROLLER_TICK_SECONDS`, or when the stale watcher's pass and slug window no
longer fit inside the heartbeat limit less the cadence. Six minutes breaks the delivery guard and the heartbeat
limit. At a cadence of three minutes a slow lane step declared at 60 seconds runs one pass in three and rests on the
other two; at the default of one it runs every pass, and a slow step declared at 600 seconds keeps its own interval
at every cadence the setting accepts.

Check a cadence before setting it, from the repository root with the workspace Python:

```bash
AGENTIHOOKS_TICK_CADENCE=5 ~/dev/tcc-ecosystem/.venv/bin/python -c 'from scripts.tick.engine import cadence_s; print(cadence_s())'   # 300.0
```

To record a cadence, add or edit one `AGENTIHOOKS_TICK_CADENCE=2` line in `~/.agentihooks/.env`; keep a single line
per key.

| Refusal | Cause |
|---|---|
| `AGENTIHOOKS_TICK_CADENCE must be whole minutes, got 'abc'` | The value is not an integer; minutes only, no unit. |
| `AGENTIHOOKS_TICK_CADENCE must be at least 1 minute, got 0` | Zero or a negative number. |
| `AGENTIHOOKS_TICK_CADENCE of 6 minutes breaks the delivery guard, heartbeat limit` | Two missed passes of that cadence last longer than the named guards allow; five minutes is the largest accepted value. |

#### Workstation tick retirement

A swarm whose stored `api_url` names its controller is served in Anton, and only that controller ticks it. The
workstation hosts swarm work only while its store holds a swarm that is neither served in Anton nor stopped; a
paused or stopping local swarm still counts. While no such swarm exists, the install that every machine wide
`agentihooks swarm tick` reconcile and every `swarm <id> start` runs does the following instead of installing the
tick units:

1. Cancels the scheduled tick cron.
2. Retires an `agentihooks-swarm` timer and service an older install left.
3. Disables `agentihooks-swarm-waits.timer`, `agentihooks-tick-watch.service` and
   `agentihooks-inbox-waker.service`, deletes those three unit files and `agentihooks-swarm-waits.service`, which only
   its timer starts, then reloads the user systemd manager.

The `agentihooks-scheduler` and `agentihooks-quota-prober` services stay, and the workstation keeps the herdr client,
its master and the agents it hosts as a hive. The [delivery guard](#scheduled-tick-delivery-guard) reports nothing
undelivered while no swarm needs the tick. A store that cannot be read counts as hosting work, so an outage never
removes the units. Starting a swarm not served in Anton installs and enables them again on the next install.

Check the state of a workstation:

```bash
agentihooks swarm list
systemctl --user list-unit-files 'agentihooks-*'
agentihooks swarm my-swarm tick
# swarm: the swarm my-swarm is served in Anton, so only its controller ticks it
```

On a workstation whose swarms are all served in Anton, `list-unit-files` lists `agentihooks-scheduler.service` and
`agentihooks-quota-prober.service` and none of the four retired units. `agentihooks swarm <id> tick` exits 1 for a
served swarm and runs one pass for a local one. More on the controller side:
[Retire the workstation tick](../reference/deployment-modes.md#retire-the-workstation-tick).

| Symptom | Cause | Fix |
|---|---|---|
| The waits, tick watch and inbox waker units vanished from a workstation | Every swarm in its store is served in Anton or stopped | Expected. Start a local swarm to bring them back |
| The units stay although every swarm is served in Anton | The swarm store could not be read, or no machine wide tick has run since the last swarm moved | Check `agentihooks swarm list` answers; the next `agentihooks swarm tick` reconcile retires them |
| `swarm <id> tick` exits 1 naming Anton | The swarm is served in Anton | Expected. Its controller ticks it; read its passes with `swarm <id> tick-report` |

Both tick settings are listed under [Swarm Tick](../reference/configuration.md#swarm-tick) in the configuration
reference.

Swarm thresholds are durations since the event that started them, so a pass that runs late, or a slower cadence,
acts at the same wall time; see [Swarm elapsed thresholds](../reference/swarm-thresholds.md).

The health pass reports `merge stall` when the dev merge queue holds entries and no pull request has merged
into dev for sixty minutes. Its evidence names the queue length, minutes since the latest dev merge and the
most common failed job among the ten most recent merge queue workflow runs. The master receives a notice
on detection and every hour while it persists, even after giving the finding a verdict. This signal only
reports the stall; it imposes no enforcement and changes nothing in the queue. GitHub observations are cached
for five minutes. A failed observation retains the previous evidence and delays further notices until a fresh
observation succeeds. An empty queue or a new dev merge resets the notice interval.

Each pass renews the controller lease for three times `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` (default 60, so 180
seconds); a value under one second is refused. On an `agentihooks controller run` install the setting only paces pass
starts: the next pass starts no sooner than that many seconds after the previous one started, and at once when the
previous pass ran longer. Set it only on that controller; `swarm tick` refuses to run with it set, because the host
scheduler cron, not this setting, wakes its holder. Redis server time determines expiry. The owner comes
from `SWARM_HIVE_ID`, falling back to the hostname. Ledger and spawn writes carry the epoch; stale controllers
are refused. The tick lock prevents two ticks in the same epoch and lets a higher epoch take over.

### The tick holder

On each firing, the scheduler cron runs the holder, `python -m scripts.swarm.scheduled_tick`, started from the
supervisor's checkout in its own session. The holder owns one machine tick for its whole life:

1. It takes the machine lock `swarm-tick` (`swarm-tick.lock` in the scheduler runtime folder). When another tick
   holds it, the holder exits 0 at once and records nothing.
2. It starts `agentihooks swarm tick` in a new process group, wrapped in `systemd-cat -t agentihooks-swarm` when
   `systemd-cat` is on the path. The child inherits the open lock file through `AGENTIHOOKS_SWARM_TICK_LOCK_FD`
   and keeps that lock instead of taking a second one, so the machine holds exactly one tick lock while the pass
   runs. The child's environment carries only `HOME`, `LANG`, `LOGNAME`, `SHELL`, `USER`, `XDG_RUNTIME_DIR`,
   `XDG_DATA_DIRS`, `AGENTIHOOKS_SWARM_TICK_LOCK_FD`, `AGENTIHOOKS_SWARM_TICK_PROGRESS` and a fixed `PATH` (`~/.local/bin`, `~/.cargo/bin`,
   `/usr/local/bin`, `/usr/bin`, `/bin`); a variable exported in an interactive shell never reaches a scheduled
   tick.
3. It touches the progress file `swarm-tick.progress` beside the lock and names it to the pass in
   `AGENTIHOOKS_SWARM_TICK_PROGRESS`; every tick step that ends touches it again. The holder waits for the pass in
   10 second slices for as long as the file keeps moving. Once it has not moved for 540 seconds (counted from the
   pass start when the file is missing or unreadable), the pass gets SIGTERM on its process group and 90 more
   seconds, then SIGKILL.
4. After a pass that was stopped or exited non-zero, it sweeps the process group: SIGTERM, up to 10 seconds, then
   SIGKILL and up to 10 more seconds, so no child of a failed pass outlives it.
5. After the pass ends, whatever its exit status, it writes the [delivery record](#the-delivery-record).

A hand run of `agentihooks swarm tick` takes the same machine lock. While a scheduled pass holds it, the hand run
prints `another swarm tick is running on this machine` and does nothing. A run from a worktree or any checkout other
than the installed agentihooks is refused before it takes the lock:
`the tick refused to run: this run comes from <running>, not the installed agentihooks at <installed>`.
The machine lock is a file lock on this machine; it is separate from the per swarm Redis tick lock described in
[Troubleshooting a held tick lock](#troubleshooting-a-held-tick-lock).

The fallback `agentihooks-swarm.service`, while the [delivery guard](#scheduled-tick-delivery-guard) keeps it, runs
the same holder with `--unit`. It shares the lock, the stop times and the sweep, and never writes the delivery
record. Its `TimeoutStartSec` is `infinity`, so systemd never stops a pass that still makes progress; the holder
stops one that does not.

The cron entry is registered under the scheduler lease `swarm-tick-lock`, waited for up to 30 seconds and held for
at most 90, so two paths registering at once leave one entry.
An entry that is cancelled, failed, missing or unregistered is replaced, and the replacement prints
`recreated the swarm tick cron entry as <new id>: entry '<old id>' was <state>`. Registration while Redis is down
prints `the scheduled swarm tick could not be registered for <caller>: <ExcType>: <message>`; the next tick pass or swarm start
retries it.

| What | Where |
|---|---|
| Tick pass output | A scheduler cron pass: `TZ=UTC journalctl --user -u agentihooks-scheduler.service --since "-10min" --until now`, or `swarm-tick.log` when `systemd-cat` is missing. A fallback pass: `TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-10min" --until now`. Both carry the `agentihooks-swarm` identifier. |
| Holder errors, such as a failed delivery record | `swarm-tick.log` in the scheduler runtime folder for a holder the scheduler cron started; `TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-10min" --until now` for the fallback holder |
| Scheduler supervisor output | `scheduler.log` in the scheduler runtime folder when the supervisor was not started by `agentihooks-scheduler.service`; that unit's journal otherwise |

The runtime folder is `~/.cache/agentihooks/scheduler/` for the local Redis at `127.0.0.1:6379/0` on a machine that
is not a hive member; another Redis endpoint, a hive member or the bus backend uses a hashed subfolder. Find the logs for any endpoint:

```bash
find ~/.cache/agentihooks/scheduler -name 'swarm-tick.log' -o -name 'scheduler.log'
TZ=UTC journalctl --user -u agentihooks-scheduler.service --since "-10min" --until now --no-pager | tail
```

On a machine that ticks, the journal shows a pass on each firing, and `systemctl --user list-timers 'agentihooks-*'`
lists no `agentihooks-swarm.timer` once delivery is proven. On an upgraded machine, swarm start, the tick and the
waits pass remove the old timer and service after that proof, as
[Retiring the systemd timer](#retiring-the-systemd-timer) describes. The installer writes no swarm timer; while the delivery guard keeps it, swarm start or a tick pass rewrites it. A workstation whose swarms are all served in Anton runs
no tick at all (see [Workstation tick retirement](#workstation-tick-retirement)).

| Symptom | Cause | Fix |
|---|---|---|
| The swarm unit journal shows no new pass | Passes the scheduler cron started run under the scheduler supervisor's unit, not the swarm unit; the timer and its service are retired once delivery is proven. | Read `TZ=UTC journalctl --user -u agentihooks-scheduler.service --since "-10min" --until now`, or `swarm-tick.log` when `systemd-cat` is missing. |
| `another swarm tick is running on this machine` from a hand run | A scheduled pass holds the machine lock. | Expected. Wait for the pass to end, or read its output in the journal. |
| Passes keep ending 540 seconds after their last finished step | The pass made no progress for 540 seconds and the holder stopped it. | Read the pass's output for the slow step; [Tick report](../reference/tick-report.md) times each step. |
| A setting exported in a shell has no effect on scheduled ticks | The holder passes only its fixed environment. | Record the setting in `~/.agentihooks/.env`. |

### Idle swarm pane sweep

At the end of every host tick, after the passes of every swarm, the tick closes each herdr pane its swarms opened
that has had no agent running for five minutes. Handoff tabs, finished engineers and failed launches no longer stay
open as idle shells. The sweep reads only panes agentihooks recorded at launch, so a pane the operator opened, or any
pane with no record, is never read or closed.

#### Which panes are recorded

`init-agent` (every swarm spawn, handoff, resume and proof launch) and `run-in-terminal` with a command write one
record per pane they open in `~/.agentihooks/herdr/panes/` (`AGENTIHOOKS_HERDR_PANES_DIR` overrides the folder).
A plain `run-in-terminal` shell with no command is not recorded. The record holds:

| Field | Meaning |
|---|---|
| `pane_id`, `terminal_id`, `tab_id`, `workspace_id` | Where herdr placed the pane. The terminal id tells a reused pane id apart. |
| `kind` | `init-agent` or `run-in-terminal`. |
| `owner_session` | The agent name passed to `init-agent`, or `AGENTIHOOKS_AGENT_NAME` for `run-in-terminal`. |
| `owner_swarm` | `AGENTIHOOKS_SWARM` of the launching environment; empty outside a swarm. |
| `swarm_store` | The swarm Redis URL the pane was launched against. A URL with a password is never written: it is stored as `withheld:<digest>`, a digest of the URL without its password. |
| `launched_at`, `route_status` | Launch time, and whether the launcher reported a started route (`routed`, `bare`, `direct`). |
| `seen`, `active_at` | A digest of the pane screen at the last sweep and the time it last changed. |

The tick sweep judges only records with an `owner_swarm`. A withheld store opens only when this environment's own
`AGENTIHOOKS_SWARM_REDIS_URL` has the same digest. A record written before the digest existed carries a bare
`withheld` mark and resolves to this environment's URL only when that URL has a password. A store that does not
resolve keeps the pane.

#### How a pane is judged

Each recorded pane goes through these checks in order. The first one that applies decides it.

| Check | Outcome |
|---|---|
| herdr no longer lists the pane | The record is dropped. |
| The pane id now holds another terminal | The record is dropped; the pane is left alone. |
| Launched inside `AGENTIHOOKS_HERDR_GC_GRACE_MINUTES` (default 5) | Kept: inside the launch grace. |
| The swarm store cannot be read, or a legacy `withheld` record's store does not hold the swarm | Kept. |
| Its owner is an unfinished agent of a running swarm | Kept: its agent is live. A live master pane stays this way. |
| An `init-agent` pane at a bare shell (every foreground process is a shell with no arguments but flags) whose record never reported a started route | Gone: a failed launch, whatever the swarm says of its agent. |
| Its owner is not an unfinished agent of the swarm, the swarm is stopped, or the swarm is gone from the store | Gone: its agent was retired, its swarm stopped, or its swarm was removed. |
| The pane is at a bare shell | Gone: its agent or command exited and left a bare shell. |
| Otherwise | Kept: its agent is live. |
| A gone pane whose input line holds text | Kept. |
| A gone pane idle under five minutes | Kept: used inside the quiet window. |

Idle time runs from the later of two moments: the last time the sweep saw the pane screen change, and the last
prompt the swarm sent that agent. The threshold is five minutes, or `AGENTIHOOKS_INBOX_QUIET_S` (default 180
seconds) when that is longer. The sweep stores a screen digest on each pass, so a pane closes no sooner than five
minutes after the first sweep that saw its current screen.

A pane that passes every check is closed by its own pane id and its record is removed. A tab or workspace the
sweep leaves with no panes is closed too. A herdr read error on one pane keeps that pane and the sweep goes on to
the next.

#### Log lines

Each close prints one line to the tick output with the `herdr:` prefix, naming pane, agent, task and idle minutes:

```text
herdr: closed pane w1:p2 of engineer@a1b2c3-0002, task t-panesweep, idle 5 minutes: its agent was retired
herdr: closed tab w1:t4, left empty
```

The reasons are `its agent was retired`, `its swarm stopped`, `its swarm was removed`,
`its agent exited and left a bare shell`, `its command exited and left a bare shell` and
`a failed launch left it at a bare shell`. The task is `none` when the swarm store lists no task for the agent.
A herdr failure for the whole sweep prints `herdr: herdr sweep failed: <error>`. The sweep is skipped when herdr is
not installed or its server is not running, and when the tick stops after 450 seconds without progress or on a service stop.

The same pass removes launch files older than 24 hours from `$XDG_RUNTIME_DIR/agentihooks-claude-terminal` and
prints `herdr: removed <file>` for each.

#### Run the sweep by hand

`agentihooks gc` lists what the sweep would do, as `would close pane …` lines, and `agentihooks gc --enforce`
closes it. Unlike the tick, `gc` judges every recorded pane, including `run-in-terminal` panes launched outside a
swarm:

```bash
agentihooks gc
agentihooks gc --enforce
agentihooks gc --json | jq .herdr
```

Read the tick's closes from the tick journal:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now | grep 'herdr: closed'
```

#### Configuration

| Setting | Default | Effect |
|---|---|---|
| `AGENTIHOOKS_HERDR_GC_GRACE_MINUTES` | 5 | No pane closes inside this many minutes of its launch. |
| `AGENTIHOOKS_INBOX_QUIET_S` | 180 | Raises the idle threshold above five minutes when set longer. |
| `AGENTIHOOKS_HERDR_PANES_DIR` | `~/.agentihooks/herdr/panes` | Folder of pane records. Launchers and the sweep must see the same value. |
| `AGENTIHOOKS_SWARM_REDIS_URL` | | The store a withheld record resolves to. |

#### Troubleshooting

| Symptom | Cause and action |
|---|---|
| An idle swarm tab stays open | Run `agentihooks gc --json` and read the pane's finding. `its swarm store cannot be read` means the record's store does not resolve here: the tick environment's `AGENTIHOOKS_SWARM_REDIS_URL` differs from the launcher's. `its input line holds text` means text sits at the prompt; clear it. A pane with no record was not opened by agentihooks and is never closed. |
| A pane never closes although its agent ended | The screen keeps changing, or the agent was prompted recently; the idle clock restarts on each. |
| No `herdr:` lines in the journal | herdr is not installed or its server is down, or the tick stopped without progress before the sweep. |

### Scheduled tick delivery guard

The tick moved from the `agentihooks-swarm` systemd timer to the scheduler cron. On 18 October an install
retired the timer while the running scheduler supervisor still ran an older checkout that had no
`scripts.swarm.scheduled_tick` module. Every minute the cron fired and the delivery failed with
`ModuleNotFoundError`, so no swarm on the machine ticked for seven hours. Nothing restarted the supervisor: the
only path that did was the tick itself. The guard closes both gaps: the timer stays until the scheduler proves the
tick, and the wait pass keeps a supervisor from the installed code running.

#### The delivery record

After a scheduled tick pass ends, whatever its exit status, the holder that ran it writes one Redis record,
`swarm-tick-delivered`, in the scheduler's machine keyspace: the root of the code the holder ran from (the
supervisor's checkout) and the time of the tick. A pass that cannot start, or is skipped because another tick holds
the machine lock, writes nothing. A tick run by the systemd timer, whose service starts the holder
with `--unit`, or by hand with `agentihooks swarm tick` never writes the record, so only the scheduler can prove the
scheduler. A Redis error while writing prints
`the swarm tick delivery could not be recorded: <ExcType>: <message>` to the holder's log (`swarm-tick.log` in the scheduler
runtime folder); the tick's work stands, and delivery stays unproven until a later tick writes the record.

The record proves delivery only when all of these hold. Otherwise the reason below is the evidence everywhere the
guard reports it:

| Reason | Meaning |
|---|---|
| `no scheduler has delivered a swarm tick yet` | No record exists. |
| `the swarm tick delivery record is unreadable: <raw>` | The record is not JSON holding a `root` path and a numeric `at`. |
| `the last swarm tick was delivered by a scheduler running <root>, not the installed <installed>` | The supervisor runs another checkout. Both paths are resolved, so a symlink to the installed root counts as installed. |
| `the last swarm tick was delivered <n> seconds ago` | Neither the record nor the progress file of a running pass moved for 690 seconds: the holder's 540 seconds without progress, its 90 second kill grace and one minute. |
| `the swarm tick delivery could not be read: <error>` | Redis failed while reading the record. |

#### Retiring the systemd timer

Every path that installs the swarm services (`agentihooks swarm <id> start`, `master up` or `take-master` on a
stopped or stopping swarm, and each tick pass while the timer units are still on disk) reads the delivery record first:

- **Not proven.** The `agentihooks-swarm.service` and `agentihooks-swarm.timer` units are kept, or written back
  if an earlier pass deleted them, and the timer is enabled and started. The pass prints
  `the agentihooks-swarm timer stays: <reason>`. The scheduler cron is still registered, so both run; the
  machine tick lock lets only one tick run at a time.
- **Proven.** The timer is disabled, its service group is drained (stop, then SIGTERM for 30 seconds, then SIGKILL
  for 10), and both unit files are deleted. A timer that cannot be disabled, or a group that does not empty, keeps
  its files and prints why; a later pass retries. See [Draining the old tick service](#draining-the-old-tick-service).

The cron and the supervisor are registered after this decision in both cases. A run from a git worktree or from a
checkout other than the installed agentihooks leaves the shared units alone and says so.

#### One tick per machine and leftover tick reaping

The 18 to 19 October outage first looked like the old timer tick and the new scheduler tick running side by side.
The scheduler log disproved it: 169 deliveries failed with `ModuleNotFoundError` from 22:04 UTC to 05:18 UTC, so no
scheduled tick ran in that window (see [Scheduled tick delivery guard](#scheduled-tick-delivery-guard)). The journal
did show the old `agentihooks-swarm.service` leaving tick children running after every tick from 12:00 to 00:04
local, and `agentihooks swarm tick` took no machine lock, so the timer and the cron could still have run two ticks
at once. Three changes close that path; each is in force wherever `agentihooks swarm tick` runs.

**The machine tick lock.** Every machine wide tick runs under one file lock, `swarm-tick.lock` in the scheduler
runtime folder. The folder is `~/.cache/agentihooks/scheduler/` for the local Redis at `redis://127.0.0.1:6379/0`
and a hashed subfolder for any other Redis endpoint, hive namespace or event bus, so a scratch Redis gets a lock of
its own. Two ticks for the same swarm Redis never run at once, whichever started them:

| Who starts the tick | How it holds the lock |
|---|---|
| The scheduler cron | The holder (`python -m scripts.swarm.scheduled_tick`, logging to `swarm-tick.log` in the runtime folder) takes the lock, then starts `agentihooks swarm tick` through `systemd-cat -t agentihooks-swarm`, passing the locked descriptor in `AGENTIHOOKS_SWARM_TICK_LOCK_FD`. The tick runs under the holder's lock. |
| The systemd timer, while it stays | The service runs the same holder with `--unit` (`python -m scripts.swarm.scheduled_tick --unit`), which hands its lock to the tick the same way and writes no delivery record. Units written before [pull request 9586](https://github.com/the-cloud-clockwork/agentihooks/pull/9586) run `agentihooks swarm tick` directly, which takes the lock itself. |
| A hand run or any other caller | `agentihooks swarm tick` takes the lock itself. |

A tick that finds the lock held prints `another swarm tick is running on this machine` on stderr and ends without
reaping or ticking. A holder that finds the lock held starts no tick and writes no delivery record. The descriptor in
`AGENTIHOOKS_SWARM_TICK_LOCK_FD` counts only while it is open on that same lock file; a stale, forged or unreadable
value falls back to taking the lock, which a running holder refuses. `AGENTIHOOKS_SWARM_TICK_LOCK_FD` is set by the
holder alone; never set it by hand.

A per swarm tick (`agentihooks swarm <id> tick`) takes no machine lock; its swarm's Redis tick lock still applies
(see [Tick lock holder record](#tick-lock-holder-record)).

**The leftover tick reaper.** Under the lock, before any other work, the tick ends every earlier tick process it
finds in `/proc`. A process is a leftover when all of these hold:

- It runs as the same user.
- Its command line ends in `swarm tick`, or it is a scheduler holder (`-m scripts.swarm.scheduled_tick`).
- Its environment, over the env files a tick loads (`~/.agentihooks/.env` and `~/.agentihooks/*.env`), resolves to
  the same scheduler runtime folder, which means the same swarm Redis.
- It is neither the reaping tick nor one of its parents, so the holder that started this tick is spared.

Age does not matter: since the reaper runs under the lock, any other tick of the same Redis is not the running tick.
The reaper sends SIGTERM to each leftover, waits up to 10 seconds, then sends SIGKILL to each one still alive whose
start time still matches, so a pid reused by another process is never killed. It signals the pid only, never its
process group. Each process ended prints one line in the tick's output:

```text
reaped leftover swarm tick process 48213 after 62 seconds with SIGTERM: /home/me/.local/bin/agentihooks swarm tick
```

The signal is `SIGKILL` when the process outlived the grace. A host without `/proc` reaps nothing.

#### Draining the old tick service

The tick service runs with `KillMode=process`, so stopping it stops only its main process and leaves any tick child
running. Retiring the timer therefore drains the service group before the unit files go:

1. `systemctl --user disable --now agentihooks-swarm.timer`. On failure the pass prints
   `the agentihooks-swarm timer could not be disabled; its unit files stay until a later pass` and stops here.
2. Drain `agentihooks-swarm.service`, chosen by where the retiring process runs:
   - **Outside the unit** (the scheduler tick, a swarm start, a wait pass): `systemctl --user stop` (up to
     120 seconds), then `systemctl --user kill --kill-who=all` with SIGTERM, polling `TasksCurrent` each second for
     30 seconds, then the same with SIGKILL for 10 seconds.
   - **Inside the unit** (a tick the old timer started, found through `/proc/self/cgroup` on cgroup v1 or v2): the
     tick cannot stop its own unit, so it signals every other live member of the unit's `cgroup.procs`, SIGTERM
     for 30 seconds, then SIGKILL for 10. It never signals itself or its parents.
3. When the group is empty, both unit files are deleted and systemd is reloaded. Otherwise the pass prints
   `the agentihooks-swarm service group did not empty (<n> processes left); its unit files stay until a later pass`,
   where `<n>` is `unknown` when the group could not be read, and the next pass retries.

The scheduler cron is registered even when the drain fails. The timer is already disabled by then, and the cron is
the only tick left; skipping it would stop every tick, as on 18 October. A survivor of the failed drain cannot run
beside a new tick: new code takes the machine lock, and the next tick reaps an old one at any age.

#### Check one tick per machine

All of these only read.

```bash
# The machine tick lock file and the pid that last took it (local Redis; other endpoints use a hashed subfolder)
ls ~/.cache/agentihooks/scheduler/swarm-tick.lock ~/.cache/agentihooks/scheduler/*/swarm-tick.lock 2>/dev/null
cat ~/.cache/agentihooks/scheduler/swarm-tick.lock; echo

# Every machine wide tick and scheduler holder now running, with parent and age in seconds; at most one tick
# per runtime folder, and a holder only as the parent of that tick
ps -eo pid,ppid,etimes,args | grep -E "swarm tick$|scripts.swarm.scheduled_tick" | grep -v grep

# Refused starts and reaped leftovers in the last hour: timer ticks write to the unit, scheduled ticks to the user
# journal through systemd-cat, and holders without systemd-cat to swarm-tick.log
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1h" --until now --no-pager \
  | grep -E "another swarm tick|reaped leftover"
TZ=UTC journalctl --user --since "-1h" --until now --no-pager | grep -E "another swarm tick|reaped leftover"
grep -E "another swarm tick|reaped leftover" ~/.cache/agentihooks/scheduler/swarm-tick.log

# Drain results of recent retire attempts
journalctl --user --since "-1h" --no-pager | grep -E "agentihooks-swarm (timer could not|service group did not)"
```

A `reaped leftover` line right after a timer retire or an upgrade is expected: it is a tick the old service left.
The same line on every pass means something keeps starting ticks outside the lock.

| Symptom | Cause | Fix |
|---|---|---|
| `another swarm tick is running on this machine` once in a while | A tick pass ran past the next firing, or the timer and the cron fired together while the timer stays. | Expected. The next free firing ticks. |
| `another swarm tick is running on this machine` on every pass | One tick holds the lock without finishing. | Find it with the `ps` line above. A scheduled tick is stopped by its holder after 9 minutes (SIGTERM, then SIGKILL 90 seconds later); a tick started by hand is not, so end it by its pid. |
| `reaped leftover swarm tick process` on every pass | A process outside the lock keeps starting ticks, such as a loop or an old checkout. | Read the reaped command line and the parent with `ps -o ppid= -p <pid>` while it runs, and stop that caller. |
| A tick of a scratch Redis was not reaped by the installed tick | It resolves to another scheduler runtime folder. | Expected: each Redis endpoint has its own lock and reaper. |
| `service group did not empty` on several passes | A member of the old service ignores SIGKILL, for example stuck in uninterruptible I/O, or the group could not be read. | Run `systemctl --user status agentihooks-swarm.service` and end the process listed there. The timer stays disabled, and the next pass retires the unit files. |
| `the agentihooks-swarm timer could not be disabled` | The user bus is down or `systemctl` is missing. | Restore the user systemd session; the next install pass retries. |

**Tests and runs.** `tests/swarm/test_machine_tick_lock.py` pins that a second tick start exits while one holds the
lock, that the holder hands its locked descriptor to the tick, that a descriptor not open on the lock file is refused
while the holder runs, that the tick reaps and records leftovers before it ticks, and
`test_two_concurrent_tick_starts_run_one_at_a_time`. `tests/swarm/test_tick_reaper.py` pins the match rules, including
`test_a_planted_leftover_tick_is_reaped_and_recorded_without_touching_its_group`,
`test_a_leftover_that_ignores_terminate_is_killed`, `test_a_tick_of_another_swarm_redis_is_never_a_leftover` and
`test_the_reaping_tick_spares_itself_and_its_ancestors`. The timer install tests pin both drains, including
`test_a_tick_running_inside_the_tick_service_ends_the_rest_of_its_group_but_not_itself` and
`test_an_unreadable_own_group_keeps_the_units`. Delivered by
[pull request 4732](https://github.com/the-cloud-clockwork/agentihooks/pull/4732), closing
[issue 4667](https://github.com/the-cloud-clockwork/agentihooks/issues/4667). Red: the tests only commit,
[run 39209570508](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39209570508), where the lock and
reaper tests failed to import and three retire tests failed. A scratch proof on a scratch Redis namespace ran two
concurrent tick starts one at a time and reaped a planted leftover tick aged 62 seconds with SIGTERM while sparing a
tick of another Redis. On scratch transient user units, a leftover that ignored SIGTERM was killed at 31 seconds, and
a drain run from inside its own unit killed its sibling and left the unit ending `Result=success`.

#### The wait pass guard

`agentihooks swarm waits`, run by `agentihooks-swarm-waits.timer` every 15 seconds, guards the scheduled tick before
it checks any wait:

1. **Recycle a stale supervisor.** When the supervisor's record (`supervisor.json` in the scheduler runtime folder)
   names no code, another checkout than the installed one, or another git revision than the installed one, the pass
   prints `recycling the scheduler supervisor: <why>` and sends it SIGTERM, then waits up to 30 seconds for its lock
   to free. See [Supervisor recycle](#supervisor-recycle).
2. **Start a missing supervisor.** With no supervisor holding the machine lock, it starts one from the installed
   code. A supervisor that died is back within 15 seconds. It keeps running after the pass ends; see
   [The supervisor outlives the wait pass](#the-supervisor-outlives-the-wait-pass).
3. **Restore the timer while delivery is unproven.** When the tick units on disk are current and the timer is
   enabled, nothing changes. Otherwise it runs the same install as above, which writes and enables the timer.
4. **Retire the timer once the new supervisor proves itself.** When delivery is proven, the timer units are still on
   disk, no process is left in the tick service group and the latest delivery happened after the current supervisor
   started, it runs the install, which retires the timer.

A guard that cannot enable the timer prints
`warning: the scheduled swarm tick guard could not enable the swarm tick timer`; one that raises prints
`the scheduled swarm tick guard failed: <error>`. In both cases the pass goes on and checks the waits. The pass
refuses to run at all from outside the installed agentihooks:
`the wait pass refused to run: this run comes from <running>, not the installed agentihooks at <installed>`.

The `agentihooks-tick-watch` service is a second, independent restart path: while a swarm's tick is stale it stops
the supervisor and registers the tick again from the installed code (see
[Tick heartbeat and stale watcher](#tick-heartbeat-and-stale-watcher)). The wait pass acts within 15 seconds of a
dead supervisor; the watcher acts once the tick has been stale for 10 minutes.

#### Supervisor recycle

A supervisor keeps the root and code it loaded at start. Before this guard, a supervisor started from the main
checkout, a worktree or an older revision kept running after an install until someone restarted it by hand. On
19 October a supervisor started at 05:27 UTC was still running twelve hours later, after the tick delivery record
had merged and been installed; its old code never wrote the record, so the systemd timer and the Doctor finding
stayed up.

**The supervisor record.** When a supervisor takes its machine lock it writes `supervisor.json` in the scheduler
runtime folder:

```json
{"pid": 41237, "root": "/home/me/.local/share/agentihooks", "revision": "6a3cc6a66...", "started": 1792736201.5}
```

`root` is the checkout or `site-packages` folder the supervisor's code was loaded from, `revision` is the build its
runner started from (see [The build the scheduler follows](#the-build-the-scheduler-follows)), first read before the
lock is taken, and `started` is the time the lock was taken or the runner moved to a new build. The guard trusts the record only while its `pid` matches the pid in `supervisor.lock`; a missing,
unreadable or mismatched record counts as no record.

**When it recycles.** Each wait pass compares the lock holder with the installed agentihooks and recycles it on the
first reason that applies:

| Reason printed after `recycling the scheduler supervisor:` | Meaning |
|---|---|
| `the scheduler supervisor <pid> left no record of the code it loaded` | No usable record: a supervisor from code older than this guard, or a record from another process. |
| `the scheduler supervisor <pid> runs <root>, not the installed <installed>` | The supervisor runs another checkout. Both paths are resolved, so a symlink to the installed root counts as installed. |
| `the scheduler supervisor <pid> loaded revision <loaded>, not the installed revision <current>` | Same root, but the installed checkout moved on since the supervisor started, or the supervisor of an installed package names no build. A package supervisor that names its build moves its runner itself and is left alone. |

No lock holder, or a holder that matches root and revision, is left alone.

**Drain without dropping a tick.** The pass sends SIGTERM to the supervisor. The supervisor stops its runner, and the
runner finishes the dispatch pass it is in before it exits; it starts no new pass. The wait pass then polls the
supervisor lock once a second for up to 30 seconds. When the lock frees, the same pass starts a supervisor from the
installed code (step 2 above). Scheduled entries live in Redis, not in the supervisor, so a minute that falls due
while no runner is up stays due and fires once on the restarted runner's first pass. A supervisor that still holds
its lock after 30 seconds is left running and the pass prints
`the scheduler supervisor <pid> still holds its lock; the next wait pass tries again`; the recycle repeats every
15 seconds until it succeeds. A runner in the middle of a long dispatch can outlast the first 30 seconds, so one
such line before the next recycle is normal.

**Retiring the timer again.** While a stale supervisor ran, the timer was restored (step 3). The guard retires it
only when the latest scheduled delivery happened at or after the running supervisor's `started` time, so the
delivery has to come from the restarted supervisor, not from the one that was recycled. The tick service group must
also be idle. The Doctor `scheduled-tick/<hostname>` finding clears on that same delivery.

**Number.** Time a foreign or stale supervisor stays up after detection: unbounded before this guard (the twelve
hour case above), one wait pass after it, drained within 30 seconds or on a following pass. Then one scheduled minute later the new
supervisor proves delivery, and the next wait pass retires the timer.

Check a recycle on a live machine, read only:

```bash
# The running supervisor's record against the installed checkout. A Redis endpoint other than the
# local default keeps its record in a hashed subfolder; the newest record is the live one.
ls -t ~/.cache/agentihooks/scheduler/supervisor.json ~/.cache/agentihooks/scheduler/*/supervisor.json \
  2>/dev/null | head -1 | xargs cat
PY="$(dirname "$(readlink -f "$(command -v agentihooks)")")/python"
INSTALLED="$("$PY" -c 'from scripts.install import install_root; print(install_root())')"
echo "$INSTALLED"; git -C "$INSTALLED" rev-parse HEAD

# Recycles and drain timeouts on recent wait passes
journalctl --user -u agentihooks-swarm-waits.service --since "-1h" \
  | grep -E "recycling the scheduler supervisor|still holds its lock"
```

After a recycle, `supervisor.json` names a new `pid`, the installed root, the installed revision and a `started`
time inside the window of that log line.

#### The build the scheduler follows

The supervisor reads its build once a second, names it as `revision` in `supervisor.json` and starts its runner again
when it changed. `scripts.scheduler.service.build` reads it:

| The code runs from | Build | Empty when |
|---|---|---|
| A checkout | `git rev-parse HEAD` | git fails |
| A `site-packages` or `dist-packages` folder | `vcs_info.commit_id` in `direct_url.json` of the package, else its version | No single `agentihooks-*.dist-info` folder holds an `INSTALLER` file. The installer writes that file after every other one, so a package that is being replaced has no build. |

An empty build never moves a runner. For an installed package three more rules hold:

- **The new build answers first.** The supervisor runs `python -m scripts.scheduler.service probe` from the new
  package. The old runner goes on until that probe reads the scheduler entries, or its credential is refused, and the
  build still reads the same. A probe that fails is tried again after 30 seconds.
- **No runner starts from half a package.** When the runner ends during an update, the next one waits for a whole
  package. After 300 seconds without one the supervisor ends with `PackageGone`, and the next `ensure_running` call or
  its unit starts it from what is installed then.
- **A supervisor that names no build is replaced.** Code from before 26 December 2026 leaves `revision` empty on a
  package and can never notice an update. The first `ensure_running` call from the installed package, which
  `agentihooks init` makes in every update, starts a successor. It prints `the scheduler supervisor <pid> takes over
  from supervisor <pid>, which names no build`, sends the old one SIGTERM and waits for its lock as long as its pass
  runs. The `successor` lock lets one wait at a time.

The runner that is told to stop finishes the pass it is in, so a timer that fires is neither cut off nor fired twice.
On 25 December the automation machine still ran the scheduler of 23 December after three updates
([issue 16931](https://github.com/the-cloud-clockwork/agentihooks/issues/16931)). `tests/scheduler/test_package_build.py`
pins the rules, one test with the real processes; the fresh session check is `timer-service-package-build`.

#### A supervisor started off the installed code exits with its starter

Any long running process that waits between passes or connects to the scheduler for a command calls `ensure_running`. When a
Redis URL is configured (`REDIS_URL`, `AGENTIHOOKS_HIVE_REDIS_URL` or `AGENTIHOOKS_SWARM_REDIS_URL`) and no supervisor
holds the machine lock, it starts a detached scheduler supervisor, logging to `scheduler.log` in the runtime folder.
A ledger server, tick or command run from a worktree or a scratch copy, such as a scratch ledger server proof, reaches
it through its waits. Before this change that
supervisor and its runner outlived the proof: two proofs on 19 October at 10:32 and 14:35 UTC still had their
supervisor and runner running a day later, each with its own runtime folder (a scratch Redis endpoint gets its own
hashed subfolder of the scheduler cache). The recycle above never reached them, because it only checks the lock holder
of the installed scheduler's runtime folder.

**Who is tied.** `ensure_running` compares the root the scheduler code was loaded from with the installed agentihooks
(the package folder where a package is installed, else `install_root()`, the editable checkout recorded in the package
metadata). Both paths are resolved, so a symlink to the installed root counts as installed. A linked git worktree never
does. On a hive agentihooks is a package, and until 28 December 2026 every worktree there counted as installed: thirty
supervisors of drills outlived their worktree on one hive.

| Caller loaded from | Supervisor environment |
|---|---|
| The installed agentihooks | `AGENTIHOOKS_SCHEDULER_STARTER` is removed, even when the caller inherited it. The supervisor is untied and keeps outliving the short lived hooks and commands that start it. |
| Any other checkout (worktree, scratch copy, proof home) | `AGENTIHOOKS_SCHEDULER_STARTER` is set to the pid of the process that called `ensure_running`. |

The variable is set by `ensure_running` alone; never set it by hand. An empty or missing value means untied.

**When a tied supervisor exits.** A tied supervisor checks once a second whether its parent pid is still its
starter. When the starter exits, the supervisor is reparented (to `systemd --user` or init) and the check fails:

- While its runner runs, it terminates the runner, waits for it to exit and returns, releasing the supervisor lock.
- Between runners (the runner exited and would be restarted), it returns without starting another.

So a tied supervisor and its runner are gone within about one second of their starter. An untied supervisor ignores
its parent and only stops on SIGTERM or SIGINT, as before.

**Two proofs that share one supervisor.** Two scratch processes on the same Redis endpoint share one runtime folder
and so one supervisor, tied to whichever started it. When that starter exits, the other proof's wait would hang with
no runner to fire its wake. A process timer wait therefore never blocks longer than 30 seconds (`RECHECK_S`): each
empty wait calls `ensure_running` again, which starts a supervisor tied to the waiting process when none holds the
lock. The scheduled wake lives in Redis, so it fires on the new runner's first pass. A wait given its own timeout
rechecks at its deadline instead when that comes sooner.

**Limits.**

- The runtime folder of a tied supervisor stays on disk after it exits; only the process ends. Its `supervisor.json`
  then names a gone pid, and nothing treats it as a holder because the lock is free.
- The starter is the process that called `ensure_running`, not the shell that launched it. A short lived command run
  from a worktree starts a supervisor that ends when that command ends, so its scheduled entries wait in Redis until
  a supervisor is running again.
- A supervisor already running from code older than this change carries no starter and is not tied; end it by hand.

Check on a live machine, read only:

```bash
# Every scheduler supervisor and runner with its parent and age in seconds
ps -eo pid,ppid,etimes,args | grep -E "scripts.scheduler.service (supervise|run)" | grep -v grep

# The checkout each supervisor runs from; only the installed checkout should remain
for pid in $(pgrep -f -- "-m scripts.scheduler.service supervise$"); do
  echo "$pid $(readlink "/proc/$pid/cwd")"
done

# Every runtime record, and whether its pid still runs
for record in ~/.cache/agentihooks/scheduler/supervisor.json ~/.cache/agentihooks/scheduler/*/supervisor.json; do
  [ -f "$record" ] || continue
  pid="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["pid"])' "$record")"
  if [ -d "/proc/$pid" ]; then state=running; else state=gone; fi
  echo "$record $pid $state"
done
```

A supervisor inside a hive container has no readable `cwd` from the workstation; its parent is the hive's
`agentihooks controller run`.

**Number.** Supervisors from a worktree or scratch copy still running after their starter exited: two on 20 October,
from the 19 October proofs. On 23 October at 15:57 UTC the workstation ran two supervisors: one from the installed
checkout under `systemd --user` and one inside a hive container. Both 19 October runtime folders remained on disk with
no process, and the records of two worktree supervisors from 20 October named pids that no longer ran.

**Tests and runs.** `tests/scheduler/test_service.py` pins that only a supervisor off the installed code gets the
starter variable (and that an inherited one is dropped for the installed code), that `installed()` compares the
loaded root with `install_root()`, and that a tied supervisor stops its runner, or ends between runners, once its
parent changes. `tests/scheduler/test_process_timer.py` pins that a wait calls `ensure_running` when it
starts and every thirty seconds after. Delivered by
[pull request 5228](https://github.com/the-cloud-clockwork/agentihooks/pull/5228), closing
[issue 5225](https://github.com/the-cloud-clockwork/agentihooks/issues/5225). Red: Proofs run
[39410168496](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39410168496) on the tests only commit, 6 failed
(the new tests). Green: Proofs run
[39410579532](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39410579532), 635 passed across
`tests/scheduler` and every `ensure_running` consumer test.

#### One supervisor per store of a machine

The timers of a machine lie in one store, whatever home folder a process runs with, while the runtime folder and its
machine lock lie below `HOME`. So a supervisor also takes a store lock, a file in
`~/.cache/agentihooks/scheduler/stores` below the home of the account. Its name comes from the NATS servers, the host
name, the hive member and the key prefix, and in a local deployment from `AGENTIHOOKS_HOME`.

- A supervisor that finds the store lock held prints `scheduler supervisor of this store is already running` and exits 2.
  `ensure_running` starts none then.
- The system releases the lock when its holder dies, so the next supervisor takes the place at once.
- Another NATS server, member or key prefix is a separate store with a supervisor of its own. A store in the memory of
  one process takes no lock.
- The supervisor of the scheduler unit drains a holder from any home folder before it takes the lock.

`agentihooks init` with a `HOME` that is not the home of the account leaves the reinstall, cleanup and login timers of
the machine as they are and says so. `tests/scheduler/test_one_per_store.py` and
`tests/lifecycle/test_private_home_install.py` pin this. Issue
[17494](https://github.com/the-cloud-clockwork/agentihooks/issues/17494).

#### The supervisor outlives the wait pass

A wait pass is one start of the oneshot `agentihooks-swarm-waits.service`. The supervisor the pass starts in step 2,
after a recycle or a crash, is a child of that pass and stays in the unit's control group, although it runs in its
own session. The ticks it dispatches join the same group. The unit therefore sets `KillMode=process`:

```ini
[Service]
Type=oneshot
Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin
EnvironmentFile=-%h/.agentihooks/.env
ExecStart="<installed agentihooks>" swarm waits
TimeoutStartSec=120
KillMode=process
```

When the pass ends, systemd stops only its main process, `agentihooks swarm waits`. The supervisor, its runner and
any tick in flight keep running, and later passes find the supervisor holding its lock and leave it alone. On a
workstation with the scheduler unit installed, the pass starts that unit instead and no supervisor joins the waits
group; see [The scheduler runs in its own user unit](#the-scheduler-runs-in-its-own-user-unit).

Without the setting, systemd's default `KillMode=control-group` sent SIGTERM to every process in the group at the end
of each pass. Every main checkout sync moved the installed revision, the next pass recycled the supervisor, started
a new one inside its own group, and killed it, with the tick in flight, when that pass ended. Each later pass
started another supervisor and killed it again, until a process outside the unit started the scheduler. A killed
tick logs `the swarm tick stopped by the service; released <n> held tick locks`. On 20 October from 04:30 to
09:30 UTC all 15 such ticks started 2 to 10 seconds after a wait pass began and stopped 0.07 to 0.22 seconds before
that pass finished; the syncs at 05:09, 05:43 and 07:37 UTC left the Doctor tick stale for 10.7, 19.8 and
33.7 minutes.

**Older installs.** A unit written before the setting existed is migrated without a manual step. Every host tick
calls `timer.reconcile`, which compares each installed swarm unit with the text the installed code expects. A waits
service without `KillMode=process` differs, so the tick rewrites the unit file and runs
`systemctl --user daemon-reload`; the next wait pass runs under the new setting. A run from a git worktree refuses
to touch the shared units, so the rewrite comes only from the installed agentihooks. A workstation in distributed
mode that runs only a master spoke has no waits service at all.

**Number.** Ticks stopped by the service per sync and stale minutes per sync, over the syncs after the fix,
against the figures above. After the fix merged on 20 October at 11:10 UTC, the journal held no
`stopped by the service` line from 11:11 UTC on 20 October to 15:32 UTC on 23 October, while wait passes logged
156 recycles in the same window.

Check it on a live machine, read only:

```bash
# The installed unit carries the setting
systemctl --user show -p KillMode agentihooks-swarm-waits.service

# The supervisor sits in the waits unit's group and survives its passes
ls -t ~/.cache/agentihooks/scheduler/supervisor.json ~/.cache/agentihooks/scheduler/*/supervisor.json \
  2>/dev/null | head -1 | xargs cat
cat /proc/<pid from supervisor.json>/cgroup
systemctl --user status agentihooks-swarm-waits.service --no-pager

# Ticks killed by a service stop in a window. journalctl reads --since and --until in local time, so set TZ
# to give the window in UTC
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "<YYYY-MM-DD HH:MM:SS>" --until "<YYYY-MM-DD HH:MM:SS>" \
  --no-pager | grep -c "stopped by the service"

# Recycles in the same window, so a zero above covers syncs that did happen
TZ=UTC journalctl --user -u agentihooks-swarm-waits.service --since "<YYYY-MM-DD HH:MM:SS>" \
  --until "<YYYY-MM-DD HH:MM:SS>" --no-pager | grep -c "recycling the scheduler supervisor"
```

The first command prints `KillMode=process`. The cgroup line ends in `agentihooks-swarm-waits.service`, and
`systemctl status` lists the `scheduler.service supervise` and `run` processes under the unit's `CGroup` while the
supervisor's `started` time is older than the current pass. A supervisor listed there is expected and is not a
leftover of a failed pass.

Two tests pin the behaviour, both in the timer install tests.
`test_wait_checks_have_a_separate_short_timer_and_service` asserts the unit text carries `KillMode=process`, and
`test_a_wait_service_without_kill_mode_process_is_rewritten_and_reloaded` removes the line from an installed unit
and asserts that `timer.reconcile` writes it back and reloads systemd. Red on the old code:
[run 39405257992](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39405257992); green on the fix:
[run 39405362274](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39405362274).

| Symptom | Cause | Fix |
|---|---|---|
| `systemctl --user show -p KillMode agentihooks-swarm-waits.service` prints `KillMode=control-group` | The unit file predates the setting and no host tick has run the installed code since. | Wait for the next scheduled pass; the tick rewrites the unit. When it persists, read the tick journal for `the swarm user services could not be installed or enabled`. |
| `stopped by the service` ticks a few seconds into each wait pass, right after a `recycling the scheduler supervisor` line | The waits service still runs with the old kill mode. | Check the setting as above. A hand edited unit is replaced on the next tick, so fix the unit text in `timer.units`, never on disk. |
| `systemctl --user stop agentihooks-swarm-waits.service` leaves the supervisor running | Stopping the unit stops only its main process under `KillMode=process`. | Expected: the supervisor is meant to outlive every pass, so stopping the waits unit does not stop the scheduler. |

#### The scheduler runs in its own user unit

`KillMode=process` keeps a waits pass from killing the supervisor it started, but the supervisor still lived in the
control group of whichever unit called `ensure_running` first. On 29 October a systemd reload removed the swarm tick
unit and the live supervisor ran inside the `agentihooks-swarm-waits.service` group, later inside
`agentihooks-hive.service`; a restart of either unit took the scheduler and the tick with it, and the main swarm
finished no pass for over 28 minutes. Since
[pull request 8658](https://github.com/the-cloud-clockwork/agentihooks/pull/8658) the scheduler has a user unit of its
own, so restarting, reloading or stopping any unit that starts it leaves the tick running.

**The unit.** Every install of the swarm services (`swarm <id> start`, `master up`, `take-master` and each host tick
through `timer.reconcile`) writes and enables `agentihooks-scheduler.service` with `systemctl --user enable --now`,
beside the waits, tick watch, inbox waker and quota prober units. The text comes from `timer.units`:

```ini
[Unit]
Description=agentihooks scheduler, apart from the units that start it

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
Environment=AGENTIHOOKS_SCHEDULER_UNIT=1
Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin
EnvironmentFile=-%h/.agentihooks/.env
ExecStart="<installed python>" -m scripts.scheduler.service supervise
Restart=always
RestartSec=5
RestartPreventExitStatus=2 4
KillMode=process

[Install]
WantedBy=default.target
```

- `ExecStart` names the Python interpreter of the installed agentihooks.
- `Restart=always` brings a supervisor that exits or is recycled back after five seconds.
- `RestartPreventExitStatus=2 4`: a supervisor that finds the machine lock held prints
  `scheduler supervisor is already running` and exits 2, and systemd does not restart it in a loop. The next
  `ensure_running` call starts the unit again.
- Exit 4 means the state store refused the scheduler's credential: a refused login (redis `AuthenticationError`) or
  an ACL denial (`NoPermissionError`). The runner prints
  `scheduler stops: the state store refused its credential (<error>: <text>)` and exits 4 on that pass, in any swarm.
  Its supervisor prints `the scheduler supervisor <pid> stops: its state store refused its credential`, starts no
  new runner, leaves a `refused` file in its runtime folder and exits 4, and systemd leaves it stopped. A timeout or a
  dropped connection still gets a new pass every second. While the `refused` file stands, every `ensure_running`
  call, the 15 s `swarm waits` pass included, first runs `python -m scripts.scheduler.service probe` with its own
  environment, which reads the scheduler entries past the ping and exits 4 when that read is refused. A refused,
  timed out or failed probe starts nothing; the first accepted probe removes the file and starts the unit again.
  A supervisor that starts, a hand start included, removes the file as well.
- Exit 3 means a proof swarm's runner stopped because its state store did not answer for 300 seconds. Its supervisor
  prints `the scheduler supervisor <pid> stops: its state store did not answer`, starts no new runner and exits 3.
  Exit 3 is not in `RestartPreventExitStatus`, so systemd restarts the supervisor as it does after any other exit.
- `AGENTIHOOKS_SCHEDULER_UNIT=1` tells the supervisor that systemd started it. Only the unit sets it; never set it by
  hand.
- [Workstation tick retirement](#workstation-tick-retirement) keeps this unit: a workstation whose swarms are all
  served in Anton still runs its scheduler.

**The runtime folder mark.** A supervisor started with `AGENTIHOOKS_SCHEDULER_UNIT` set loads the
`~/.agentihooks/*.env` files, so it resolves the same scheduler runtime folder as the commands that call it, creates
the folder when missing and writes a file named `agentihooks-scheduler.service` into it, before it takes the machine
lock. A supervisor started any other way writes no mark.

**Taking over.** A supervisor started by the unit first drains a lock holder started outside it: it prints
`the scheduler unit takes over from supervisor <pid>, started outside it`, sends that supervisor SIGTERM and waits
up to 30 seconds for the lock. When the holder still has the lock after that, it prints
`the scheduler supervisor <pid> still held its lock after 30 seconds` and exits 2.

**How callers start it.** `ensure_running` runs when a process waits on a scheduler timer, connects to the scheduler
for a command, or a wait pass finds no supervisor (step 2 of [The wait pass guard](#the-wait-pass-guard)). With no
supervisor holding the lock it chooses:

| Runtime folder holds the mark, and `~/.config/systemd/user/agentihooks-scheduler.service` exists | `systemctl --user start --no-block agentihooks-scheduler.service` | Result |
|---|---|---|
| Yes | Exits 0 | The unit starts the supervisor; no child is spawned. |
| Yes | Exits non zero, raises, or takes over 30 seconds | A detached child supervisor is spawned, as before the unit existed. |
| No | Not run | A detached child supervisor is spawned. |

A scratch ledger proof or any caller on another Redis endpoint has its own runtime folder without the mark, so it
still spawns its own child, tied to its starter as described in
[A supervisor started off the installed code exits with its starter](#a-supervisor-started-off-the-installed-code-exits-with-its-starter).

Check it on a live machine, read only:

```bash
systemctl --user is-enabled agentihooks-scheduler.service       # enabled
systemctl --user is-active agentihooks-scheduler.service        # active
systemctl --user show -p MainPID,Restart,KillMode agentihooks-scheduler.service

# The supervisor's control group names the scheduler unit, not the waits or hive unit
cat "/proc/$(systemctl --user show -p MainPID --value agentihooks-scheduler.service)/cgroup"

# The mark in the runtime folder; a non default Redis endpoint keeps it in a hashed subfolder
ls ~/.cache/agentihooks/scheduler/agentihooks-scheduler.service \
  ~/.cache/agentihooks/scheduler/*/agentihooks-scheduler.service 2>/dev/null

# Take overs, stops and restarts of the unit
TZ=UTC journalctl --user -u agentihooks-scheduler.service --since "-1h" --until now --no-pager \
  | grep -E "takes over|still held its lock|stops on|already running"

# Finished tick passes after a restart of the waits unit
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-15min" --until now --no-pager | tail -20
```

The cgroup line ends in `agentihooks-scheduler.service`. A restart of `agentihooks-swarm-waits.service` or
`agentihooks-hive.service` leaves the scheduler's `MainPID` unchanged, and tick passes keep finishing.

Tests: `tests/scheduler/test_service.py` pins that a folder the unit owns starts the unit instead of a child, that a
failed or raising `systemctl` start falls back to a child, that a folder missing the mark or the unit file spawns a
child, and that only a supervisor started by its unit writes the mark, creating the folder when needed.
`tests/swarm/test_timer_install.py` pins the unit text and that `timer.ensure` writes and enables it. Red: Proofs run
[40832818662](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40832818662) on the tests only commit,
the new seam tests failing. Green: Proofs run
[40834075702](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40834075702) across `tests/scheduler` and
`tests/swarm`. Issue [8631](https://github.com/the-cloud-clockwork/agentihooks/issues/8631).

| Symptom | Cause | Fix |
|---|---|---|
| The tick stops when `agentihooks-swarm-waits.service` or `agentihooks-hive.service` restarts | The supervisor runs as a child in that unit's group: the scheduler unit is missing or was never started | Run `agentihooks swarm tick` once from the installed agentihooks, or wait for the next host tick; `timer.reconcile` writes and enables the unit |
| `agentihooks-scheduler.service` is inactive with exit status 4 and `scheduler.log` names a refused credential | The scheduler's Redis user was removed, its password changed or its ACL denies a scheduler command | Fix the credential or ACL behind the scheduler's Redis URL in `~/.agentihooks/.env`; the next `swarm waits` pass probes the scheduler entries, removes the `refused` file in the scheduler runtime folder and starts the unit |
| `agentihooks-scheduler.service` is inactive with exit status 2 | Another supervisor held the machine lock past the 30 second take over | The next wait pass starts the unit again; when it repeats, list supervisors with the `ps` check in [A supervisor started off the installed code exits with its starter](#a-supervisor-started-off-the-installed-code-exits-with-its-starter) |
| The unit is active but `scheduler.log` keeps getting new supervisors | The runtime folder has no mark, so callers spawn children: the unit's supervisor resolves another folder | Keep the Redis settings in `~/.agentihooks/.env`, which the unit loads, rather than only in a shell profile |

#### The Doctor finding

Every Doctor detection pass runs the `scheduled tick` detector, timed as the `doctor.scheduled tick` step (see
[What one timer step does](#what-one-timer-step-does)). While delivery is not proven it raises one finding for the
machine:

| Field | Value |
|---|---|
| id | `scheduled-tick/<hostname>` |
| summary | `the scheduler has not proven the swarm tick, so the systemd timer stays` |
| evidence | the reason from the table above |
| threshold | `a swarm tick delivered by the installed code within the last 690 seconds` |
| measure | `1` |

It raises nothing once a fresh delivery from the installed code is recorded. Judge it like any Doctor finding.
Right after an install or upgrade, a finding with `no scheduler has delivered a swarm tick yet` or a foreign root
is expected until the next scheduled pass is delivered.

#### Inspect the guard

All of these only read.

```bash
# Empty output means proven; otherwise the reason the timer stays
PY="$(dirname "$(readlink -f "$(command -v agentihooks)")")/python"
"$PY" -c 'from scripts.swarm import timer; print(timer.undelivered() or "proven")'

# Is the systemd tick timer still installed and enabled?
systemctl --user list-timers 'agentihooks-*' --no-pager
systemctl --user is-enabled agentihooks-swarm.timer

# Which code the scheduler supervisor runs, and since when (local Redis; other endpoints use a hashed subfolder)
cat ~/.cache/agentihooks/scheduler/supervisor.json

# What the guard did on recent wait passes
journalctl --user -u agentihooks-swarm-waits.service --since "-1h" | grep -E "timer stays|recycling|tick guard"
```

On a proven machine the first command prints `proven`, `list-timers` shows `agentihooks-swarm-waits.timer` and
no `agentihooks-swarm.timer`, and `is-enabled` reports that the unit file is missing.

#### Troubleshooting the scheduled tick

| Symptom | Cause | Fix |
|---|---|---|
| `the agentihooks-swarm timer stays` on every pass after an install | The scheduler has not delivered a tick since the install. | Wait one scheduled minute. When it persists, read `scheduler.log` and `swarm-tick.log` in the scheduler runtime folder for the failed delivery. |
| Evidence names a foreign root | The supervisor started from a worktree or an older checkout. | The next wait pass recycles it. When it stays, check `systemctl --user status agentihooks-swarm-waits.timer`. |
| `still holds its lock` on many passes in a row | The supervisor or its runner does not exit on SIGTERM. | Read `scheduler.log` in the scheduler runtime folder for the runner's last pass. The timer stays, so ticks continue meanwhile. |
| `recycling the scheduler supervisor` on every pass with a new pid each time | The installed checkout moves between passes, or git cannot read its revision. | Run `git -C <installed root> rev-parse HEAD`; an empty or failing result makes every recorded revision differ. |
| Evidence says the last tick was delivered hundreds of seconds ago | The cron stopped firing, every tick failed, or the supervisor died. | The wait pass starts a supervisor and restores the timer, so ticks continue. Read `swarm-tick.log` for the failing tick. |
| `could not be read` evidence | Redis is down for the scheduler. | The timer stays until Redis answers and the record proves delivery. |
| A supervisor from a worktree or scratch copy runs after its proof ended | It was started by code older than the starter tie, or its starter is still running. | Find its parent with `ps -o ppid= -p <pid>`. A live starter is expected; otherwise stop the supervisor by hand. See [A supervisor started off the installed code exits with its starter](#a-supervisor-started-off-the-installed-code-exits-with-its-starter). |
| A scratch proof's wait takes up to 30 seconds longer than its delay | The supervisor it shared was tied to another proof that exited. | Expected: the next recheck starts a supervisor tied to the waiting proof, and the wake fires on its first pass. |
| `the scheduled swarm tick guard failed: OSError: …` | `systemctl` is missing or the user bus is down. | The waits keep running but nothing guards the tick. Restore the user systemd session. |

### Tick lock holder record

The tick lock is the Redis key `tick-lock` of the swarm, set for ten minutes. A running tick extends it to ten
minutes again before every step; a rename does not extend it, so a rename that runs past ten minutes loses the lock.
Its value is a holder record, a JSON object written by whoever takes the lock:

```json
{"epoch": 7, "token": "4f1c...", "host": "<boot id>:pid:[4026531836]", "pid": 41237, "start": "8812345"}
```

`epoch` is the controller lease epoch, `token` is random per take, `host` joins the machine's boot id with the
taker's process namespace, and `pid` and `start` name the process and its start time from `/proc`. Only the holder
whose record matches exactly can extend or release the lock, so a holder that lost its lock never deletes another's.

A take succeeds when the key is empty, holds a record from another lease epoch, or holds a record of the same epoch
whose holder is dead. A holder on the taker's `host` is dead when its process is gone, a zombie, or a different process
with a reused pid (another start time). A holder that ran in a pod also names that pod in a `pod` field: a taker in
another pod judges it dead when the cluster no longer has that pod, has another one under its name, or shows it or its
container ended. For that the taker's service account needs `get` on pods in the holder's namespace; without it the
holder is never judged dead. Any other record from another host or pid namespace, a record missing `pid` or `start`,
and a bare token that is not a JSON record are never judged dead either; they block until the key expires, ten minutes
after the holder's last extension. A take that races another write on the
key gets no lock; one that races a change of the controller lease fails with `the controller lease is stale`.

`agentihooks swarm tick` and `agentihooks swarm rename` take the lock the same way. Each first acquires the
controller lease for this hive (the hive id from `scripts.swarm.commands.hive_id`: the hive membership, else
`SWARM_HIVE_ID`, else the seeded registry id, else the hostname), then takes the tick lock with its own holder record,
and releases it with its own token when it ends. A tick or rename killed mid run, by `kill -9`, a closed terminal or
an out of memory kill, costs no wait: the next tick of this hive on the same machine gets the same lease epoch back
while the lease is live and sees the dead holder, or gets a new epoch after the lease expired; either way it takes the
lock at once.

A tick prints each action as `<id>: <action>` on stdout and ends normally; a rename fails with the error, and
`agentihooks swarm rename` exits 1 with it on stderr after the swarm id
(`swarm: <id>: swarm <id>: another tick or rename is running`).

| Situation at take | `swarm tick` output | `swarm rename` error |
|---|---|---|
| Another hive holds the controller lease | `the swarm belongs to another hive` | `swarm <id>: belongs to another hive` |
| A live tick or rename holds the lock in this epoch | `another tick is running` | `swarm <id>: another tick or rename is running` |
| A killed tick or rename of this hive left the lock on this machine | takes it at once | takes it at once |
| A controller pod that is gone left the lock, and this controller may read pods in its namespace | takes it at once | takes it at once |
| A holder on another machine, or a bare token, holds it in this epoch | `another tick is running` until the key expires | `swarm <id>: another tick or rename is running` until the key expires |

#### Release on every return

A tick pass releases the lock in its `finally` on every return: the ledger off HOME (`the ledger is off HOME,
stopped`), a ledger that is gone, a failed ledger health probe (`Ledger health probe failed`), an exception
partway through, and a normal end. A tick pass stopped after 450 seconds without progress, or by `SIGTERM` from the
service, releases every lock it holds before it exits and prints `the swarm tick stopped <why>; released <n> held
tick locks` (see [Stop inside the service timeout](#stop-inside-the-service-timeout)). Only a process killed
outright by `SIGKILL` leaves its lock behind, and the next tick pass replaces that lock through the dead holder
check.

#### Stop inside the service timeout

The host tick, `agentihooks swarm tick` with no swarm id, runs one pass per swarm, each in its own thread, through
`scripts.swarm.tick_stop.run`. It stops every pass on the first of two events and releases their tick locks before
the process exits, so a stopped tick never reaches `SIGKILL` and never leaves a lock for the next tick to recover.

| Event | Trigger | Journal line | Exit code |
|---|---|---|---|
| Service stop | `SIGTERM` to the tick process, from systemd or from the tick holder after 540 seconds without progress | `the swarm tick stopped by the service; released <n> held tick locks` | 143 |
| No progress | 450 seconds (`tick_stop.DEADLINE_S`) since the progress file last moved, counted from the start of the tick command when the file is missing | `the swarm tick stopped after 450 seconds without progress; released <n> held tick locks` | 0 |

A pass that ends before either event returns normally, and the tick then runs the herdr sweep. On a stop:

1. The tick sets the stop flag, `tick_stop.STOP`.
2. Each pass checks the flag before every step, through the `timing.BEFORE_STEP` hook, and once at its start, before
   it takes the controller lease. A pass that sees the flag raises `tick_stop.Stopped`; its `finally` releases its
   own lock and drops it from the holder record.
3. The tick waits up to 30 seconds (`tick_stop.GRACE_S`) for every pass to return.
4. It then releases every lock still in the holder record, which covers a pass blocked inside a step that has not
   returned, and prints the journal line above with the count it released.
5. When a pass is still running after the grace, the tick flushes its output and exits through `os._exit` with the
   code above, without waiting for that thread. When every pass returned, a service stop exits with 143 and a
   deadline stop ends the tick with code 0; neither reaches the herdr sweep.

The steps a stopped pass did not reach are skipped; the next tick starts a new pass.

**Holder record.** Besides the Redis holder record above, the tick keeps an in-process record of the tick locks it
holds. `run_tick` adds each lock with `tick_stop.hold` right after it takes it, and removes it with `tick_stop.drop`
after its own release. A lock taken after the stop flag is set is released at once and the pass raises `Stopped`.
`tick_stop.release_all` releases each recorded lock once; a release that raises prints `the swarm tick could not
release a tick lock: <error>` and the other releases still run. A pass that failed for another reason during the stop
prints `a swarm tick failed while the tick stopped: <error>`.

**Timing records.** A step cut by a stop is timed with outcome `stopped`, not `error`, and calls no failure
handler. The pass record appended to the swarm's `tick:passes` stream also carries outcome `stopped`.

**The Anton controller.** The controller's stop handler lets a running pass finish on the first `SIGTERM` or
`SIGINT`. Between passes, or on a second signal, it sets the same stop flag, releases every recorded tick lock and
exits with 143.

##### How the deadline fits the timeouts

The tick holder, `python -m scripts.swarm.scheduled_tick`, runs the tick in its own process group under the
scheduler cron and the fallback systemd unit alike. Its timeouts sit after the tick's own stop:

| Seconds | Setting | What happens |
|---|---|---|
Every figure counts seconds without progress, never from the pass start, so a pass whose steps keep ending is never
stopped.

| Seconds | Setting | What happens |
|---|---|---|
| 450 | `tick_stop.DEADLINE_S` | The tick stops its passes. |
| 481 | `DEADLINE_S` plus `GRACE_S` (30), plus one poll (`POLL_S`, 1) | Latest exit of a tick stopped without progress. |
| 540 | `scheduled_tick.TIMEOUT_S` | The holder sends `SIGTERM` to the tick's process group; the tick stops as a service stop. |
| 630 | `TIMEOUT_S` plus `STOP_S` (90) | The holder sends `SIGKILL` to the group. |
| none | `scheduled_tick.UNIT_TIMEOUT_S`, `infinity` | `TimeoutStartSec` of the fallback `agentihooks-swarm.service`. |

The 450 second figure came from the journal of 17 October, when the unit ran the tick directly with
`TimeoutStartSec=540` and its old `SIGTERM` handler waited on every swarm thread. The unit hit its start timeout 54
times and was killed each time with its locks held; `run_tick` reached 618 seconds on one swarm. Passes over 450
seconds were 14 of 393 on rig-grade-swarm and 10 of 305 on rig-grade-swarm-doctor, at most 3 in a row, and none on
the other swarms. The herdr sweep after a pass took at most 23 seconds over 139 runs.

##### Check a stop on a live machine

All of these only read.

```bash
# Stopped ticks in the last hour
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "1 hour ago" --until now --no-pager | grep -E "the swarm tick stopped"

# Any start timeout of the fallback unit
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "1 hour ago" --until now --no-pager | grep -E "timed out|Failed with result"

# The installed fallback unit's timeout
systemctl --user show -p TimeoutStartUSec agentihooks-swarm.service

# No lock is left after a stopped tick
agentihooks swarm-key agentihooks:swarm:<id>:tick-lock
```

A stopped tick prints its line with the number of locks it released. The second command prints nothing, the unit
reports `TimeoutStartUSec=11min 50s`, and the lock is not kept or names the pass that started after the stop.

##### Troubleshooting a stopped tick

| Symptom | Cause | Fix |
|---|---|---|
| `stopped after 450 seconds without progress` on many passes in a row | A step hangs with no other step ending, so the pass's last steps never run. | Read the `swarm_tick_step` records of those passes for the slow step, or run `agentihooks swarm <id> tick-report` (see [Tick report](../reference/tick-report.md)). |
| `stopped by the service` with no deadline line before it | systemd stopped the unit, the holder stopped a pass with no progress for 540 seconds, or a unit without `KillMode=process` ended its group (see [The supervisor outlives the wait pass](#the-supervisor-outlives-the-wait-pass)). | Read the holder and unit lines around it in the journal. |
| `released 0 held tick locks` | Every pass returned in the grace and released its own lock. | Expected. |
| `the swarm tick could not release a tick lock: <error>` | Redis did not answer the release. | The lock stays until the next tick on the same host replaces it through the dead holder check, or until it expires. |
| `another tick is running` on every tick after a stop | A lock from another host or a bare token, or a tick older than this change. | See [Troubleshooting a held tick lock](#troubleshooting-a-held-tick-lock). |

`tests/swarm/test_tick_stop.py` pins this behavior.
`test_a_service_stop_during_a_tick_releases_its_lock_and_exits_143` and
`test_the_tick_stops_itself_at_its_deadline_and_releases_its_lock` stop a running tick; `test_a_stop_releases_a_lock_whose_step_has_not_returned`
and `test_a_stop_releases_the_locks_of_every_swarm_still_ticking` cover a stuck pass and several swarms;
`test_a_lock_taken_after_the_stop_is_released_at_once` and `test_a_tick_started_after_the_stop_takes_no_lease` cover
a pass that starts late; `test_the_deadline_and_grace_fit_inside_the_scheduled_tick_timeout` holds the deadline
under the holder timeout; `test_a_stopped_step_is_timed_as_stopped_without_a_failure_record` covers the timing. They
came with [pull request 4274](https://github.com/the-cloud-clockwork/agentihooks/pull/4274): red
[run 39060951338](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39060951338), green
[run 39071515028](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39071515028).

#### Reopening a swarm from the bin

`agentihooks swarm <id> reopen` sets the swarm running and runs one tick itself. When that tick dies holding the
lock, the next tick on the same host takes the lock over and spawns the master; the swarm does not wait out
the ten minute expiry. A Doctor start that reopens a closed Doctor ledger goes through the same reopen path.

```bash
agentihooks swarm <id> reopen
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-3 min" --until now
agentihooks swarm <id> status
```

The journal shows the next tick's actions with the master spawn, and `status` lists the master online.

#### Troubleshooting a held tick lock

When every tick of one swarm returns `another tick is running` in a few milliseconds, read the lock record:

```bash
agentihooks swarm-key agentihooks:swarm:<id>:tick-lock
agentihooks swarm-key agentihooks:swarm:<id>:tick-lock --life
ps -o pid,lstart,cmd -p <pid from the record>
```

- A live process under that id, with the record's start time, is a real tick still running: wait for it.
- A record with a `pod` field that names a controller pod which is gone, refused again and again: the controller's
  service account lacks `get` on pods in its own namespace. The chart grants it as the Role
  `<release>-controller-holder` when `controller.workers.apiUrl` is set; update the chart, and the next pass takes the
  lock over.
- A record with no `host`, `pid` and `start` fields, or a `host` other than this machine's and no `pod`, is never replaced
  early. Update the installed agentihooks to current `dev` so later ticks write holder records; the held lock
  frees itself when its life, the `--life` milliseconds, ends.

`tests/swarm/test_cli.py` pins this behavior. `test_a_binned_swarm_reopened_by_a_tick_that_died_holding_the_lock_spawns_its_master_at_the_next_tick`
bins a swarm, checks the binned tick left no lock, reopens it through a tick that dies holding the lock, and
asserts that the next tick spawns the master and leaves no lock. Three more tests assert no lock is left after
a tick returns because its ledger is gone, fails partway through, or fails its ledger health probe. They were added by
[pull request 4098](https://github.com/the-cloud-clockwork/agentihooks/pull/4098). Its red proof ran on a plant
branch that removed the dead holder check and reproduced the observed `another tick is running` loop
([red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39042891977)).

`tests/swarm/test_tick_lock.py` pins the holder record itself: a killed holder is replaced without waiting for
expiry, a live holder keeps its lock, a newer epoch leaves a live holder's lock alone, and a lock without a verifiable
holder is never taken. The record and the dead holder check came with
[pull request 3575](https://github.com/the-cloud-clockwork/agentihooks/pull/3575), after a timer process killed inside
a launch held every tick of the watched swarm for ten minutes.

### Intent verdict timing

Each tick judges ready pull requests before it launches agents. After the phase steps, the tick runs the
[intent check](#commands) over every task in `pr`, then the reconcile pass that retires, reclaims and spawns agents.
A launch that takes minutes no longer delays a verdict: the verdict is already written when the first launch
starts. Before this order, recovering ticks spent about 290 seconds spawning ahead of an 8 to 9 second intent pass.

The verdict for a task is a JSON file at `~/.agentihooks/swarm/<swarm>/gates/intent/<task>`. Two fields carry its
timing:

| Field | Meaning |
|---|---|
| `at` | Start of the tick pass that judged it, in epoch milliseconds |
| `persisted_at` | Wall time the judged verdict was written, in epoch milliseconds |

A pass that finds the pull request, its text and the task inputs unchanged since the last verdict rewrites the
record with its old `at` and `persisted_at`, so both keep naming the judgment that produced the verdict. A draft
pull request gets a `pending` record with the reason `draft pull request, judged once ready for review` and no
`persisted_at`; it is judged on the first tick after it leaves draft. Records written before pull request 3575, and
records kept from them, have no `persisted_at` or a `null` one.

The gate reads the records of its own machine. For an agent on another machine the tick also puts the judged verdict,
with its pull request and head, on the agent's shared progress mark whenever it changed, and the hive that runs the
agent copies it to its own `gates/intent-tick/<agent>` on every beat. When a merge, `done` or `ready` passes the
machine's own records while the copy holds a fail for the same task, pull request and head, the gate writes an
`observe` row that starts `the tick's verdict would refuse` in that machine's gate log and lets the call through. A
split pull request with no record on the machine is judged by the copy. A copy not renewed for 3 minutes no longer
counts, so an unreachable store refuses nothing.

Measure ready to delivered verdict from the task's move to `pr` to `persisted_at`, not to `at`. The pass start
is earlier than the write by the classifier time for every task judged ahead of it in the same pass:

```bash
jq '{verdict, reason, at, persisted_at, judging_s: ((.persisted_at - .at) / 1000)}' \
  ~/.agentihooks/swarm/<swarm>/gates/intent/<task>
```

```json
{"verdict": "pass", "reason": "the phase can use it", "at": 1792650000000, "persisted_at": 1792650008400, "judging_s": 8.4}
```

The measurement that drove the change: 19 watched tasks over six hours waited a median 85 seconds and a 90th
percentile 703 seconds from ready to a delivered verdict
([issue 3203](https://github.com/the-cloud-clockwork/agentihooks/issues/3203)).

| Refusal or symptom | Cause and action |
|---|---|
| `intent for task <task> is judged once its pull request is ready for review.` | The pull request is a draft. Mark it ready; the next tick judges it. |
| `intent check running for task <task>, started <n> s ago; it passes unchecked at 120 s.` | No verdict yet for the ready pull request. Wait for the tick; after two minutes the gate lets the call through unchecked and counts it in the gate log. |
| Ticks print no intent action while the swarm journal shows `another tick is running` | A tick lock holds every pass; see [Troubleshooting a held tick lock](#troubleshooting-a-held-tick-lock). |
| The verdict file has no `persisted_at` | A draft `pending` record, or a verdict written before pull request 3575. Use the next judged verdict. |

`tests/swarm/test_intent_pass.py` pins the order:
`test_ready_intent_is_delivered_before_a_slow_runtime_launch` runs a tick whose launch takes 780 seconds and asserts the
verdict was on disk at launch and the ready to verdict wait was zero. `tests/gates/test_intent_timing.py` pins
`persisted_at`: a slow classifier leaves `at` at the pass start and `persisted_at` after the delay, and a kept verdict
keeps its `persisted_at`.

### Pull requests a task names

A task's work can land in more than one repository. The intent check reads the other repository pull requests a
task names and judges the task's own pull request together with them. The named pulls come from three texts:

- the task description,
- the task's pull request body, without the generated Parent intent section that `swarm pr` writes between
  `<!-- agentihooks intent -->` and `<!-- /agentihooks intent -->`,
- every comment on the task.

Each text is searched for full `github.com/<owner>/<repo>/pull/<n>` links and for short `<owner>/<repo>#<n>`
references whose owner is the owner of the task's own pull request. Links to the task's own repository are skipped,
and each pull request counts once. Texts are read in the order above; within one text, its full links come before
its short references. The Parent intent section is skipped because it
carries the project overview, and a Doctor overview lists every fix it merged: one antoncore pull request body named
about 140 agentihooks pull requests that way, none of them part of the task.

The check reads the first three named pulls (`NAMED_LIMIT`) with `gh pr view` and `gh pr diff`. A named pull that
cannot be read, and every named pull past the first three, is unread. The classifier state carries:

| Field | Content |
|---|---|
| `pull_requests` | The task's own pull request and each named pull that was read, with its title, body, files and diff |
| `judged_pull_requests` | The URLs of `pull_requests`, at most 10 (`URL_COUNT`) |
| `unread_pull_requests` | The unread URLs, failed reads first, at most 10 |
| `unread_overflow` | How many unread URLs were left off the list; absent when none were |

Both URL lists stay lists of at most 10 entries; the 8192 character bound that shortens other state fields
never applies to them. The verdict reason ends with the pull requests it was judged on and the ones it could not
read, each naming at most four (`LISTED`) and counting the rest:

```text
the phase can use it; judged on https://github.com/acme/app/pull/980, https://github.com/acme/api/pull/11,
https://github.com/acme/api/pull/12 and https://github.com/acme/api/pull/13; could not read
https://github.com/acme/api/pull/14, https://github.com/acme/api/pull/15, https://github.com/acme/api/pull/16,
https://github.com/acme/api/pull/17 and 133 more
```

That reason comes from a body naming 140 pull requests in another repository whose first three were read: 137
unread, ten listed in `unread_pull_requests`, `unread_overflow` 127, four named in the reason and the other 133
counted. When none of the 140 can be read, as in the regression test below, `judged_pull_requests` holds only the
task's own pull request, `unread_overflow` is 130 and the reason ends `and 136 more`.

Read the lists the classifier saw from the intent history of the swarm:

```bash
jq -c 'select(.task == "<task>") | .classifier_input | fromjson | .state
  | {judged_pull_requests, unread_pull_requests, unread_overflow}' \
  ~/.agentihooks/swarm/<swarm>/gates/intent/history.jsonl
```

#### One task's failure stays with that task

The check runs each task's two steps, queueing it for judgment and settling its verdict, on their own. An exception
in either step is caught for that task alone: the swarm gate log gets a row with gate `intent`, kind `fail-open`, the
task's claimant and task, and the reason `<exception type>: <message>`. The tick reports the action
`task <task> intent check failed: <exception type>`, the task gets no verdict from that pass, and every other task
is still judged. The next tick tries the task again. A `LedgerRefused` error is not caught and still ends the pass.

```bash
jq -c 'select(.gate == "intent" and .kind == "fail-open")' ~/.agentihooks/swarm/<swarm>/gates/log.jsonl
```

```json
{"at": 1792650000000, "gate": "intent", "kind": "fail-open", "agent": "engineer@d44a5a-12", "task": "t536", "tool": "", "reason": "KeyError: slice(None, -1, None)"}
```

Before [pull request 5148](https://github.com/the-cloud-clockwork/agentihooks/pull/5148), the unread list of that
140 link body passed the 8192 character bound and became a truncated record, the reason text sliced it as a list, and
the `KeyError: slice(None, -1, None)` ended every Doctor tick run; the swarm journal of 20 October shows it from
06:06 UTC until the fix merged.
The red run on dev code with the new tests,
[39380494294](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39380494294), failed six of them; the
green runs, [39380496940](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39380496940) and
[39380878177](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39380878177) after review, passed.
`tests/gates/test_intent_cross_repo.py` pins the behaviour:
`test_a_body_naming_over_a_hundred_other_pull_requests_keeps_lists_and_names_a_few`,
`test_exactly_the_count_of_unread_pull_requests_carries_no_overflow`,
`test_the_reason_names_four_pull_requests_in_full_and_counts_a_fifth`,
`test_prepare_keeps_long_url_lists_as_lists_capped_by_count`,
`test_named_pulls_skip_links_inside_the_generated_parent_intent_section`,
`test_one_task_failing_in_the_intent_check_never_ends_the_tick_run` and
`test_one_task_failing_before_it_is_judged_never_ends_the_tick_run`.

| Symptom | Cause and action |
|---|---|
| The tick prints `task <task> intent check failed: <exception type>` | One task's queueing or settling step raised. Read its `fail-open` row in the gate log for the message; the other tasks were judged. Fix the cause in code; the task is retried every tick. |
| A verdict reason says `could not read` a pull request | `gh pr view` failed for it, or it came after the first three named pulls. Read it with `gh pr view <url>`; name only the pull requests that belong to the task in its description or comments. |
| A reason names pull requests the task never touched | They are in the task description, a comment, or the pull request body outside the Parent intent section. Remove them from that text; the next judgment no longer reads them. |

### Tick heartbeat and stale watcher

Every tick pass that runs to its end, or ends early because no step stored a value a later step needed, writes the
swarm's heartbeat and last tick to Redis from the closing group of its `finally`: when the pass ended, and when
each input it decided on was last observed. Only a full pass clears the early end streak; a pass that raised or
returned before its end writes neither (see
[The closing lane](../reference/tick-engine-steps.md#the-closing-lane)). The host room counts from its last
capacity decision, the quota from the freshest account observation, and the ledger revision from the pass that last
saw it change. The ledger probe writes the ledger every pass, so a revision that holds still is a write that never
lands; a ledger the tick cannot read ends the pass early, which shows as no completed pass. An input never observed
is recorded as unknown and never judged.

The tick is stale when no pass has completed for 10 minutes, or when an input it decided on was 10 minutes old at
its last pass. The tick never judges itself: `agentihooks swarm tick-watch`, a process apart from the tick that
never runs a tick pass, checks every running, paused, stopping or drained swarm once a minute.

- **Alerts.** A stale episode sends one information item from `swarm` through the Redis inbox to the front door
  master seat and every live agent seat, carrying the evidence; a seat that comes live during the episode gets the
  current evidence. When a fresh pass completes, every alerted seat gets one resolved notice; a swarm stopped mid
  episode ends it with a notice that its tick is no longer watched. A restarted watcher judges an existing
  heartbeat from its own time, so it alerts at once on a tick already stale.
- **Scheduler restart.** On a workstation install (`AGENTIHOOKS_DEPLOYMENT` unset or `local`) the watcher restarts
  the scheduler tick while it is stale, at most once per 10 minutes for the whole machine: it stops the running
  scheduler supervisor, which runs the code it started from, and registers the tick again from the installed
  agentihooks the watcher runs.
- **Master respawn.** On a workstation the watcher also restarts an empty front door master while the tick is
  stale: under this hive's controller lease and the tick lock it drops lead master records whose session is gone
  and spawns the master as the tick would. A swarm that another hive ticks is left alone.
- **Master placement.** In a cluster (`AGENTIHOOKS_DEPLOYMENT` set to anything but `local`, or unset with `LEDGER_URL` set) the
  watcher places a front door master while the tick is stale, when that seat is empty and no master start is
  pending: under this hive's controller lease and the tick lock, through the cluster deployment, as the tick would.
  It drops no master record and restarts no scheduler.

A swarm whose ledger is gone, binned or in an open ledger outage is alerted but never repaired, since neither a
restart nor a respawn can end that. The watcher runs as the `agentihooks-tick-watch` user service, installed and
enabled with the other swarm services and restarted by systemd if it exits. A workstation whose swarms are all
served in Anton or stopped removes it with the waits and waker units; see
[Workstation tick retirement](#workstation-tick-retirement). The controller lease keeps one tick
per swarm: while another hive holds a swarm's lease, a workstation tick of that swarm returns `the swarm belongs
to another hive`.

#### Heartbeat and episode records

The tick and the watcher keep two records per swarm in the swarm Redis, under the key root
`AGENTIHOOKS_SWARM_KEY_PREFIX` (default `agentihooks`). Every time is epoch milliseconds.

| Key | Written by | Holds |
|---|---|---|
| `<root>:swarm:<slug>:tick-heartbeat` | the tick's closing lane, once per completed pass | `at`, when the pass ended; `observed`, when each input was last observed (`host room`, `quota`, `ledger revision`), `null` when never observed; `rev`, the ledger revision the pass read |
| `<root>:swarm:<slug>:tick-watch` | the watcher, while an episode is open | `since`, when the episode began; `told`, every seat alerted in it. Deleted when the resolved or unwatched notice is sent |

```json
{"at": 1794273600000,
 "observed": {"host room": 1794273590000, "quota": 1794273410000, "ledger revision": 1794273600000},
 "rev": 48213}
```

`ledger revision` keeps its observed time while `rev` holds the same value, and moves to the pass end when `rev`
changes. The watcher judges a heartbeat with the 10 minute limit, measuring nothing from before its own start:

| Evidence in the alert | Condition |
|---|---|
| `no tick pass has completed for N minutes, the last ended at HH:MM UTC` | `at` is 10 minutes or more in the past |
| `the host room it decides on was N minutes old at its last pass` (likewise `quota`, `ledger revision`) | that input was observed 10 minutes or more before `at` |
| `no tick pass has completed in the N minutes since the watch began` | the swarm has no heartbeat and the watcher started 10 minutes or more ago |

The ledger gone and ledger binned marks (`<root>:swarm:<slug>:ledger-gone`, `<root>:swarm:<slug>:ledger-binned`)
and an open ledger outage stop the repair; the first pass that reads the ledger again deletes the marks.

#### Alert and resolved notices

Each notice is an information inbox item from `swarm` that closes on receipt. Its item id is derived from the swarm,
the episode start, the seat and the notice kind, so a resend in the same episode is dropped as a duplicate. The
recipients are the front door master seat and the seat (or the name, for an agent without a seat) of every agent
that is not finished.

```text
The tick of swarm <slug> is stale: <evidence>. Until it recovers no swarm alert, nudge, merge or spawn happens;
keep working your own task and do not wait on the tick. The watchdog restarts the tick, and a resolved notice
follows when a fresh pass completes.

The tick of swarm <slug> runs again: a fresh pass completed at <HH:MM UTC>, ending the stale stretch since <HH:MM UTC>.

Swarm <slug> stopped at <HH:MM UTC>, so its tick, stale since <HH:MM UTC>, is no longer watched.
```

Every pass of an open episode also records a `stale tick` blocker for the swarm, with the evidence as its detail,
and adds one `stale tick` error to the swarm's panic counter (see `agentihooks swarm <id> panic` in
[Commands](#commands)). Both deployments send the same alert text; in a cluster the repair is the master placement alone. A seat answers an
alert by continuing its own task.

#### Running the watcher

Starting a swarm (`agentihooks swarm <id> start`, or taking or launching its master on a stopped swarm) writes and
enables the unit with the other swarm services:

```ini
[Unit]
Description=agentihooks stale tick watcher, apart from the tick it watches

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin
EnvironmentFile=-%h/.agentihooks/.env
ExecStart="<agentihooks>" swarm tick-watch
Restart=always
RestartSec=5
NotifyAccess=main
WatchdogSec=600
```

The watcher takes no arguments. Its behaviour follows the deployment: with `AGENTIHOOKS_DEPLOYMENT` set to `local`, or
unset with no `LEDGER_URL`, it restarts the scheduler and respawns the master; otherwise it places the master through the
cluster deployment. It reads the swarm Redis from the same environment as the tick.

- **Cadence.** Every 60 seconds it checks every swarm in the store, each on its own thread with a 120 second bound.
  A check still running at its bound stays on its thread and the watcher moves on; a fifth blocked check of one
  swarm exits the watcher with `the pass of <slug> stayed blocked through 5 passes; the watcher exits`, and systemd
  starts it again 5 seconds later.
- **Unit watchdog.** The watcher sends `WATCHDOG=1` to systemd before each round, after each swarm and every 30
  seconds while a check runs. With `WatchdogSec=600`, systemd kills and restarts a watcher that sends nothing for
  10 minutes.
- **Repair bounds.** The scheduler restart runs within 95 seconds and gives a running supervisor 90 seconds to
  stop; the master respawn or placement gets what remains of 100 seconds. A step past its bound reports
  `left <step> running after N seconds` and finishes on its own thread.

Check the watcher and read what it did:

```bash
systemctl --user status agentihooks-tick-watch
journalctl --user -u agentihooks-tick-watch --since "1 hour ago" --no-pager
```

| Journal line | Meaning |
|---|---|
| `<slug>: told <seat> the tick is stale` | An alert went to that seat |
| `<slug>: repairing the stale tick on: <evidence>` | A repair starts for that evidence |
| `restarting the scheduler: <delivery evidence>` | The scheduler supervisor is being stopped and the tick registered again |
| `<slug>: restarted the scheduler tick` | The tick is registered again from the installed agentihooks |
| `<slug>: told <seat> the tick runs again` | A resolved notice went to that seat |
| `<slug>: told <seat> the tick is no longer watched` | The swarm stopped during the episode |

#### Troubleshooting the stale watcher

| Symptom | Cause and action |
|---|---|
| The tick stopped and no seat got an alert | Fewer than 10 minutes have passed since the last completed pass, the watcher is not running, or the swarm is stopped. Read `systemctl --user status agentihooks-tick-watch`; a workstation whose swarms are all served in Anton or stopped has no watcher unit. Only running, paused, stopping and drained swarms are judged. |
| `left the scheduler alone: a swarm tick is still running` | A tick pass holds the tick lock, which proves the scheduler delivers. The watcher tries the restart again once 10 minutes have passed since that attempt and respawns or places the master on every check meanwhile; a pass that makes no progress for 450 seconds is stopped. |
| `restarted the scheduler, but the tick did not register` | The supervisor stopped but the tick did not register again. Read the scheduler journal (`journalctl --user -u agentihooks-scheduler`), then run `agentihooks swarm <id> start` to enable the swarm services again. |
| Alerts continue and no repair line appears | The swarm's ledger is gone, binned or in an open ledger outage. Restore the ledger; the next pass that reads it clears the gone and binned marks, and an outage closes when its observer finds no more evidence. |
| A repair line appears but the scheduler is not restarted | The watcher restarted the scheduler less than 10 minutes ago for some swarm on the machine; it restarts at most once per 10 minutes and only respawns or places the master in between. |
| The evidence names an input, such as `the quota it decides on was 14 minutes old` | Passes complete, but that input stopped refreshing: the quota prober for `quota`, ledger writes that do not land for `ledger revision`, the capacity decision for `host room`. Fix the source of that input; the episode resolves at the first pass where it is fresh. |
| An alert arrives at once after the watcher restarts | The heartbeat was already older than 10 minutes when the watcher started; a restarted watcher judges an existing heartbeat from its own time. |
| `the pass of <slug> stayed blocked through 5 passes; the watcher exits` | One swarm's check hung five times, usually on Redis or a herdr read. systemd restarts the watcher; read the lines before it for the step that hung. |

### Controller lease during long steps

A tick pass can run longer than its lease: the lease lasts three times `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` (180
seconds by default), and a pass runs
until it finishes; the controller sets no total pass limit. The pass keeps the lease in three ways.

- **At the start of the pass.** The pass renews the lease once and refuses to start with
  `the controller lease is stale` when another controller holds it.
- **For the whole pass.** One lease heartbeat runs from the start of the pass to its end: a background thread renews
  the lease every `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` (60 seconds by default), so a single step longer than the
  lease keeps it. The thread stops for good when
  a renewal finds the lease stale, because a higher epoch took over or the lease expired, and on a
  [hosted ledger](../reference/hosted-ledger-auth.md#hosted-server), whose server holds the controller lease (see
  [Coordination adapter](../reference/tick-adapters.md#coordination-adapter)), when that server cannot be reached or
  refuses the renewal. It tries again at the next beat after a Redis
  error. The master placement path under the tick lock holds its own heartbeat the same way.
- **Before every step.** Each timed step of the pass, including every step wrapped to skip a refused ledger write,
  first renews the lease, extends the tick lock and records the swarm's last tick activity.

Ledger writes in the pass carry the epoch of the ledger they write to, and the ledger API route code refuses a stale
one. A launch, a hive launch collect and a hive launch expire each check the lease epoch first, with one read and no
renewal. No ledger or runtime call renews the lease or starts a heartbeat of its own; the members involved are listed
in [One lease heartbeat per tick pass](../reference/tick-adapters.md#one-lease-heartbeat-per-tick-pass).
The refresh job, which runs the GitHub, Langfuse and Grafana refreshes and, for a `doctor` swarm, the Doctor timer,
keeps its own heartbeat for the length of its run.

The automatic snapshot never runs inside the pass. The pass only starts the detached snapshot job
and returns, so a snapshot that takes minutes cannot cost the lease. The job takes the swarm's snapshot lock for at
most 30 minutes once it starts; a tick that finds the lock held starts no second job. Two jobs started before
either holds the lock race for it: the first to take it writes the snapshot, the other exits without one. See
[Automatic snapshot job](#automatic-snapshot-job).

A lease taken over mid pass ends the pass at its next step boundary or launch with this journal line, and a ledger
write in between is refused:

```text
rig-grade-swarm: SwarmError: the controller lease is stale
```

Find these lines and the step that ran long before them:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-12h" --until now | grep "controller lease is stale"
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-12h" --until now | grep '"event": "swarm_tick_step"' | grep '"phase": "finished"'
```

The finished step records carry each step's name, outcome and `wall_s` duration. The pass lease heartbeat keeps
the lease through a long step, so a stale lease inside a pass means another controller took over, the heartbeat
could not reach Redis for the whole lease (180 seconds by default), or on a hosted ledger the heartbeat stopped when it could not reach the ledger
server.
Work that runs outside a tick pass and can outlast the lease holds its own heartbeat, the way the refresh job does:

```python
with lease.kept(store, slug, held), timing.tick(slug):
    for refresh in refreshes(store, slug, ledger, now_ms):
        actions += refresh()
```

The next pass acquires a new lease with a higher epoch when no other controller holds it, so one stale pass loses
only the rest of that pass's work.

Passes that stop at the deadline in every swarm at once point at a read that grew with the swarm's history rather
than at one long step. Hive routing and roster reads used to load every archived execution on each read. How they now
read current executions only, and how to measure `scope.readings` and stopped passes, is in
[Current execution reads](../swarm-v2/execution-identity.md#current-execution-reads).

### Automatic snapshot job

The tick takes no automatic snapshot itself. Its `snapshot job` report step starts a detached process that writes
the snapshot, and the pass moves on to its next step without waiting. Before this change the snapshot ran inside the
pass: in `rig-grade-swarm` one automatic snapshot took 330 seconds wall and 120 seconds CPU inside a tick that was
killed at its start timeout. Pull request [4420](https://github.com/the-cloud-clockwork/agentihooks/pull/4420)
([issue 4411](https://github.com/the-cloud-clockwork/agentihooks/issues/4411)) moved it out.

The step rests ten minutes between runs. Each run calls `snapshot_job.start`, which starts the job only when both
hold:

1. **A snapshot is due.** `snapshot.due` is true when the swarm state is `running`, its interval is above 0 and at
   least that many minutes have passed since the newest `snapshots/auto-<ms>.json`, or no automatic snapshot exists
   yet.
2. **No job holds the lock.** The Redis key `snapshot-lock` under the swarm's keys
   (`store.key(slug, "snapshot-lock")`) does not exist.

When both hold, the step starts `python -m scripts.swarm.snapshot_job <slug>` with the tick's interpreter in a new
session, with stdin and stdout discarded, and adds the tick action `started automatic snapshot`. Otherwise it adds
no action. The step runs on the critical lane (see
[Two lanes and fan out](#two-lanes-and-fan-out)). The `snapshot` job of the
[Host adapter](../reference/tick-adapters.md#host-adapter) makes the same `snapshot_job.start` call.

The job itself, `snapshot_job.run`:

1. Takes the lock with `SET NX` and a 30 minute expiry, holding a random token. When the lock is already held it
   exits without a snapshot.
2. Checks `snapshot.due` again, since the interval or the swarm state can change between the tick's check and the
   job's start. When the snapshot is no longer due it takes none.
3. Writes `~/.agentihooks/swarm/<slug>/snapshots/auto-<ms>.json` with the same content as
   `agentihooks swarm <slug> snapshot`, deletes the oldest automatic files past ten and prunes their source captures.
4. Releases the lock in `finally`, on success or failure, and only while the key still holds its own token, so a job
   whose lock expired never deletes the lock a later job took.

The job takes no controller lease and writes nothing to the ledger, so a slow snapshot costs no tick its lease. The
refresh job reuses the same token check to release its own `refresh-lock`.

Configure the interval per swarm, or for every swarm without the setting through the environment:

```bash
agentihooks swarm my-swarm set snapshot-minutes=15
agentihooks swarm my-swarm set snapshot-minutes=0
export AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES=60
```

The first form snapshots every 15 minutes, the second turns automatic snapshots off for that swarm, and the third
sets the default for swarms with no `snapshot-minutes` setting. With neither, the interval is 30 minutes.
The Helm chart's controller sets `AGENTIHOOKS_SWARM_SNAPSHOT_MINUTES` to 0. Its `~/.agentihooks` sits in the container
layer on the node's system disk, which no volume covers and which is lost with the pod, so a snapshot there restores
nothing. Leave `snapshot-minutes` unset or at 0 on a swarm the hosted controller runs: a nonzero setting wins over
the chart default and writes the snapshot back into that layer every interval.
`agentihooks swarm my-swarm status` shows the outcome on its `snapshots` line:

```text
snapshots  last automatic snapshot 2026-10-05 13:15 UTC  every 30 min  kept 4
```

The job's stderr is appended to `~/.agentihooks/swarm/<slug>/snapshot-job.log`. A job that succeeds writes
nothing there, so the file grows only when a job fails.

| Symptom | Check | Meaning and fix |
|---|---|---|
| `status` shows no recent automatic snapshot while the swarm runs | `tail ~/.agentihooks/swarm/my-swarm/snapshot-job.log` | A traceback means each job failed; fix its cause. An empty log with no `started automatic snapshot` action in the journal means the tick never found a snapshot due: check the swarm state and `snapshot-minutes`. |
| No new snapshot for up to 30 minutes after a crash | `python -c 'from scripts.swarm.store import connect; s = connect(); print(s.redis.pttl(s.key("my-swarm", "snapshot-lock")))'` | A positive number of milliseconds means a job killed before its `finally` left its lock until the expiry. The next tick after the key expires starts a new job. |
| The journal shows `started automatic snapshot` on consecutive passes | `ls ~/.agentihooks/swarm/my-swarm/snapshots` | Each job exited without a file: it lost the lock race to another job, or the snapshot was no longer due when it checked again. Two jobs started before either held the lock write one snapshot between them. |

Find the tick actions with:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-2h" --until now --no-pager | grep "started automatic snapshot"
```

`tests/swarm/test_snapshot_job.py` pins this behaviour.
`test_the_tick_returns_while_the_snapshot_runs_and_the_snapshot_still_completes` holds the snapshot open on an
event: the tick returns `started automatic snapshot` before any file exists, and once released the job writes
`auto-1000.json` and frees the lock. The other tests in the file cover the lock key, a held lock, a snapshot no
longer due, release after a failure and the module run as a program. The root `tests/conftest.py` replaces
`snapshot_job.start` with an inline run so other tick tests never start a process; a test module opts out with
`SNAPSHOT_SPAWN = True`, as `test_snapshot_job.py` does. No unit test starts the real detached interpreter, because fakeredis cannot share one Redis across
processes.

### Doctor timer pass

A `doctor` swarm runs the Doctor timer, `scripts.doctor.cli.timer`, in the refresh job, which keeps its own
heartbeat. The tick starts that job as a detached process and does not wait for it, so the timer is outside the 450
second pass deadline. The job holds the swarm's refresh lock for at most 15 minutes (`LOCK_MS` in
`scripts.swarm.refresh_job`), and the tick starts it at most once every five minutes (`START_EVERY_MS`).

A refresh job that hangs, in any swarm, ends itself 14 minutes after it started (`LIMIT_S`), before its lock runs
out. Its output is appended to `~/.agentihooks/swarm/<slug>/refresh-job.log`: a line `<slug>: step <name> started` as
each step starts, and the stack of every thread when the job runs out of time, so the last step line names the step
that hung and the stack shows where. A job ended this way does not release its lock; the lock runs out on its own at
least one minute later, and a later tick then starts a new job.

#### What one timer step does

Every tick the step reads the watched swarm's CI speed and updates the Doctor's timer record; a window behind the
present is read ten minutes per tick, see [Doctor CI speed reads](../ci-timing.md#long-gaps-read-in-bounded-slices).
A detection pass runs only when the detection interval has passed since the last one, counting any gap between ticks,
so most steps take a few seconds and one step in ten (with the default interval) runs every detector.

A detection pass reads:

- **The inbox, in batches.** Address listings, item hashes and item histories are read in Redis pipelines of 1,000
  commands each (`BATCH` in `scripts.doctor.read`). Every distinct address and sender is resolved to its swarm with
  one `NameRegistry.slugs_of` call: one `MGET` for aliases and one `HMGET` for agent codes. The pass keeps the same
  items, in the same order, as the old one key at a time loop. The inbox detector and the handoff detector share
  this one read.
- **The inbox receivers, in a fixed number of reads.** The inbox detector then resolves who each address reaches
  in a fixed number of round trips however many addresses the inbox holds, seven against the live store; see
  [Inbox receiver read](#inbox-receiver-read).
- **The watched tasks, once.** The CI detector and the trace detector share one read of the watched ledger's tasks.
- **Every detector side by side.** Each detector runs in its own thread and is still timed as its own
  `doctor.<name>` step: `runtime storage`, `scheduled tick`, `health`, `inbox`, `handoff`, `spawn`,
  `master launch`, `startup`, `headroom`, `hive pool`, `context overrun`, `master prompt`, `ci`, `dev workflow`,
  [`feature`](../reference/feature-live-checks.md) and, with telemetry on, `trace`. A detector that raises is reported as `the <name> detector failed: <error type>: <message>` while the
  others still report.
- **Pull requests side by side.** The CI detector reads each open pull request of the watched tasks in a thread pool.
- **Traces inside their budgets.** The trace detector reads active bindings and the historical backfill side by side,
  each inside its own existing budget (15 seconds for active bindings, 45 seconds for the backfill, 55 seconds for
  the whole step; see [How the Doctor reads traces](../reference/observability-langfuse.md#how-the-doctor-reads-traces)).

No detector, finding or threshold changed with this work: a pass raises the same findings it raised before.

#### Inbox receiver read

The `inbox past window` finding asks, for every item it reads, whether the item's receiver can still act on it.
`inbox_receivers` in `scripts.doctor.read` answers that once per detection pass, for every address the items reach
and every agent that took delivery of an item (the last `delivered` or `read` entry in its history). The detector
passes the result to `inbox.findings`.

It reads the whole pass in a fixed set of batched reads:

| Read | Redis commands | Round trips |
|---|---|---|
| Live agents of the watched swarm and of its Doctor | the agent registry of each swarm | one pipeline per swarm against the live store |
| Which swarm each address belongs to | `NameRegistry.slugs_of`: one `MGET` of aliases, one `HMGET` of agent codes | two |
| Seat occupancies and the swarm configuration behind every seat | one pipeline of `HGETALL` per seat and per seat's swarm | one |
| The current name of every seat occupant and delivery taker | `NameRegistry.resolve_many`: one `MGET` of aliases | one |
| The recorded exit of every live agent | `SeatStore.exits`: one `MGET` | one |

The number of round trips depends on how many reads the agent registry makes, never on the number of addresses.
CI holds it at sixteen or fewer for both ten and two hundred agents, each with an alias, a seat, a delivery taker
in a foreign swarm and a foreign swarm configuration.

Each address gets one `Receiver`:

| Address | Receiver |
|---|---|
| `operator` | In scope, not live, no seat wait |
| An address whose swarm is neither the watched swarm nor its Doctor | Out of scope: `scoped` false, so its items never count as waiting |
| A name, or a seat whose occupant is a live agent that has not exited this occupancy | Live, with `quiet_ms` from the agent's idle ticks (one minute each), its `occupant` and `harness` |
| A seat whose occupant exited, or is not live | Not live; `seat_wait` true unless the seat's swarm is `stopped` or the seat number is above its lane cap (`max_eng`, `max_ci`, `max_plan`; a configuration without `max_plan` counts as a cap of one). Only `eng`, `ci` and `plan` seats have a cap; any other seat, such as `master@<id>`, waits until its swarm stops. A seat whose swarm has no configuration waits |
| Any other name | In scope, not live |

A delivery taker is looked up in its own swarm, so mail delivered to a seat of another swarm is judged by that
swarm's state and caps. An item to a seat with `seat_wait` set and no live receiver is skipped: it waits for the
seat's next occupant, not for a gone one.

Nothing about the read is configurable: the batched reads, the sixteen trip bound in CI and the one minute per idle
tick are fixed in code.

##### Check the receiver read

The read uses only the store and inbox clients, so it can be called read only against the live Redis from a
checkout. A count of the receivers the watched swarm's current inbox resolves to:

```bash
cd ~/dev/tcc-ecosystem/agentihooks
~/dev/tcc-ecosystem/.venv/bin/python - rig-grade-swarm <<'PY'
import sys, time
from scripts.doctor import read
from scripts.inbox.store import InboxStore
from scripts.swarm.store import RedisStore, redis_client

slug = sys.argv[1]
redis = redis_client()
store, box = RedisStore(redis), InboxStore(redis)
items = read.inbox_items(box, slug)
started = time.monotonic()
found = read.inbox_receivers(store, box, slug, items)
print(len(items), "items;", len(found), "receivers;",
      sum(r.live for r in found.values()), "live;",
      sum(r.seat_wait for r in found.values()), "seats waiting;",
      round(time.monotonic() - started, 3), "s")
PY
```

Output on 22 October 2026:

```text
43569 items; 3294 receivers; 10 live; 2 seats waiting; 0.329 s
```

Pass the watched swarm's id, not the Doctor's: the read covers the watched swarm and its Doctor together. Run it
from a worktree with `PYTHONPATH` set to that worktree, or the editable install loads the main checkout's code.

##### Measured result of the receiver read

Pull request [4474](https://github.com/the-cloud-clockwork/agentihooks/pull/4474) merged into `dev` on 18 October
2026 at 19:15 UTC.

| Measure | Before | After |
|---|---|---|
| Fixed live snapshot: 34,444 items, 2,301 addresses, 2,808 receivers | 53,062 round trips, 25.05 s | 7 round trips (3 pipelines, 3 `MGET`, 1 `HMGET`), 0.25 s, on the branch head |
| CI round trips, ten and two hundred agents | 75 and 1,405 (red run [39118414817](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39118414817)) | sixteen or fewer (green run [39119319483](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39119319483)) |
| `doctor.inbox` step, thirty minute window | 4 passes, 31.2 to 63.5 s (18 October, 09:44 to 10:14 UTC) | 4 passes, 6.8 to 7.6 s (22 October, 09:30 to 10:00 UTC) |
| Timer step, same windows | 15 steps, 5.7 to 74.6 s | 15 steps, 5.9 to 74.0 s |

Both windows were read with the journal commands under [Measure the timer step](#measure-the-timer-step). The after
window also runs the later handoff scan batching, [pull request 5785](https://github.com/the-cloud-clockwork/agentihooks/pull/5785),
which changes the handoff detector. The timer step's maximum is still set by `doctor.handoff`: in the after window's
74.0 second pass it took 62.8 seconds, against 7.6 for `doctor.inbox`.

#### Configuration

| Setting | Default | Effect |
|---|---|---|
| `AGENTIHOOKS_DOCTOR_INTERVAL_MINUTES` | `10` | Minutes between detection passes. Steps between passes skip the detectors. |
| `AGENTIHOOKS_DOCTOR_SPEED_MINUTES` | `5` | Minutes between CI speed reads, which spend Actions REST calls. Ticks between reads skip it; the next read covers the gap. |

The batch size of 1,000 and the detector list are fixed in code.

#### Measure the timer step

Every step writes a `swarm_tick_step` record to the user journal when it finishes, with `wall_s`, `own_cpu_s` and
`reaped_child_cpu_s`. A step that asked the record store also names its `store_calls`, the requests it made, and
`store_s`, the seconds it waited on them; both include nested steps and work fanned out to the pass's threads, so
`store_s` can exceed `wall_s`. The timer step and each detector step carry the Doctor swarm's id in `slug`:

```bash
D=rig-grade-swarm-doctor
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-6h" --until now \
  | grep '"event": "swarm_tick_step"' | grep '"phase": "finished"' \
  | grep "\"slug\": \"$D\"" | grep '"step": "scripts.doctor.cli.timer"' \
  | sed 's/^[^{]*//' \
  | python3 -c 'import sys, json
w = sorted(json.loads(l)["wall_s"] for l in sys.stdin)
print(len(w), "steps; median", round(w[len(w) // 2], 1), "max", round(w[-1], 1), "over 60 s", sum(x > 60 for x in w))'
```

Read the detector steps of one pass by its `pid`; they finish before their timer step:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-30 min" --until now \
  | grep '"event": "swarm_tick_step"' | grep '"phase": "finished"' \
  | grep "\"slug\": \"$D\"" | grep -E '"step": "(scripts.doctor.cli.timer|doctor\.[a-z ]+)"' \
  | sed 's/^[^{]*//'
```

A full pass captured on 22 October 2026 (fields trimmed):

```text
{"pid": 389200, "slug": "rig-grade-swarm-doctor", "step": "doctor.inbox", "outcome": "success", "wall_s": 13.08, ...}
{"pid": 389200, "slug": "rig-grade-swarm-doctor", "step": "doctor.trace", "outcome": "success", "wall_s": 22.68, ...}
{"pid": 389200, "slug": "rig-grade-swarm-doctor", "step": "doctor.handoff", "outcome": "success", "wall_s": 85.95, ...}
{"pid": 389200, "slug": "rig-grade-swarm-doctor", "step": "scripts.doctor.cli.timer", "outcome": "success", "wall_s": 98.25, ...}
```

The detectors overlap, so the timer step's wall time is close to its slowest detector, never their sum. How the
`doctor.trace` step bounds its wait history reads, and the `wait history partial` finding it raises when they stop
early, are in [Wait history](../reference/observability-langfuse.md#wait-history). Compare wall
seconds before and after a change, never CPU: `reaped_child_cpu_s` reads the process wide child counter, so one
detector's figure can include children another detector reaped, and `own_cpu_s` leaves out CPU spent in the thread
pools a detector starts.

Count tick timeouts from the systemd service on an install that still runs it (the journal prints local time):

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-3h" --until now -o short-iso | grep -c "Failed with result 'timeout'"
```

#### Measured result

| Window | Timer step wall seconds | Inbox detector | Tick timeouts |
|---|---|---|---|
| Before, 17 October 2026, 21:09 to 21:50 UTC | 228, 229, 276, 291 per full pass | 121 to 185 s | five in a row, 21 since 16:00 UTC |
| After, 18 October 2026, 09:44:01 to 09:58:25 UTC | 74.6 and 51.2 on the two full passes; 5.7 to 12.1 between | 63.5 and 43.9 s | none |
| Six hours to 22 October 2026, 07:45 UTC | median 8.5, max 113.4; 43 of 190 steps over 60 | 13.1 s on the sample pass | none |

The before profile against the live store counted 130,451 sequential Redis round trips in one inbox read. The fix
merged in [pull request 4377](https://github.com/the-cloud-clockwork/agentihooks/pull/4377), and the Doctor applied it
by fast forwarding the main checkout at 09:37:59 UTC on 18 October 2026. On 22 October the slowest detector is
`doctor.handoff`, not the inbox.

#### Troubleshooting

| Symptom | Read | Meaning |
|---|---|---|
| A timer step over 60 seconds | The detector steps with the same `pid` | The slowest `doctor.<name>` step sets the pass time; that detector is the one to bound |
| A `doctor.<name>` record with `"outcome": "error"` | Its `error` field, and the Doctor tick's action line `the <name> detector failed: ...` | That detector raised; the other detectors of the pass still reported |
| `doctor.inbox` takes tens of seconds again | The receiver check under [Inbox receiver read](#inbox-receiver-read) and the inbox size it prints | Under a second for the receivers means the time is spent elsewhere in the inbox step; seconds there means a per address read came back |
| An `inbox past window` finding on mail to an empty seat | The seat swarm's `state`, `max_eng`, `max_ci` and `max_plan` in its stored configuration | A seat waits for its next occupant unless its swarm is stopped or the seat number is above the lane cap |
| `controller lease is stale` after a Doctor step | [Controller lease during long steps](#controller-lease-during-long-steps) | The refresh job heartbeat lost the lease to a higher epoch; the next pass takes a new one |
| Tick runs killed by the service start timeout | The timeout count above and the timer step walls in the same window | A step past the timeout ends the whole tick; bound the slowest step |

### Worker execution lease through a controller rollout

A Swarm v2 Pod worker holds its task only while it keeps its execution lease. The controller's executions API grants
the lease at admission and extends it on every heartbeat; once the lease lapses, the controller refuses every write
scoped to that execution. The heartbeat and the launch grant renewal are authenticated by the worker's launch grant,
which expires as well, so the worker renews both.

A controller with one replica rolls out by Recreate, and its endpoints answer 503 until a controller is serving again.
With `controller.replicas` above 1 (Anton runs 2), the chart rolls out with RollingUpdate (`maxSurge` 1,
`maxUnavailable` 0) behind a PodDisruptionBudget of `minAvailable` 1. Only the replica holding the hive's replica lock
in Redis (`agentihooks:controller-replica:<hive id>`, owned by the Pod name, renewed every 10 seconds, expiring after
30) runs passes and the control service. A standby polls the lock every 5 seconds, answers `/v2/health/live` and
`/v2/health/ready` itself, and forwards every other control API request to the address the leader publishes, answering
503 while no replica leads. A stopping leader finishes its pass, then releases the lock, so the standby takes over
within one pass interval. Each replica issues its own controller credential (`agentihooks hive controller --holder
<pod>`) and keeps it alive, so a starting replica never retires the leader's. The worker lease is sized to outlast a
Recreate handover, so a running worker keeps its task through a release:

| Clock | Value | Role in a rollout |
|---|---|---|
| Execution lease | 240 seconds (`DEFAULT_LEASE_MS` in `scripts.swarm_v2.api.executions`) | The controller lease (180 seconds, three times the default `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` of 60) plus 60 seconds for the successor controller to serve. |
| Heartbeat | every 15 seconds | Each acknowledged heartbeat moves the lease deadline 240 seconds past the acknowledgement. |
| Retry after a failed call | 2 seconds | A 503, an unreachable controller or a malformed answer is retried, never counted as a refusal. |
| Launch grant renewal | every 60 seconds (`CREDENTIAL_SECONDS` in `scripts.swarm_v2.worker.lease_renewal`) | When an outage starts, the last renewed grant still has at least 240 seconds of its lifetime left, the whole lease. |
| Launch grant lifetime | 300 seconds | Set when the controller issues the grant; at most 900. |

During the outage the worker retries the grant renewal every two seconds and sends no heartbeat until a renewal
succeeds. When the successor controller answers, the renewal returns a new grant, the next heartbeat is
acknowledged and the deadline moves forward again. A worker therefore survives any controller outage that ends
before 240 seconds have passed since its last acknowledged heartbeat. Before this change the lease was 60 seconds and
the grant was renewed every 120 seconds, so the lease lapsed during the roughly one minute of 503 answers and every
worker on Anton exited with each release.

A controller that stays gone still costs the worker its task. The worker checks its own deadline every second and,
240 seconds after its last acknowledged heartbeat, gives the lease up with `lease_expired`, without another call.
A refusal ends the lease at once: a 400, 401, 403, 404 or 409 answer to a heartbeat or a renewal loses it with
`heartbeat_refused_<status>` or `credential_refused_<status>`, for example a grant that expired before a renewal got
through. A heartbeat answer that names another execution or task generation loses it with `generation_changed`.

What a lost lease does depends on where the worker is:

- **During start.** The worker renews from registration through preparation. A lease lost there stops the launch
  with `admission lease lost: <reason>`.
- **Under the supervisor.** The supervisor stops the agent with `lease_lost`, drains it and exits with status 70.

#### Configuration

Neither value is a flag or an environment setting. The executions API takes a `lease_ms` argument, a positive
number of milliseconds, but the control service builds it with the default. Change the lease or the grant renewal
interval in code through a reviewed change, and keep two relations the test suite pins:

- The lease equals the controller lease plus the default `lease.tick_ms()`: `lease.ttl_ms() + lease.tick_ms()`, which
  is 240000 with `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` unset.
- The grant lifetime minus the renewal interval equals the lease: 300 minus 60 is 240 seconds.

The lease does not follow `AGENTIHOOKS_CONTROLLER_TICK_SECONDS`. A controller run with a larger `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` has a longer
controller lease, and its handover can outlast the 240 second worker lease.

#### Logs and troubleshooting

The renewal thread writes one JSON line per event to the worker's standard output, each carrying the
`execution_id` and `task_generation`:

```json
{"lease": "renewal_failed", "call": "credential", "status": 503, "retry_seconds": 2.0, "execution_id": "...", "task_generation": 3}
{"lease": "credential_renewed", "expires_at": "...", "execution_id": "...", "task_generation": 3}
{"lease": "renewed", "renewal_sequence": 1792449287637, "lease_deadline_ms": 1792449527637, "execution_id": "...", "task_generation": 3}
{"lease": "lost", "reason": "lease_expired", "execution_id": "...", "task_generation": 3}
```

Read a worker's lease events across a rollout:

```bash
kubectl logs <worker-pod> -n <namespace> | grep '"lease"'
kubectl logs <worker-pod> -n <namespace> | grep '"lease": "lost"'
```

| Symptom | Check |
|---|---|
| A run of `renewal_failed` lines with status 503, then `credential_renewed` | Expected during a rollout: the worker kept its lease. |
| `lost` with `lease_expired` | The controller was unavailable for 240 seconds after the last `renewed` line. Check the controller rollout and its lease takeover. |
| `lost` with `credential_refused_401` | The grant expired before a renewal succeeded. Check that the renewal interval and grant lifetime still keep the relation above. |
| `lost` with `generation_changed` | The task moved to another attempt; the controller no longer recognises this execution as current. |
| The supervisor exits 70 | Its summary line names the reason; `lease_lost` means the renewal thread gave the lease up. |

The delivered regression tests cover a worker that keeps its lease through a 225 second renewal outage, longer than
the old 60 second lease, and a worker whose controller stays gone, which loses its lease exactly 240 seconds after
its last acknowledgement. [Pull request #4248](https://github.com/the-cloud-clockwork/agentihooks/pull/4248)
records a [red run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39065609729) on the tests alone
and a [green run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39067755131) with the change. The
pull request does not record a live controller rollout on Anton.

### Staged and prerequisite pull requests

A task that lands in stages, or registers a prerequisite pull request before its own, declares the scope each such pull request delivers when it records it:

```bash
agentihooks swarm <id> pr <prerequisite-pull-request-url> --prerequisite "tests that accept both gate states"
agentihooks swarm <id> pr <stage-pull-request-url> --stage "the ledger field and its validation"
agentihooks swarm <id> pr <final-pull-request-url>
```

The task keeps each declaration in `pull_scopes`, a map from the pull request URL to its kind, `stage` or `prerequisite`, and its nonempty scope. The intent check grades a declared pull request against its declared scope alone, without the whole task text or the task's plan lines, and the parent intent stamped on its body names that scope in place of the task text. A declaration needs a GitHub pull request URL. A changed declaration is judged again. A pull request recorded without `--stage` or `--prerequisite` is the task's final pull request and is graded against the whole task contract; recording a declared pull request again without either option drops its declaration. A blank scope is refused, and one pull request declares one kind.

`swarm merge queue` admits every declared pull request of the claimant's task as well as its final one, so a task queues its stages and prerequisites itself in the order they must land, and each queue journal record names the task.

### Proof loop health findings

A `proof loop` finding identifies a task with **more than two reruns** or
**more than three review rounds**, using the default caps. The health pass
counts started agent lives and recorded review counters; moves into pull
request state alone do not count as review rounds.

#### Which starts count

Started lives are read in start order for each task. The first started life
never counts as a rerun, even when it has an excluded restart cause. Each later
started life counts unless its recorded `after` cause excludes it:

| Recorded cause | Meaning | Counts as a rerun? |
|---|---|---|
| `watchdog` | The stall watchdog reopened the task | No |
| `park` | A continuation after `swarm park` | No |
| `master` | The last recorded task state writer was a master | No |
| Empty or absent | An ordinary restart with no recorded exclusion | Yes, after the first started life |

The controller records these causes at launch; operators do not need to edit
launch history. A failed launch that never reached `started` does not count.
Exclusions apply to the marked start, so a later ordinary restart still counts.
A start whose pull request head moved is also excluded; see
[pull request head changes](#pull-request-head-changes).

With no review counter over its cap and no change of recorded head:

| Started lives in order | Counted reruns | Default finding? |
|---|---|---|
| First life, then four parked continuations | 0 | No |
| First life, watchdog continuation, master continuation | 0 | No |
| First life, then two ordinary restarts | 2 | No |
| First life, then three ordinary restarts | 3 | Yes |
| First life marked `park`, then three ordinary restarts | 3 | Yes |

Review rounds use the **largest individual review counter** for the task,
not their sum. For example, three rounds before the pull request and one on
its first pull request give a review count of three. Four in one counter
exceed the default cap. See [review round counters](#review-round-counters)
for how those counters are separated and for the review gate's own limits.

#### Pull request head changes

A life that pushes a new pull request head made progress, so the next start is
not a rerun. When the tick starts a life, it records in the started launch row
the head commit of the task's pull request at that moment. That one value is
the head the new life starts on, which is where the previous life left it:

| Recorded `head` | When | Comparable? |
|---|---|---|
| Commit SHA | The task has a pull request and GitHub returned its head | Yes |
| Empty string | The task has no pull request yet | Yes |
| `null` | The head read failed, including a GitHub rate limit, or the row predates head recording | No |

The health pass compares each started life with the previous started life of
the same task. The later start is excluded from the rerun count when both
recorded heads are comparable and differ. An empty head followed by a SHA is a
change, because a pull request appeared between the two starts; a SHA followed
by an empty head is a change as well. Two equal heads, two empty heads, or a
`null` head on either side leave the start counted, unless its `after` cause
excludes it. An `after` exclusion and a head change are independent; either one
excludes the start.

| Recorded heads of started lives in order | Counted reruns | Default finding? |
|---|---|---|
| empty, `a`, `b`, `c`, `d` | 0 | No |
| `a`, `a`, `b`, `b`, `b`, `c`, `c` | 4 | Yes |
| empty, empty, empty, empty | 3 | Yes |
| `null`, `a`, `null`, `b` | 3 | Yes |
| `a`, empty, empty, empty | 2 | No |

In the second row the starts that keep `a`, keep `b` twice and keep `c` count;
the moves to `b` and to `c` do not. A task whose agents keep restarting after
merge queue ejections or dev breaks, and push a fix each life, therefore raises
no rerun based proof loop finding; review rounds over their cap still raise
one. A task whose lives end on the head they started on still does. Review
round counting does not use heads.

Launch rows recorded before head recording shipped have no `head` and read as
`null`, so they count as before. A head read that fails at one start makes
that start incomparable with both the previous and the next start, so both
can count; later pairs are compared normally.

#### Configure the caps

| Environment variable | Default | Finding condition |
|---|---|---|
| `AGENTIHOOKS_HEALTH_RERUNS` | `2` | Counted reruns strictly greater than this value |
| `AGENTIHOOKS_HEALTH_REVIEW_ROUNDS` | `3` | Largest review counter strictly greater than this value |

Values must be positive integers; zero, negative and nonnumeric values retain
the defaults. Set them in the environment of the process running the health
pass. For a manual status read with caps of four reruns and five review rounds:

```bash
AGENTIHOOKS_HEALTH_RERUNS=4 \
AGENTIHOOKS_HEALTH_REVIEW_ROUNDS=5 \
  agentihooks swarm <slug> status --json
```

Five counted reruns or six rounds in one counter would exceed these caps.
This command configures only that invocation; configure the controller's
launch environment for scheduled health passes. These health settings do not
raise the review gate's three round limit or the separate claim cap. A start
after a watchdog reopen still spends a claim even though it is excluded from
the proof loop rerun count.

#### Inspect and judge a finding

```bash
agentihooks swarm <slug> status --json
```

Read the finding's task, total starts, counted reruns and review rounds.
Total starts can be high while counted reruns remain zero. Compare launch
causes and head changes with the task's history before calling it a proof loop;
a master hold or repeated parks alone are not evidence of repeated proof work.
The finding needs no verdict: status counts it under `proof loop`, and the
slave acts only when that count rises. Nothing rewrites launch history or
changes either cap. If an excluded restart is still counted, check
whether its started row retained the cause. Historical rows without a cause
are treated as ordinary starts. The delivered change has a known gap if Redis
fails between consuming a restart mark and recording the started row: the
cause can be lost. Redis outage holds prevent spawning during an outage, but
do not reconstruct a missing cause.

[Pull request #3583](https://github.com/the-cloud-clockwork/agentihooks/pull/3583)
records the restart exclusion change and its regression proofs, including a
chain consisting only of parks. Its
[green Tests run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/38937553476)
validates the implementation; it does not establish a live reduction in false
findings. Comparing before and after rates requires equal windows after the
running controller has loaded the correction.

If a restart that pushed a new head is still counted, read the `head` of that
started row and of the previous one. A `null` on either side means the head
read failed or the row predates head recording; the start counts and the
retained history cannot show the move. Equal recorded heads mean the head did
not move between the two starts, whatever else the previous life did. Only the
head at each start is recorded, so a life that pushed and then force pushed
back to the head it started on reads as unchanged.

[Pull request #4344](https://github.com/the-cloud-clockwork/agentihooks/pull/4344)
records the head comparison and its regression proofs for moving heads,
repeated heads, tasks without a pull request and rows without a recorded head.
It addresses proof loop findings judged false positive because every extra
life followed a dev break or a merge queue ejection and pushed a new head.

### Stalled activity findings

A `stalled` health finding means a pane reports `working` while its recorded
tool activity has been quiet for at least `AGENTIHOOKS_HEALTH_STALLED_MINUTES`
(default **10**). A pane that is not working, or an agent with no recorded
tool timestamp, does not produce this finding. Inspect the finding through:

```bash
agentihooks swarm <slug> status --json
```

Compare the finding with recent tool calls and the agent's progress. Inbox
messages and task changes can show that work continued, but successful commands
alone do not establish that the hook retained the identity needed to record
activity. A finding is evidence to investigate; the master or operator judges
it with `verdict`. For a master the same threshold also triggers the
[stalled master recycle](#stalled-master-recycle).

#### Wrapper loss and swarm identity

A launched Claude agent can keep running after its agentihooks wrapper exits.
Its process is then reparented, so the hook's parent walk no longer reaches the
original launcher. Before the correction delivered in
[pull request 3906](https://github.com/the-cloud-clockwork/agentihooks/pull/3906),
that condition caused hooks to treat the agent as nested and drop its swarm
identity. Tool calls continued while activity recording returned early, leaving
the stall clock frozen and producing false findings.

The hook now checks the launcher's terminal session when its parent walk sees
one agent but misses the launcher. The launched agent keeps its identity when
it is the only recognized agent in that session. This requires no manual
identity repair or new setting. A recognized agent in another terminal session,
a session containing another agent, or an agent nested inside an orphaned
agent remains isolated from the outer swarm identity. Consecutive processes
with the same agent command name are treated as one wrapper chain.

The check recognizes Claude and Codex process names. This correction does not
establish Copilot orphan recovery or explain why a wrapper exited.

#### Configure the threshold

Set the threshold in the environment used by the health pass. For a manually
invoked tick, this example raises it to twenty minutes for that invocation:

```bash
AGENTIHOOKS_HEALTH_STALLED_MINUTES=20 agentihooks swarm tick
```

For a timer or controller, supply the variable through that service's managed
environment so later passes use the same value. Setting it only in a worker
shell does not configure a separately running health pass. Raising the threshold
changes when the finding appears; it does not repair a frozen activity record.

#### Investigate an active agent reported as stalled

1. Read `status --json` and compare the reported inactivity with recent tool
   calls, progress and task changes. Successful hook execution with a frozen
   activity clock matches the symptom investigated in
   [issue 3899](https://github.com/the-cloud-clockwork/agentihooks/issues/3899).
2. Confirm the running hook installation includes the correction. Use read-only
   process diagnostics to compare the agent's parent and terminal session with
   the launcher when investigating wrapper loss; do not dump its environment.
3. Observe a subsequent tool call and the next health pass. If inactivity still
   grows, retain the hook and process evidence for investigation. Do not remove
   `AGENTIHOOKS_SWARM_LAUNCHER` to force identity acceptance: it protects nested
   sessions from inheriting the outer task.
4. The finding needs no verdict: status counts it per kind, and the slave acts
   only when that count rises.

Nothing here updates the activity clock. See [Outage holds and recovery](#outage-holds-and-recovery) for provider
or Redis outages, which have their own hold and resume behavior.

### Stalled master recycle

A master that shows busy with no tool call past the stall threshold is recycled by its swarm's tick through a
recovery handoff in the same seat, so a stalled master never waits on the operator to stop it. A proof swarm's
controls accept only the operator and a live master, so no engineer, ci or planner agent can stop a stalled proof master.

Every tick of a swarm that is not stopping or stopped checks the swarm's live master. Its stall clock runs only
when all of these hold:

| Clock runs only when | Reason |
|---|---|
| The master's pane reports `working` | An idle or waiting pane is not stalled. |
| The master has no declared wait (`swarm <id> wait`) | A declared wait is work in progress. |
| The master has recorded at least one tool call and its end | A master whose first call is still running is inside a tool call. |
| No tool call it began is still open | A long Bash, Monitor or Agent call, including an Agent call whose subagent runs its own tools, is never interrupted. |
| Its session started more than six minutes ago | The startup grace covers launch. |

The quiet time counts from the later of the last tool call's end and the session start. Once it reaches
`AGENTIHOOKS_HEALTH_STALLED_MINUTES` (default 10, the same threshold as the [stalled finding](#stalled-activity-findings)),
the tick acts in this order:

1. **Proof swarm with a blocked parent task.** When the swarm is a proof swarm (`proof-<code>-<task>-<n>`) whose
   creating task in its parent swarm is blocked, the tick sets the swarm to `stopping` instead of recycling the master.
   The task id is compared without case or punctuation, so `t1199` and `T-1199` match. The tick journal line is
   `stopped proof swarm <id>: its parent task is blocked and its master <name> stalled`.
2. **Ask for a handoff.** A live master gets the same inbox item every master retire sends, asking it to write a
   Handoff v2 and submit it with `agentihooks swarm <id> handoff <doc>`, and the tick waits up to
   `AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES` (default 5). The journal lines are `asked <name> for a handoff before
   retiring it: busy with no tool call for <n> minutes`, then `waiting on <name>'s handoff ...` on each later tick.
   A master that hands off is replaced from its own document, as in [The master](#the-master).
3. **Recycle.** At the deadline, or at once when the wait is 0 or the master is not live, the tick stores a recovery
   handoff for the master seat, records a transfer with reason `stalled`, and marks the master `finished`. It never
   kills the process here. The next master starts in the same seat from that handoff. The journal line is
   `recycled master <name> in its seat after <n> minutes busy with no tool call`.

While the ask is pending, the tick withdraws it as soon as the clock stops or falls back under the threshold: the
master starts or finishes a tool call, declares a wait, or its pane leaves `working`. It closes the ask item as done
with `the master resumed work` in every one of these cases, including a pane that went idle. Retire requests raised
for other reasons are left alone.

The recovery handoff is runtime written. Its envelope carries reason `recycle`, the master's name and seat and the
ledger; its body marks Done, Stopped at and Decisions and promises as `unknown`, because the stalled master reported
nothing, and its Next tells the successor to re-read the ledger and the master inbox. The successor reads the master
inbox first.

#### How the hooks feed the stall clock

The clock reads the per agent activity records under `~/.agentihooks/swarm-activity/<id>/`, written by the swarm
session's hooks:

| Hook | Record |
|---|---|
| `PreToolUse` | The call's time (`<name>.last`) and an open marker named by its `tool_use_id` (`<name>.open/<id>`). |
| `PostToolUse` and `PostToolUseFailure` | The call's end time (`<name>.done`), and removes its open marker. Claude reports failed calls only through `PostToolUseFailure`, which the base settings wire to the same hook. |
| A `PreToolUse` the hook denies | Ends the call the same way, since a denied call gets neither post hook. |
| `Stop` (heartbeat turns idle) | Drops every open marker left over at turn end. |

A call id that is not 1 to 128 letters, digits, `_` or `-` records no open marker. An installation that predates the
`PostToolUseFailure` entry needs `agentihooks init` again to install it; without it a failed call's marker stays until
turn end.

#### Configure

The threshold and handoff wait are read by the process that runs the tick. For normal operation set them in the
swarm timer's or controller's managed environment, as in [Configure the threshold](#configure-the-threshold), since
the timer starts each tick as its own child process. A prefix on a manual tick affects only that invocation:

```bash
# Manual tick: recycle after 20 quiet minutes and give the master 3 minutes to hand off
AGENTIHOOKS_HEALTH_STALLED_MINUTES=20 AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES=3 agentihooks swarm tick
```

`AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES=0` recycles without asking. There is no separate switch: raising the
threshold delays the recycle.

#### Check a recycle

```bash
# Ask, wait, recycle and proof swarm stop lines from the tick journal
TZ=UTC journalctl --user -u agentihooks-swarm.service --since "-1 day" --until now --no-pager \
  | grep -E "busy with no tool call|stopped proof swarm"

# Recorded transfers; a stalled master recycle has reason "stalled"
agentihooks swarm <id> status --json | jq '.transfers[] | select(.reason == "stalled")'

# Tool calls the master still has open; an entry here holds the clock
ls ~/.agentihooks/swarm-activity/<id>/<master name>.open/
```

| Symptom | Cause and check |
|---|---|
| A master busy for longer than the threshold is not recycled | A tool call is still open, it declared a wait, its pane does not read `working`, or the swarm is stopping. List its open markers; a leftover one from a failed call means the `PostToolUseFailure` hook is not installed. |
| The ask arrives but the master keeps working | Expected: its next tool call withdraws the ask as resumed. |
| A proof swarm stopped instead of recycling its master | Its parent task is blocked. Nothing restarts the proof swarm when the parent task is unblocked; run `agentihooks swarm <id> start` with the proof's own `LEDGER_DIR` to continue the proof. |
| The successor starts with unknown Done and Stopped at | Expected for a recovery handoff; it rebuilds its state from the ledger and the master inbox. |

### Master on a Claude login limit

Every tick of a swarm that is not stopping or stopped reads the live front door master pane. A master whose pane ended its turn on a Claude login limit error, while the operator is not at its pane, is recycled in its seat at once, at most once per fifteen minutes, so its relaunch takes another stored login; a repeat with no spare stored login raises one master login alert. A master held on a question panel, a permission prompt or an interrupted prompt is never woken or recycled by the tick.

### Early end findings

A tick pass ends early when a step reads a pass value that no step stored, usually because the step that writes it
was held or ran past its budget. Such a pass still stamps its finish and the heartbeat, so the stale watcher sees a
live tick. Each early end counts against the value it missed; an early end on another value starts the count again
at one, and a full pass clears it. Once the count reaches `AGENTIHOOKS_HEALTH_EARLY_ENDS` (3), `agentihooks swarm
<id> status` shows one `early end` finding that names the value and the count. The finding is information only and
stops nothing.

### Harness pin findings

A lane whose `agent` is `claude` or `codex` gets seats from that harness only, however many free seats the other
harness has. Each capacity pass stores every pinned lane with its quota decision: the pin, the time a pass first saw
it, the other harness's free quota seats, and the ready lane tasks the pass placed nowhere while the lane sat below its
ceiling. The swarm config keeps no time for a pin, so its age counts from the first pass that saw it. Moving the pin
to the other harness starts the age again; clearing it does too once a capacity pass runs while the lane is unpinned,
so a clear and a new pin between two passes keep the old age.

`agentihooks swarm <id> status` shows one quota line per pinned lane under quota capacity, and raises one `harness
pin` finding for a pinned lane whose other harness has free seats while ready tasks wait. The finding names the lane,
the pin and its age, the free seats and the waiting tasks. It reports only: the pin stays until someone sets the lane
agent back to `auto`.

A pin left in place after its reason has passed keeps work off the other harness without any error; this finding
makes such a pin show in status.

#### How a lane gets pinned

The capacity pass checks the `eng`, `ci` and `plan` lanes. A lane is pinned when its `agent` field is `claude` or
`codex`; `auto`, the default, and an unset field offer both harnesses. The `master` lane is never checked. A lane
agent is set in three ways:

| Source | Effect |
|---|---|
| `agentihooks swarm <id> set <lane>-agent=claude`, `=codex` or `=auto` | Pins the lane, moves the pin to the other harness, or clears it. Any other value is refused with `lane <lane> agent must be one of ('auto', 'claude', 'codex')`. |
| A template's lane `agent` at `swarm create` | The swarm starts pinned. Of the built-in templates, `codex-ci` pins eng to Claude and ci to Codex, and `codex-only` and `claude-only` pin every lane; see [Templates](#templates). |
| The bottleneck remedy | Moves an `eng` or `ci` lane that is already pinned to the stuck harness onto the other harness; it never pins an `auto` lane. The move restarts the pin age. See [Spawn holds in the stage report](#spawn-holds-in-the-stage-report). |

A task's `requires_harness` field is not a lane pin. It decides the harness for that task alone and creates no pin
entry and no finding.

#### What each capacity pass stores

The tick's `quota notice` step runs the capacity pass and writes the quota capacity decision to the swarm's
`quota-capacity` key. For each pinned lane the decision holds one entry under `pins`; `agentihooks swarm <id> status
--json` shows it as `quota_capacity.pins.<lane>`. With no pinned lane the decision has no `pins` key.

A quota step that runs out of time, or whose inputs change while it computes, stores nothing. The pass goes on with the
last stored decision and lists `skipped quota notice` among its actions. The reason is on the controller's standard
error, and the pass record lists `scripts.swarm.quota_notice.refresh` among its `failed_steps`.

| Field | Value |
|---|---|
| `agent` | The pinned harness, `claude` or `codex`. |
| `since` | The time in milliseconds when a capacity pass first saw this pin. A pass keeps it while the lane stays pinned to the same harness, and sets it to the pass time when the pin is new or names the other harness. A lane that goes back to `auto` drops its entry, so a later pin starts a new age. |
| `other` | The harness the pin leaves out. |
| `free` | The other harness's free quota seats: each account's session cap minus its live sessions, never below zero, summed over the accounts that are not API key accounts and carry no quota handoff warning. It is counted before the pass places anything, and it is the same number as `free quota seats` on the scaling line. |
| `waiting` | The ids of the ready lane tasks this pass placed on no seat. Tasks skipped for a fresh placement refusal never count. The list is empty unless the lane's agents, plus those this pass placed, stay below the lane cap (`max-eng-agents`, `max-ci-agents` or `max-plan-agents`): ready tasks behind a full lane wait on the cap, not on the pin. |

#### When the finding raises and clears

Swarm status raises one `harness pin` finding per lane while all three conditions hold on the stored decision:

| Condition | Read from |
|---|---|
| The lane has a pin entry | `pins.<lane>` |
| The other harness has at least one free quota seat | `pins.<lane>.free` |
| At least one ready lane task waits | `pins.<lane>.waiting` |

There is no age threshold and no setting: the finding raises as soon as one stored decision meets all three. It
clears once a capacity pass stores a decision where any condition fails, for example when the lane goes back to
`auto`, the other harness fills up, the pinned harness places the waiting tasks or the lane reaches its cap. Its
measure is the number of waiting tasks.

#### What status shows

The quota pin line prints after the scaling line and before the host and account lines, one per pinned lane in lane
name order. It prints for every pin, also when no finding raises; with no waiting task it ends at `0 ready tasks
wait`. A swarm whose eng lane has run on Claude for six days, with every Claude account open but at its session cap
and Codex free, shows:

```text
quota capacity eng 3 of 3, ci 1 of 1, plan 1 of 1, review 0 of 0, changed 12 minutes ago, because the configured caps are in force under manual scaling; ci and plan have no more ready tasks; accounts have quota; Claude has 0 free seats and Codex has 6 free seats
scaling manual, live of ceiling eng 2 of 3, ci 0 of 1, plan 0 of 1, review 0 of 0, free quota seats claude 0 and codex 6
lane eng pinned to claude, first seen 6d04h ago: codex has 6 free quota seats and 2 ready tasks wait: t12, t15
```

The findings block of the same status shows:

```text
finding  harness pin  eng: Lane eng is pinned to Claude, first seen 6d04h ago, while Codex has 6 free quota seats and 2 ready tasks wait
  - The eng lane agent is claude, so capacity offers its tasks only Claude seats
  - Codex free quota seats: 6
  - Ready eng tasks waiting: t12, t15
  - Pin first seen by the capacity pass 6d04h ago
  threshold a free seat on the other harness
  id harness-pin/eng
  last outcome none recorded
  rows none in the ledger events
```

The age is written as minutes under an hour (`5m`), hours and minutes under a day (`2h05m`), and days and hours
after that (`6d04h`). The summary names the harnesses `Claude` and `Codex`; the quota line prints the lane field
value, `claude` or `codex`, and the first evidence line prints both. The subject is a lane, not an agent or task, so
the last outcome and rows lines print their placeholders, `none recorded` and `none in the ledger events`.

#### Delivery and verdicts

The tick's findings pass counts the visible findings per kind and sends one inbox item from `swarm` to the
swarm's lead master seat, which the inbox hands to its live slave, only when a kind's count rose since the last pass:

```text
Health findings on swarm <id>: harness pin rose from 0 to 1. Read agentihooks swarm <id> status and act on the rise.
```

A count that holds or falls sends nothing, and no finding gets a verdict of its own. Status prints the findings as one
`findings` line of counts per kind. The verdict command still records a verdict on an old finding: it hides the finding
for `AGENTIHOOKS_HEALTH_COOLDOWN_MINUTES` (60), after which it comes back only when more tasks wait than when it was
judged. Only a registered master, its slave or the operator may give one.

#### Investigate and clear a pin

```bash
agentihooks swarm <id> status
agentihooks swarm <id> status --json
```

1. Read the quota pin line and the `free quota seats` part of the scaling line. Free seats on the other harness and
   waiting tasks mean the pin keeps work off seats that could take it.
2. In the JSON, compare `config.lanes.<lane>.agent` with `quota_capacity.pins.<lane>`. The `since` time shows how
   long the capacity pass has seen the pin.
3. Clear a pin that no longer has a reason:

   ```bash
   agentihooks swarm <id> set eng-agent=auto
   ```

   The next capacity pass stores no entry for the lane, and the quota line and the finding go away. To move the pin
   instead, set the lane to the other harness; its age starts again.
4. Keep a pin that is deliberate, such as a `codex-only` swarm or a profile that needs one harness; the finding needs
   no verdict and raises no item while its count holds.

The age counts from the first capacity pass that saw the pin, so a pin set while the tick was stopped, or before the
release that added this finding, reads younger than it is. `free` counts quota seats only; a free seat there does not
mean a host has room to launch the agent.

### Missing skill findings

A `missing skill` health finding means a profile names a front door skill that nobody ships, and a live agent's home
was rendered without it. The seat works; only that skill is gone. There is one finding per skill:

```text
finding  missing skill  fold-tasks: profiles dispatcher, master name the skill fold-tasks, which nobody ships
  - nearest: fold-notes
  - agents dispatcher@a1b2c3-0002, master@a1b2c3-0001
  threshold every skill a profile names ships with the package, a bundle or a plugin
  id missing-skill/fold-tasks
```

The names come from the profile validation each agent reports at launch, on a hive too. Take the skill out of the
profile's `disclosure.skills`, correct it to the nearest match or ship it again. The finding clears once no live agent
runs from a home without the skill. See [Missing skills](../reference/progressive-disclosure.md#missing-skills).

### Spawn stall findings

A `spawn stall` health finding means the swarm could have launched an agent for ten minutes and launched none. The
tick checks for it at the end of every pass, after its spawn pass, so the finding reflects what that pass just tried.

#### When the stall clock runs

Each pass observes the swarm once. The stall clock runs only while every condition below holds:

| Condition | Read from |
|---|---|
| The swarm is `running` | the swarm config |
| A lane has ready work | the ready tasks of the watched ledger, without the tasks that recorded a placement wait since the previous pass |
| The quota capacity decision places at least one agent | the same quota and seat decision the spawn pass uses |
| The host room is not zero | the [Local host room](#local-host-room) or [Deployed host capacity](#deployed-host-capacity) reading |
| The local agent cap did not hold the lane | the latest local cap refusal, described below |

A pass that fails any condition clears the clock. The clock also starts over when a new agent launch appears, so it
measures time since the last launch while launching was possible. Once it has run for ten minutes the finding shows in
`agentihooks swarm <id> status`.

#### The local agent cap hold

With hive placement on, an eng, ci, review, plan or dispatch spawn that no hive takes runs in the local machine's herdr panes
while that machine runs fewer worker agents than `local-max-agents`, counted across every swarm on the machine (see
[Hive placement for one swarm on a local machine](hives.md#hive-placement-for-one-swarm-on-a-local-machine)). At that
cap the spawn waits, and the tick records the refusal for the swarm: the machine, the agents it counted, the maximum and
the time.

A pass treats the lane as held by the cap, and clears the stall clock, when both are true:

1. The latest local cap refusal was recorded at or after the previous pass's observation, so the cap refused a spawn
   during this pass.
2. That machine's local slots still read at or above the recorded maximum. The count is the union of the local worker
   agents recorded by every swarm for this machine's hive (not masters, and not those still starting or ended) and
   every named Claude or Codex session running on the machine that is not a master, plus local slot claims made in
   the last five minutes whose agent has not yet appeared.

With one local slot free the hold does not apply, and the clock keeps running; ten minutes of that still raise the
finding. A refusal from an earlier pass, or one recorded for another machine whose slots have since freed, holds
nothing. The swarm keeps only its latest local cap refusal, so each new refusal replaces the one before. On a swarm's
first observation there is no previous pass, and any stored refusal counts.

Every local slot claim, granted or refused, writes one line to the tick journal with the names it counted:

```text
<slug>: local slot claim <agent> for <task> on <machine> counted <n> of <maximum>: <names>
```

`<names>` is the sorted, comma separated list behind `<n>`: a running agent by its bare name, a pending claim as
`<slug>/<agent>`. A claim is refused when `<n>` is at or above `<maximum>`. The claim leaves out agents on its own task
in its own swarm, so a successor does not count its predecessor. Read the lines of the last hour:

```bash
TZ=UTC journalctl --user -u agentihooks-swarm.service \
  --since "1 hour ago" --until now -g "local slot claim" --no-pager
```

```text
rig-grade-swarm: local slot claim new for t9 on workstation counted 3 of 6: ci@cccccc-0001, doctor/pending, engineer@bbbbbb-0001
```

The [Doctor slot census detector](#doctor-slot-census-detector) compares each line with the recorded agents live at that instant.

The fix shipped in [pull request 6322](https://github.com/the-cloud-clockwork/agentihooks/pull/6322). Before
it, a full cap shared by two swarms on the operator's machine raised spawn stall on each of them, and masters closed
the finding by hand.

The Doctor measured the fix by counting spawn stall items in each master's inbox, with the same census script over two
equal 24 hour windows: 14 items on `rig-grade-swarm` and 10 on `rig-grade-swarm-doctor` in the day ending about 12:30
UTC on 23 October, against 0 and 0 in the day from 13:35:49 UTC on 23 October, when the ledger server code stamp
showed the merged fix loaded. Run again with the end time 12:30 UTC on 23 October, the same script still
read 14 and 10. The cap stayed in
play through the after window, with 116 local cap observations between 09:34 and 10:34 UTC on 24 October.

#### The finding and its delivery

| Field | Value |
|---|---|
| kind | `spawn stall` |
| subject | the swarm |
| summary | `No agent has launched for ten minutes` |
| evidence, first line | `A lane has a free seat, quota and claimable work` |
| evidence, when present | `Admission refusals, latest first: ...`, each hive refusal reason with its host and task count, and the local cap as `local cap on <machine> (<taken> of <maximum> agents)` when it refused during the stall |
| evidence, when present | `The next free place is kept for ordered focused task <task>, last refused on <hive>: <reason>`, the task or waiting handoff every other ready task waits behind; `which no hive asked for` when the hub refused it on no hive during the stall |
| evidence, when present | `Last failed step <step>: <error>`, the latest tick step that failed during the stall |

The first pass that sees the finding sends one inbox item from `swarm` to the swarm's master seat,
`master@<id>`, with the summary and evidence. If that item is still open ten minutes later, the tick posts the same
text once as a ledger notice. A new stall, after the clock clears and starts again, sends a new item.

#### Investigate a spawn stall

```bash
agentihooks swarm <id> status --json
agentihooks hive list
```

1. Read the `Admission refusals` evidence line. A `local cap on <machine> (8 of 8 agents)` entry with a raised finding
   means the cap refused at some point in the stall but did not hold at the last pass: a slot was free at that pass,
   or the refusal was recorded before it.
2. Count what the cap counts on the named machine: the local worker agents in each swarm's `status`, plus any other
   named Claude or Codex session running there that is not a master. A count under `local-max-agents` with no launch
   means the spawn waited on something else; the other refusal reasons name it.
3. A finding with no refusal line and no failed step carries no recorded hold. Compare the lane caps, scaling mode and
   agents in `status` with the conditions above; the finding needs no verdict.

Raising `agentihooks swarm <id> set local-max-agents=N` lets more local spawns through; it is an operator decision
about the machine, not a remedy for the finding.

### Stall watchdog

Each tick, after the ready merge pass, the stall watchdog checks every task in `claimed` or `pr` state that has a
pull request, and every lane. A case past its limit sends an alert; the watchdog never reopens or stops a task.

| Case | When it counts | Default limit | Setting |
|---|---|---|---|
| green and not queued | Checks resolved and passing, not queued, not a draft, and the task not awaiting a ready merge | 10 minutes | `AGENTIHOOKS_STALL_GREEN_MINUTES` |
| red with no push | Checks resolved and failing, not queued, not a draft, latest run not cancelled, failures not all older than the latest reopen or queue entry | 15 minutes | `AGENTIHOOKS_STALL_RED_MINUTES` |
| owner not live | No case above, and the claimant has no live session | 10 minutes | `AGENTIHOOKS_STALL_OWNER_MINUTES` |
| unmergeable or dropped from the queue | Outside the queue and conflicting, or previously seen queued and now outside it with no required checks pending; owner not working on it, not a draft | 5 minutes | `AGENTIHOOKS_STALL_UNMERGEABLE_MINUTES` |
| ready and unclaimed while its lane is full | Ready tasks wait while every configured seat of the lane is taken, accounts show free seats and scaling is not manual; alert only, closed once the lane frees or the task is claimed | 15 minutes | `AGENTIHOOKS_STALL_UNCLAIMED_MINUTES` |

A setting takes a positive whole number of minutes; any other value keeps the default. Time inside an open
[outage](#outage-holds-and-recovery) does not count.

#### When the clock starts

The green, red and unmergeable cases count from the latest of these moments:

- for green and unmergeable, the first tick of an unbroken run of ticks that saw the case; for red, the last push
  or the moment the checks turned red, whichever is later,
- the last push to the pull request,
- the start of the owner's current session on the task,
- the moment the tick last ended the owner's wait.

The start of a green, unmergeable or owner not live case is a mark that lives only from one pass to the next. A pass
that does not see the case drops the mark, and the next sighting starts a fresh clock. A pass that skips the task
because something holds it drops the mark too, unless that stall already sent its alert, open or answered, and the
pass still sees the same case: then the mark keeps its start, and after the hold only a later moment of the list above
restarts the limit. A marked stall that had not alerted, or that began after the task's last alert, gets its full limit
once the hold ends. The red case has no mark and counts from the moments of the list alone.

The last moment gives a woken owner the full limit. The tick ends the owner's waits, such as a wait on checks, merge
or intent, in the same pass that runs the watchdog, so without it the pass that ended an owner's wait on checks
could also reopen the task as green for ten minutes before the owner had a turn to queue it. Only a wait the tick
ends records this moment, kept for 24 hours; a wait the owner declares or ends itself leaves it unchanged. The owner
not live case counts from the first tick of an unbroken run that saw it and ignores these moments.

#### What holds the watchdog

The watchdog skips a task, for every case, while:

- any task it depends on is not done,
- its ready record, or its owner's declared wait, names a dependency that is not yet met.

A wait on the task's own pull request holds nothing: a green pull request still counts while its owner waits on its
checks, and the owner queues it once they pass.

#### Requeued pull requests and refreshed checks

A pull request that leaves the merge queue can start fresh checks before it returns. While required checks on
its current head are pending, the watchdog does not count its absence from the queue as a drop. Once it is back
in the queue, it is also excluded from the green, red and unmergeable cases, whatever its queue position.
There is no special queue position limit for this protection.

The pending check protection applies to the dropped queue case. An actual merge conflict can still qualify as
unmergeable, and an absent claimant can still qualify as owner not live. Drafts and a live owner recorded as
`working` hold the unmergeable case. A pull request previously seen queued that stays outside the queue with
settled checks can still qualify as dropped after the configured limit, five minutes by default.

For the red case, the watchdog uses checks on the current head and the latest reopen or merge queue entry event.
When every failing check has a known start time before that event, the failures are stale and do not qualify as
red with no push. A failure that starts at or after the event remains eligible once checks resolve; if a failure
has no start time, the watchdog cannot establish that all failures are stale. Check start time falls back to
creation time when needed. Reopening or requeueing does not erase a fresh failure.

Before acting on a pull request case past its limit, the watchdog makes an uncached GitHub read and judges that
fresh state again. It acts only if that read still qualifies for a case past its limit. This prevents a snapshot
taken before the tick's merge pass queued a pull request from stopping the owner after queue entry. A failed
read, or a pull request that is no longer open, holds the action for that pass. The extra read occurs only for
a candidate already past its limit; a failed read is reconsidered on a later tick.

For example, after requeueing a reviewed pull request, its claimant can inspect the queue and declare the wait:

```bash
agentihooks swarm <slug> merge state <pr-url>
agentihooks swarm <slug> wait --on merge <pr-url>
```

If it is outside the queue while refreshed checks run, wait on those checks instead:

```bash
agentihooks swarm <slug> wait --on checks <pr-url>
```

Once the required checks pass and review is closed, queue it and wait on the merge:

```bash
agentihooks swarm <slug> merge queue <pr-url>
agentihooks swarm <slug> wait --on merge <pr-url>
```

Declaring a wait on the task's own pull request does not disable the watchdog. The observed queue and check state
provide the protection; a green request left unqueued or an owner with no live session remains subject to the
other cases. See [ready merge pass queue exits](#ready-merge-pass-queue-exits) for tasks whose owners already
released their seats with `swarm ready`.

#### Configure watchdog limits

Configure limits in the environment of the process running the tick, for example:

```bash
export AGENTIHOOKS_STALL_UNMERGEABLE_MINUTES=10
export AGENTIHOOKS_STALL_RED_MINUTES=20
```

These values give a genuine queue drop or conflict ten minutes and a fresh red case twenty minutes, subject to
the clock resets and holds above. An export affects only processes launched with that environment; configure
the scheduled controller's launch environment for scheduled passes. Changing a limit does not change the
current-head check protection or the decision time reread.

[Pull request #4597](https://github.com/the-cloud-clockwork/agentihooks/pull/4597) delivered the refreshed check,
stale failure and decision time read safeguards. Its
[red regression run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39156484867) and
[green regression run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39157196513) record the
automated proof. They do not establish a measured reduction in live false owner stops; compare equal exposure
windows using the same false stop classification before and after the running controller loads the correction.

#### Alerts and escalation

Every case past its limit sends an inbox item from `swarm` to the master seat that owns the task, naming the task,
case, minutes, pull request, owner and action. When a task changes its kind of stall, the
alert of the new kind closes the open one once it passes its own limit, so a task never holds two open alerts; an alert of
the same kind is not repeated while its earlier item is open. An alert still open two limits after it was sent
goes to the operator's Priorities and to ntfy at `AGENTIHOOKS_STALL_NTFY_URL` (default the Anton alerts topic), with
`NTFY_USER` and `NTFY_PASS` for basic authentication. An alert ntfy accepts leaves the line
`stall alert on task <id> accepted` in the log of the tick and is never sent again. A refused one is sent again on every
pass until ntfy accepts it, its item is answered or the stall has ended, while Priorities get it once; the first refusal
ends the sends of that pass. The open alerts show as `stall` health findings in
`swarm status`.

A pull request case past its limit sends the alert only; its action reads `alert only; lane caps belong to the operator and the master`, the same text the unclaimed case uses. The watchdog never stops the owner or reopens the task. A task whose fresh ledger row has moved to another state or claimant, a green or owner case whose task now awaits a ready merge, and an owner held by an outage are left alone.

#### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| The green limit seems to restart | A push, a new owner session, the tick ending the owner's wait, a pass that did not see the case, or a pass that skipped the held task before this stall had alerted restarted the clock | Queue the pull request once its checks pass |
| A requeued request is reported as dropped | The decision may use an older installation or GitHub state different from the observed queue entry | Compare queue events, current head and required check state with the alert; verify the running controller includes the safeguards from #4597 |
| A red alert follows a reopen or requeue | A failing check started after the latest event, its start time is unknown, or the controller predates the correction | Compare the current head's check start times with the latest reopen or queue entry, then fix any fresh failure |
| Pending checks hold a queue drop but the owner still receives a stall alert | A conflict or absent owner can qualify independently | Read the alert's case; resolve the conflict or restore a live claimant |
| An overdue candidate produces no action after a GitHub read failure | The fresh read could not confirm the stall | Restore GitHub access and inspect the next tick; the watchdog holds that pass |

### Ledger event pass

Each swarm keeps a cursor on the ledger's event list. The tick reads the events written since it and sends one
inbox item from `swarm` per agent event; writes by the operator or by a master are skipped. The first pass after
the cursor is created (a new swarm, or Redis lost) only sets it. Every item is sent once, so replaying the same
ledger sends nothing.

| Event or rule | Goes to |
|---|---|
| An agent adds a follow up | The master, asked to turn it into a task, close it with a status or flag it for the operator |
| An agent adds a question | The master, asked to answer it or raise it to the operator |
| An agent blocks a task | The master, asked to read its last comment and unblock, rewrite or raise it |
| An agent closes a task as done | The master, with the pull request and proof to check |
| A follow up not added by the operator, still open 15 minutes after it was added | The master again; at 30 minutes the operator's Priorities |
| A task still in `pr` 10 minutes after its pull request merged | Its engineer, told to run `done`; at 20 minutes the master |
| A task's pull request closed without merging | Its engineer |
| A task's pull request with red checks and no push for 20 minutes | Its engineer, once per push |
| A master asks the question tool when the operator has not typed in its pane for 10 minutes | The operator's Priorities: a hook before the tool denies it and adds each question with its options as a ledger question, and the denial tells the master they moved. When the ledger takes no question from an agent, the master gets the plain refusal and holds the question. A prompt that still sits open past three ticks shows as a `master blocked on prompt` finding in `swarm status` |

A follow up already closed or flagged for the operator is not raised. Pull request state comes from `gh pr view`;
a pull request `gh` cannot read is skipped until a later tick. An engineer that is gone falls back to the master.

These items ride the same wake ladder as any other (see [Talking to the swarm](#talking-to-the-swarm)). Before
it wakes anyone, the tick closes an event item whose follow up or question was already decided on the ledger
(follow up closed or flagged, question answered or out of scope), so the master never handles a decision twice.
A task item stays until the master closes it, so a done task's proof check always reaches the master.

#### Task notices when a seat changes tasks

The three pull request notices addressed to an engineer in the table above follow the task when its seat
passes to a different live agent working on another task. The notice becomes a comment by `swarm` on the
original task, where its next claimant can read it. The new occupant receives no seat inbox item for that notice.
This applies to merged pull requests still in `pr`, pull requests closed without merging, and red checks
with no push; it does not reroute arbitrary messages sent with `msg send`.

The tick checks ownership both when sending a notice and after sending it:

| Situation | Result |
|---|---|
| The claimant's seat already has a different live occupant holding another task | Write the notice as a comment on the original task instead of sending a seat item |
| An indexed notice is still open when the seat passes to a different live occupant holding another task | Copy its text onto the original task as a `swarm` comment, remove its task index entry, and close the seat item as `done` |
| The seat is empty, or its successor holds the same task | Keep the existing seat notice for the successor |
| The claimant is no longer running when a new notice is due | Send to the task's owning master; this item is not indexed for seat relocation |

For example, an engineer receives a red checks notice for task `t17` at `eng-2@<id>`. That seat is later assigned
to an engineer working on `t23`. On a later ledger event pass, the indexed notice moves onto `t17`; the new
engineer continues `t23` without inheriting the request to fix `t17`. If the successor instead continues `t17`,
the notice stays in the seat inbox.

**Configuration and scope.** Routing is automatic in the running swarm tick; there is no separate setting or
environment variable to enable it. The ten and twenty minute notice thresholds above still apply. Notices
sent to a seat by this path are indexed with their task when sent, so relocation covers those indexed items,
not every historical seat message. Already closed items leave the index without creating another comment.
If the task is no longer in the ledger, the entry leaves the index and this pass leaves the seat item alone.

**Inspecting a notice.** Substitute your swarm id and task id in these read commands:

```bash
agentihooks swarm <id> status --json
agentihooks ledger --slug <id> show \
  | jq '.tasks[] | select(.id == "t17") | {id, state, claimed_by, comments}'
agentihooks msg inbox --of eng-2@<id>
agentihooks msg read <message-id>
```

The task's comments contain the original notice text under author `swarm`. A relocated item's close reason
reads `moved onto task t17; eng-2@<id> now holds another task`. `msg read` records receipt; use it only when
taking up that item. Reading the task comment does not fix the pull request: its next claimant must still
address the checks or finish the task as the notice requests.

| Symptom | Check and action |
|---|---|
| No seat item exists for a pull request notice | Read the original task's comments; the seat may already have changed tasks when the notice became due |
| A notice disappears from a reassigned seat | Read the original task comment and the item's close reason; relocation retains the notice on the task |
| An open notice stays at a seat | Check whether the seat is empty, continues the same task, or the item was outside this indexed notice path |
| A reassigned seat's indexed notice has not moved | Check that a tick has completed since reassignment; see [Tick heartbeat and stale watcher](#tick-heartbeat-and-stale-watcher) before diagnosing delivery |

### Priorities clear themselves

Each tick first sweeps the priorities agents raised: one whose item is done, out of scope or gone, or a task whose
pull request merged, is cleared. A priority the ledger refuses to clear is named once in the tick's stderr, does not
hold back the others and is tried again in the next pass; an outage of the ledger ends the sweep at once. Then the
tick reads the ledger events since its own `priority-cursor`. Each comment,
comment edit, answer or chat line by the operator or an agent on an item that carries a priority (a chat line
counts for an item whose id it names) asks the classifier one yes or no question, with purpose
`priority-resolve`: does this write resolve what the priority asks. A yes clears the priority, and once the ledger
cleared it comments the classifier's verdict on the item, marks a follow up done and records an operator comment on a
question as its answer. When the ledger refuses that clear, no comment is posted: the refusal and its reason go to
the tick's stderr, and the clear is kept in the `priority-refused` record of the swarm and sent again on the next pass
without asking the classifier. It is forgotten once the priority is gone, was raised again after the write or became
an operator decision that the write does not count for. A no, or no classifier answer, leaves it. A priority that waits on an operator decision (a question, a task
awaiting merge approval, a follow up flagged for the operator, a plan escalated to him) counts only the operator's
writes, a master `relay` carrying his verified words among them: an agent's comment, answer or chat line on it is
never judged, even one that asks him for the decision. Every automatic clear is a `priority cleared` event by `swarm` with a
`reason` in the ledger history.

### Stale nudge

An agent holding a task is stale when its session heartbeat is over ten minutes old and no named wait holds, or
when its pane shows a provider error while its heartbeat is not working. The tick sends it one inbox item per ten
minutes of silence, with an id built from the agent, its last activity and the window, so repeated ticks send it
once; nothing is typed into its pane. The inbox channel delivers it to Claude and the Codex push pump to Codex. A
nudge the pump delivers within two minutes of its sending interrupts a turn still running and starts a new app server
turn; a later one is delivered like any message. An agent on a long command declares a wait first; the [wait notice](#wait-notice-and-end-of-turn) reminds a worker that starts one without.
The master, an agent the operator is typing to, a swarm with an open outage and an agent in provider recovery get
no nudge.

### Overrun report

The [stale nudge](#stale-nudge) and the [stall watchdog](#stall-watchdog) notice an agent that goes silent. The
overrun report notices the opposite case: an agent that keeps working on one task but never finishes it. Every tick,
the `overrun pass` step (group `wrapper events`, after the live agents step) measures how long each live agent has held its
task. At **90 minutes** it sends one inbox item, so a master sees the task while there is still time to unblock it.

The item reads:

```text
Overrun on swarm rig-grade-swarm: engineer@323133-8301 has run 90 minutes on task t270 without finishing it. Last
steps: pushed the red test; fixed the push guard; waiting on the queue. Only its context limit hands it off. Close
this item once you have looked.
```

It comes from sender `swarm`, carries the ref `<slug>:overrun:<task>:<agent start>` and is tagged with the task, so
each agent that overruns the same task reaches the master past its seen marks. It goes to the
master seat that owns the task's phase. When that seat is not live it goes to the lead master, or to the lowest
numbered live master when the lead seat is not live either. The last steps are the last three non empty lines of
the task's `progress.md`. For a task running on a hive, they come from the copy the hive
published, so they match the task's progress on the ledger page. A task with no progress lines reads
`no steps recorded in progress.md`.

The report changes nothing else. Wall time never asks an agent to hand off, never ends it and never reopens its
task: only the agent's [context recycle](#context-recycle) at its compact limit hands it off. The master
decides what to do with the item: send the agent a hint by inbox, fix the blocker, or leave it to finish. Pull
request 4858 first added a second limit that asked the agent to push and hand off at 150 minutes and ended it 15
minutes later. Pull request 9725 added the Semgrep rule `feature-overrun-no-wall-time-handoff`, which refuses any
message of either shape, and pull request 9793 removed both steps from the overrun pass.

#### What counts toward the age

The age runs from the agent's launch (`started_at` on its swarm agent record), not from the task's claim. Time
during an open [outage](#outage-holds-and-recovery) is subtracted. Declared waits still count: an agent waiting on
checks or on the merge queue for an hour has still run that hour on the task.

An agent is watched only while all of these hold:

| Condition | Agents left out |
|---|---|
| Lane `eng`, `ci` or `plan` | Masters and other seats |
| A recorded launch time | Records with no `started_at` |
| Its pane is live this tick | Dead or missing panes |
| Its task is `claimed` or `pr` and `claimed_by` names it | Agents off their claim, tasks open, done or blocked |
| Its record is not `finished` | Agents that released through `ready` or handed off |
| No outage holds it | Agents in provider or Redis outage recovery |

An agent is reported once for each task it holds in each life. The pass keeps a mark per agent in the Redis hash
`agentihooks:swarm:<slug>:overrun` (the prefix follows `AGENTIHOOKS_SWARM_KEY_PREFIX` when set), holding the report
time and the task. The mark is dropped when the agent's record finishes or is removed. An agent still in the swarm
but off its claim keeps its mark, so it is not reported again if it reclaims the same task. When an agent moves
to another task, or a successor takes the same task, the new task or the new agent starts its own 90 minute clock.

#### Configuration

There is no setting. The limit is the constant `REPORT_MINUTES` in `scripts.swarm.overrun`, and
`test_the_limits_are_set_in_code` pins it. Changing it takes a pull request. The step's timing budget is the
`overrun pass` row in the tick step budgets.

#### Check a report

```bash
agentihooks msg inbox --of master@<slug>
agentihooks swarm-key agentihooks:swarm:<slug>:overrun
```

The first command lists the master's open items. The second shows which agents were already reported, with the time
in milliseconds. A tick that sends a report lists it among its actions as
`overrun: told <master seat> that <agent> has run 90 minutes on task <id>`, naming the seat the item went to.
`agentihooks swarm <slug> tick-report`
shows the step's wall time against its budget.

| Symptom | Cause |
|---|---|
| No report for an agent past 90 minutes | It falls under a row of the table above, or an outage added paused time. Check its task state, `claimed_by` and pane |
| A second report for the same task | A new agent took the task, or the agent's record finished and it came back. Each life gets one report |
| `Last steps` is `no steps recorded in progress.md` | The agent appended nothing to `progress.md`, or its hive has not published its folder yet |
| The agent kept running after the report | Expected. Only its context limit or the master ends it |

Tests: `tests/swarm/test_overrun.py`, including
`test_a_live_agent_at_two_hundred_minutes_gets_one_report_and_no_ask_or_end` and
`test_remote_overrun_quotes_the_same_progress_as_the_ledger`.

### Safe retire

The tick retires an agent for idleness after nineteen eligible idle minutes since its first observation,
at the next pass that reaches the limit with thirty seconds of scheduling slack. At a one minute cadence this
is the twentieth observation. [Elapsed thresholds](../reference/swarm-thresholds.md) explains slower passes,
holds, health settings and compatibility counts. An observation counts as idle only when all three say idle:

- its herdr pane, read by its pane id, never by its name, reads idle;
- its session heartbeat does not say `working` (hooks write `working` on each prompt and tool call and `idle` at
  Stop; a `working` beat older than 20 minutes no longer counts);
- no wait it declared with `agentihooks swarm <id> wait` still holds. A declared wait stops idle counting until its
  end time, so an agent waiting on checks, a deploy or a reply is neither nudged nor retired.

When an agent leaves, retired, stalled, lost or exited on its own, its open inbox items are settled. If its task
goes on (a handoff, or a task reopened for a successor), each item moves to its seat for the next occupant. If
nobody takes the task up (it is done or blocked, for example), each item is withdrawn and its sender gets an
item naming the agent and the message; a sender that has itself left is told through the master. Agents that
exited between ticks are settled at the start of the next tick.

A slave holds no task of the ledger, so its mail goes on at its seat whichever way it ends: the next slave of the seat
receives it, on whatever hive that one runs. The mail is withdrawn only once the seat is closed for good: its swarm is
gone, stopping or stopped, or its master seat is retired or no longer counted.

Notices that come again by themselves or need no answer end with the slave that held them: the deliveries of a cron, the
duty reminder of the tick, the rises of the health counts and the swarm's own information. The next slave gets the mail of
agents, masters and the operator and the swarm's one time notices. A seat holds one open item per cron, since each firing
closes the older one.

## Master orders for its Doctor

The operator runs a Doctor crew through the master of the swarm it watches. When the operator tells that master in its pane
to start, resize or stop the Doctor, the master runs `agentihooks doctor` with `--quote` carrying the operator's words.
The command accepts the master only when those words are the operator's own, typed within the last thirty minutes.

| Caller | Outcome of `doctor <slug> start` and `doctor <slug> stop` |
|---|---|
| The operator, in the operator's own shell or through the ledger page controls | Accepted with no quote; no relay notice is written |
| A live master of any swarm | Accepted only with a fresh `--quote`; each order is noted on both ledgers |
| Any other agent, including the Doctor's own crew and engineers of the watched swarm | Refused: `only the operator or a live master of any swarm uses the controls of swarm <slug>, and <name> is neither` |

### Commands

```bash
agentihooks doctor <slug> start [--repo DIR] [--max-eng-agents N] [--max-ci-agents N] [--quote WORDS]
agentihooks doctor <slug> stop [--quote WORDS]
```

- `start` takes the watched ledger as `<slug>`. It sets up the Doctor ledger `<slug>-doctor`, creates the Doctor swarm
  when none exists, links both ledgers, pairs the two masters as inbox peers and starts the Doctor, or reopens it when it
  was closed.
- `--max-eng-agents N` and `--max-ci-agents N` set the Doctor's engineer and CI lane caps. They apply to a new
  Doctor and to one already running, and are stored as pinned caps, the same as
  `agentihooks swarm <id> set max-eng-agents=N`. A `start` without them leaves a running Doctor's caps as they are.
- `stop` takes the watched ledger or the Doctor ledger. It closes the Doctor ledger with every fix and the number it
  moved and retires the Doctor's agents. The watched swarm keeps running.
- `--quote` is needed only when the caller is the watched master.

### How the quote is checked

The quote passes the same check as an `agentihooks api relay` quote, described in
[Relayed operator words](../reference/hosted-ledger-auth.md#relayed-operator-words). One rule is added: the matching
words must have been recorded within the last 1800 seconds. The window is fixed in code as `RELAY_WINDOW_SEC` and has
no setting.

The check runs before anything changes. A failed check prints one message and leaves the Doctor, its ledger and its
caps untouched:

```text
the master starts, scales or stops its Doctor only on the operator's order: pass --quote with his own words typed in the master pane within the last thirty minutes
```

### Relay notices

Each accepted master order is written as a notice on the watched ledger and on the Doctor ledger. The notice names
the master, with its dashes and `@` written as spaces, and quotes the matched words as the operator wrote them:

```text
master a1b2c3 0001 relayed the operator's order to start the Doctor crew. His words: restart the Doctor crew with two engineers
```

A start writes the notice after the Doctor has started. A stop writes it before the Doctor ledger closes, so the
closed ledger keeps it.

### Usage

The operator types in the master pane of swarm `example-swarm`: "Restart the Doctor crew with two engineers." The
master relays it within thirty minutes:

```bash
agentihooks doctor example-swarm start \
  --max-eng-agents 2 \
  --quote "restart the Doctor crew with two engineers"
```

To give a running Doctor one CI agent on a later order, run `start` again with the new cap and the new quote:

```bash
agentihooks doctor example-swarm start --max-ci-agents 1 --quote "give the Doctor one CI agent"
```

To close it on the operator's order:

```bash
agentihooks doctor example-swarm stop --quote "stop the Doctor crew now"
```

The `rig-doctor` skill, the master's usual route to its Doctor, passes `--quote` through to `doctor start` and
`doctor stop`, and `--max-eng-agents` and `--max-ci-agents` to `doctor start` only. Its stop form ignores the cap flags:

```bash
python3 "$SKILL_DIR/scripts/rig_doctor.py" example-swarm \
  --max-eng-agents 2 --quote "restart the Doctor crew with two engineers"
python3 "$SKILL_DIR/scripts/rig_doctor.py" example-swarm stop --quote "stop the Doctor crew now"
```

Check the result with `agentihooks doctor example-swarm status`, which prints the link, the peers and the Doctor
swarm's status, including its lane caps.

### Limitations

- A quote older than thirty minutes is refused even when the words are recorded. Ask the operator to repeat the order
  in the master pane, then relay the new words.
- The quote must come from one prompt or answer; words spread across two prompts do not match.
- Only the watched swarm's master is accepted. A Doctor master, dispatcher, planner or engineer cannot start, resize or
  stop a Doctor with any quote.
- `start` refuses before the quote check when no bundle is linked with `agentihooks init --bundle DIR`.
- The ledger page Doctor controls run `start` and `stop` with no arguments. Lane caps and `--repo` are set only from
  the command line.

### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `the master starts, scales or stops its Doctor only on the operator's order …` | No `--quote`, a quote under three words, words the operator never typed in a pane of this swarm, or words recorded more than thirty minutes ago | Quote at least three consecutive words from the operator's latest order in the master pane; when it is older than thirty minutes, ask the operator to repeat it |
| `only the operator or a live master of any swarm uses the controls of swarm <slug>, and <name> is neither` | The caller is neither the operator nor a live master of any swarm | Run the command from a live master's session or the operator's own shell |
| `no Doctor watches <slug>; start one with agentihooks doctor <slug> start` on `stop` | No Doctor swarm exists for that ledger | Nothing to stop; use `start` to create one |
| The Doctor started but no notice appears on either ledger | The caller was the operator, who writes no relay notice | Expected; only a master's relayed order is noted |

## Hold a task for a slave seat

Some work belongs to the slave of a master, such as watching for an image to roll out. Put the task in the lane
`slave`, so that no agent is spent on it:

```bash
agentihooks api --slug <slug> --as <name> task set <task> lane=slave state=open
agentihooks api --slug <slug> --as <name> task set <task> lane=eng
```

The first command holds the task, the second gives it back to the engineers. An engineer or a CI agent may not
change a lane, so only a master, a slave or a planner lifts the hold. While it is held, the task:

- is claimed by no worker lane, and an offer queued before the hold is withdrawn,
- stays `open`, so it raises no blocked priority,
- reads `it is held for the slave seat` where a claim verdict is shown, and `slave` on its ledger page row,
- keeps no root hive slot and raises no urgent signal.

The slave takes it with `task set <task> state=claimed claimed_by=<its name>` and closes it with its proof. The
ledger refuses any other claimant:

```text
the slave lane holds a task for a slave seat, so only a slave agent claims it
```

A task an agent still holds is released first: set `claimed_by=` and `state=open` in the same command as the lane.

## Queue rank

Every task carries a queue rank: `urgent`, `high`, `normal` or `low`. A task without one, every task written
before ranks existed included, counts as `normal`. `next` is accepted as an alias and stores `urgent`, the top
rank; it puts a task first in the queue until someone changes its rank again.

A rank acts inside a swarm lane (see [Swarm lanes](#swarm-lanes)): it orders the tasks of the lane and moves none to
another. An `urgent` task goes ahead of the lane shares, except a follow up that nothing the operator said lifts; see
[Offer order](hives.md#offer-order).

The tick orders claimable tasks highest rank first. Within a rank, a task with a longer critical path goes first:
the longest chain of open tasks waiting on it. One exception: an S task that unblocks another open task (one whose
other dependencies are all done), or is the last task of its phase not yet done, goes ahead of the rest of its rank.
Phase order is never used, and ledger order breaks the remaining ties. Capacity placement reads the same order. The
hub's offers on the `events` engine sort by focus, then rank band, then focus record position, with neither the
critical path rule nor the S task rule above; see [Offer order](hives.md#offer-order). The tick then applies the usual
rules: lane, phase, open dependencies and live claims still decide whether a task is claimable, so an
urgent task never skips a dependency that is not done and never takes a task another agent holds. A `tune` task never stacks on a `code` or `ci` dependency that is claimed or in pull request: it waits until that dependency is done. A territory
another agent holds moves a task back within its rank without blocking it (see
[Shared areas in the opening prompt](#shared-areas-in-the-opening-prompt)).
Among open tasks whose territories overlap, the higher rank claims first. The rank is read from the ledger on every
pass, so a change applies on the next tick.

At `delegate` and `full` autonomy the dispatcher guards the critical chain: when a task on the longest open
dependency chain among the work no focus holds merges, its claimable successor takes the next free seat in its lane ahead of every rank, resumed
work and territory order, in the tick that reads the merge. The dispatcher then comments on that task with the
seconds from the merge to the claim and logs a `chain-guard` row. The hub's offers do not apply this guard; see
[Offer order limitations](hives.md#offer-order-limitations).

Set it with `agentihooks api task add ... --rank R` or `task set ID rank=R`, or from the select on each task row
of the ledger page, which lists open tasks in claim order. The master, a planner and the operator may set it; an
engineer or CI agent is refused and proposes the change as a follow up. The queue rank is separate from the
Priorities panel, which holds decisions waiting on the operator.

A task filed under the wrong phase moves with `task set ID phase=P`. The master and a planner may move it; an
engineer or CI agent is refused, and so is a phase the ledger does not hold. The move is stamped and recorded as a
`task moved` event. Each intent verdict records the phase it was judged under, and a verdict from another phase is
judged again on the next tick against the task's current phase.

## Swarm lanes

A swarm runs up to three numbered swarm lanes side by side. Lane 1 holds the main order; lanes 2 and 3 keep other work
moving beside it. Each lane runs its own queue and is owed a share of the worker agents, `60,20,20` by default. A lane
with nothing an agent may claim now lends its share, and no agent is stopped for a share (see [Offer order](hives.md#offer-order)).

### The lane of a task

A task and a phase can carry a swarm lane, `swarm_lane`, one of `1`, `2` and `3`. It is a separate field from `lane`,
the role lane that says which kind of agent claims the task. The first of these that has a value is the lane of a task:

1. its own `swarm_lane`;
2. for a review task, the `swarm_lane` of the task it reviews, then that of the reviewed task's phase;
3. the `swarm_lane` of its phase, for tasks added to the phase later too;
4. lane 1.

A follow up task is filed with no value of its own.

Set it with `swarm_lane=N` on `task set` and `phase set`, with `--swarm-lane N` on `task add` and `phase add`, or with
the lane pick on a task row of the ledger page, which shows the lane of the task whether or not the page has loaded its
phase. A set is stamped and recorded as a `swarm lane set` event. An author who may not set it is refused and proposes
the change as a follow up; see [Who sets a lane](#who-sets-a-lane).

A task in lane 1 that a lane 2 or 3 task waits on works in the waiting lane. A focus holds work only in the lanes where
it covers open work (see [Focus](#focus)).

### Who sets a lane

One rule holds for the weights and the intent line of a lane and for moving a phase or a task into it:

| Who | May set lanes |
|---|---|
| The operator | Yes |
| A master | Yes |
| The slave on the front door's own seat, `slave@<swarm>` | Yes, it holds its master's authority for the routine work of the swarm |
| The slave beside another master, such as `slave-2@<swarm>` | No |
| Any other agent, the swarm itself and the dispatcher | No |

### When a master opens a lane

A master opens lane 2 or 3 for one of two reasons:

- work parallel to the main order and different in scope;
- work the main order holds that unblocks others.

Everything else stays in lane 1, and there are never more than three lanes. A master never moves work out of a lane to
get around a focus of the operator unless the operator says so.

The intent line comes first, so every agent of the lane reads what it is for, then the phase moves:

```bash
agentihooks swarm my-swarm set "lane-2-intent=Repair the CI runners while the release goes on"
agentihooks api --slug my-swarm --as master@my-swarm phase set p-runners swarm_lane=2
agentihooks api --slug my-swarm --as master@my-swarm task set t42 swarm_lane=2   # one task alone
agentihooks swarm my-swarm set lane-weights=50,30,20                             # other shares
agentihooks swarm my-swarm status --json | jq .swarm_lanes                       # tasks, agents, share and intent
agentihooks swarm my-swarm set lane-2-intent=                                    # clear it once the work is done
```

An agent on lane 2 or 3 work reads the intent line in its opening prompt. A master reads one line for each open lane,
with its weight, unfinished tasks and intent, in its opening prompt, its handoff and its refocus block.

### Lane figures on the ledger page

The metrics column of the ledger page shows a row for each lane, such as `14 tasks · 5 of 6 agents`, with the intent line
of the lane as its hover text:

| Figure | What it counts |
|---|---|
| Tasks | The unfinished tasks in scope that work in the lane. |
| Agents | The live engineer, CI, planner and review agents whose task works in the lane. |
| Share | Those agents of all lanes split by the lane weights over the lanes that have an agent or a task an agent may claim now, by the rule the hub offers by. A held feature, a fix that waits for its release or a task for a slave gives its lane no share. A lane is owed no more than its agents and the tasks they may claim, and what it leaves goes to the other lanes by their weights. A paused swarm keeps its shares, since a pause holds every lane alike. |

The figures come with each published swarm status, as `swarm_lanes`. Without them a row counts the tasks of the ledger
by the lane they carry and names no agents.

## Focus

**Focused** tasks form an ordered queue and are claimed first, in queue order. A focus the operator wrote or that carries his words holds every other task of the [swarm lanes](#swarm-lanes) where it covers open work, and the other lanes keep running; any other focus only orders claims. A focus acts inside a swarm lane: it orders the claims there and moves no task to another lane. A focus never stops work already claimed. Write one with `agentihooks swarm <id> focus TARGET` and end it with `unfreeze TARGET` (see [Commands](#commands) for targets and who may write them). The operator cut the freeze on 14 December (points E3 and E54 of his doc): the command, the page button and the freeze a new follow up task was filed with are gone, the ledger refuses a freeze an older client sends, and the tick's `freeze expiry` step drops the rows still stored.

- **Focus** appends the target to the focus queue; `--top` puts it first and `--bottom` appends it. Focusing a target already in the queue with `--top` or `--bottom` moves it to that end; without either it keeps its place. `--only` drops every other focus, so the target and everything under it are the whole queue. Without the operator's words a focus may not name a follow up task itself; one on a wider target takes the follow ups under it along, and the claim order keeps those last. A focus on a plan lane task is stored on its phase, so it keeps covering the tasks its planner adds once the plan task is done: masters focus the phase. `unfreeze` on the plan task still clears that focus.
- A task's place in the focus queue is the position of the first focus record that covers it, by node address in its ancestry or by a `lane:` or `kind:` selector; a task no focus covers comes after every focused one. The hub reads these places on each readiness pass and offers focused tasks first, by rank band and then by place (see [Offer order](hives.md#offer-order) and [Focus ranks in offer order](../reference/tick-adapters.md#focus-ranks-in-offer-order)).
- While any task under an ordered focus is open, claimed, blocked or in a pull request, every task outside the focus that works in the same swarm lane waits, whatever its rank: `urgent` orders tasks within their state and never passes the focus queue. The tasks a focused task depends on or is parked on, and the open tasks of every phase its phase waits on, join the focus, so the queue never waits on held work. A focus whose tasks sit in two lanes holds both, and one whose tasks are all done holds nothing. The drained notice names only the focuses that hold the waiting tasks.
- A Doctor swarm's fix phase is exempt from focus, its own and the one on the ledger it watches.

A focus is cleared with `unfreeze TARGET`; there is no separate unfocus command. Clearing a node keeps the focus on its descendants.

### Seeing held tasks

`agentihooks swarm <id> status` prints one line per active focus, after the phase lines:

```
focus  phases/p92  by operator  at 2026-10-15T14:02Z  ship the docs first
```

Each line names the verb, the target, who wrote it, when (UTC) and its reason when one was given. Status does not
list focus holds task by task; a phase line's `holds` list names the open tasks of a phase that is out of
scope, not tasks held by a focus.
A task is held when it is `open` and an ordered focus with open work leaves it outside. In a Doctor swarm, a focus on the watched ledger also holds its tasks that are neither `urgent` nor in the fix phase. When no task is claimable and no lane agent is left, the tick
marks the swarm drained and posts a ledger notice. It names how many open tasks are held and by which records, for
example `The swarm has no task it may start: 3 open tasks are held by the focus on phase Documentation agents`, and
says only `The swarm has no task left to start` when none is held. The ledger page's time left leaves held tasks out
and says so: `with 3 frozen tasks holding 90m of work left out`.

### Focus sanity check

A focus on done or out of scope work, or on tasks that all wait on open dependencies, starts nothing. Three checks
make that visible.

- **Focus and unfreeze answer with verdicts.** After its write, `swarm focus` and `swarm unfreeze` print on standard
  error the claim gate verdict on every task under the target that is not done: `claimable`, or the reason the tick
  may not claim it (`it waits on task t2`, `a focus elsewhere holds it`, `it is claimed by engineer@...`, `it is in a pull request`, `it is
  out of scope`). The head line counts the claimable, open and done tasks, and reads `NOTHING CLAIMABLE` when none
  is claimable. Standard output keeps its one JSON line. The ledger refuses a focus or unfreeze whose target
  is no plan node, no `lane:` or `kind:` selector and, for unfreeze, no record:

  ```
  {"focus": "phases/p116", "by": "operator"}
  focus phases/p116: NOTHING CLAIMABLE, no agent will start work from it; 7 open, 33 done
    cut-flip-static-gates  ci  it waits on tasks cut-plant-proofs, t2516
    t-gate-authority-fast-job  ci  it waits on task cut-flip-static-gates
  ```

- **One focus read.** `agentihooks api --slug <id> get focus` (ledger API `GET /api/v1/ledgers/<id>/focus`) lists
  every focus record with `target`, `by`, `at`, `reason`, `claimable`, `done` (the ids of done tasks under it),
  `tasks` (every other task under it with its `lane`, `state` and `verdict`) and `unclaimed_minutes`: the minutes
  since the focus while a task under it is open and none is claimed or in a pull request, otherwise null.
  `get focus/<target>` (`GET .../focus/<target>`) answers one target in the same shape, or `404 resource_missing`
  when the target does not exist. The target `ids:<id>,<id>` names tasks one by one, pages at `/tasks` like any other,
  and leaves out an id the ledger does not hold, so ids it holds none of answer an empty list and no 404; no
  focus takes it. `get focus/<target>/tasks` (`GET .../focus/<target>/tasks`) lists the tasks under one target that are
  not done, each with its `id`, `lane`, `state` and `verdict`, through the cursor paging every collection uses
  (`cursor`, `limit`, `next_cursor`), and the command line reads it to its end. A list that changes between two pages
  answers `409 revision_conflict` and is read again from its first page. A name that is itself a plan node, such as a
  task whose id is `tasks`, keeps its one reply read. Each reply is held to the reply limit: past it the focus list
  answers `413 resource_too_large` and names `get freezes` for the records and `get focus/<target>/tasks` for the tasks
  of one, and the read of one target names its own paged read. A ledger server on a release older than the paged read
  answers it `404 resource_missing`. The swarm's Doctor fix phase is read from the swarm store; without one the read
  uses no fix phase.
- **Comments of one task.** `agentihooks ledger --slug <id> get tasks/<task>/comments` (ledger API
  `GET /api/v1/ledgers/<id>/tasks/<task>/comments`) prints the newest comments of a task as JSON, newest last, each
  with its writer in `by` and its time in `at`, in UTC. It prints 20, or as many as `--limit N` names, and says on
  standard error when it left older ones out; deleted comments are not printed. The ledger API itself answers the
  thread oldest first in pages of at most 100 with times in milliseconds. The read of the task alone,
  `get tasks/<task>`, holds only `comments_count`.
- **One orders read.** `agentihooks api --slug <id> get orders` (ledger API `GET /api/v1/ledgers/<id>/orders`) lists
  every phase or task that carries the operator's order and is neither done nor out of scope, oldest order first:
  `item`, `title`, `by`, `at`, his `quote` or the `request` entry id, `claimable`, `busy` (the count claimed or in a
  pull request), `done` (the ids of done tasks under it), `tasks` (every task under it that is neither done nor out
  of scope, with its `lane`, `state` and `verdict`) and `line`, one plain line. The reply is one page: when the open
  orders pass the reply limit the read answers `413 resource_too_large` and names the command line read
  `agentihooks api --slug <id> get focus/<item>/tasks`, which lists the tasks of one order in pages.
- **Focus unclaimed finding.** Each tick the `focus unclaimed` step counts, for every task under a focus record
  whose verdict is `claimable`, the consecutive ticks it stays so; any other verdict drops the count. A task whose
  lane is at or over its ceiling in the tick's quota capacity decision is not counted and its count drops. That
  ceiling is the live autoscaled ceiling when scaling is `auto` or `quota`, and otherwise the stored lane cap, where a stored
  zero plan cap counts as one while plan work is ready and no lane holds a reservation. A lane whose ceiling is zero
  counts as full. Past three ticks a `focus unclaimed` health finding names the task and the focus, and the findings
  pass sends it to the master inbox for a verdict.

The master reads the focus read every loop; the master refocus block and the swarm master skill carry that
obligation.

### Operator orders

A phase or task the operator ordered carries his order as a mark: when it was ordered, who filed it and his words or
the id of the entry he wrote. An order puts its tasks ahead of the rest, after urgent and focused work, and holds
nothing; a focus stays the hold for "only this runs".

- **Writing it.** `agentihooks api --slug <slug> --as <name> phase add <phase id> "<title>" --quote "<his words>"` and
  `task add <task id> "<title>" --phase <phase id> --quote "<his words>"` file the entry and mark it in one call.
  `agentihooks api --slug <slug> --as <name> order phases/<phase id> --quote "<his words>"` marks work already filed;
  it takes `tasks/<task id>` too, and `--request <entry id>` in place of the quote names a chat line or comment he
  wrote. The operator writes the mark himself; the ledger orchestrator writes it with his recorded words or an entry
  he wrote. Any other author, words he never said and an entry an agent wrote are refused with the reason. Words
  that are not his recorded words stop an add before it files anything; an add whose order the server refuses is
  still filed and reports `not_ordered` with that reason.
- **Clearing it.** `agentihooks api --slug <slug> --as <name> order <item> --clear --quote "<his words>"`. Only the
  operator, or the orchestrator quoting his recorded words, clears an order. Done work needs no clearing: it drops
  out of the orders read by itself.
- **What it changes.** Among the tasks a lane may claim, the hub offers urgent and focused work first, then the
  tasks under an order, oldest order first, then the rest (see [Offer order](hives.md#offer-order)). A task's order
  time is the earlier of its own mark and its phase's; the work it waits on and the lead it is merged into carry the
  same time. The claim gate is not touched: an order never holds, releases or
  preempts a task, and while a focus has open work an ordered task outside it waits like every other.
- **Reading it.** The orders read above lists every open order with the verdict on each unfinished task under it.
- **Across a master seat change.** A master's handoff envelope lists one line per open order and the successor's
  opening prompt shows them, the master refocus block lists the phases under an order first, and the swarm-master
  skill tells the master to read the orders every loop.
- **Order waiting finding.** Every ten minutes the slow lane `order waiting` step notes each open order whose
  unfinished tasks have nothing claimed or in a pull request. Once it has seen an order in that state for more
  than thirty minutes, forty at that cadence, an `order waiting` health finding names the order, its unfinished and
  claimable counts and each reason the claim gate holds its tasks, and the findings pass sends it to the master
  inbox for a verdict. A claim taken and released between two sightings is not seen.

### Why a task cannot be claimed

Every claim filter asks one place, `scripts.swarm.claim_hold.hold`, why an open task may not be claimed. On 14
December the operator kept four holds on a claim (points E3 and E54 of his doc): an unfinished dependency, the lane
cap, the hive room and the file overlap. The dependency is asked here; the lane cap and the hive room act where a seat
is given, and the file overlap only orders claims. Three more stay because a later order of his needs them:

| Reason | Order that keeps it |
| --- | --- |
| `it waits on task <id>` | E3, 14 December: an unfinished dependency. One that landed on `dev` and only waits for its fresh session check counts as finished, see [A landed dependency](#a-landed-dependency) |
| `it waits on task <id>, closed as refuted` | The same hold: a code, ci, ops or tune task would repair a cause that was refuted. It ends once a master drops the dependency, cancels the task or reopens the cause; a plan, research, review or troubleshoot task still starts |
| `a focus elsewhere holds it` | 22 December: his doc is the list of work; only a focus he wrote (`by operator`) or that carries his words (`quote`) holds, and only while it has open work |
| the receipt a fix waits for | Item 13 of his doc (E5, E7): a fix waits for a session started after its release |
| the restriction on new features | Item 13 of his doc: new features in swarm, tick, hive, gates and ledger wait for the week's merge count |
| `its phase <title> is out of scope` | Scope, not a hold: an out of scope phase keeps its tasks unclaimed |

#### A landed dependency

A fix that landed on `dev` goes back to `open` with `awaiting` set to `fresh` until a session started after its release
shows it. From the landing on it holds the tasks behind it no longer: a waiting task can be claimed, a parked one is
released and `swarm restack` takes it, and its engineer starts from `dev`, never from the branch of the landed work.

| Still holds | Why |
| --- | --- |
| A landed piece, for an `ops` or `tune` task or a code or ci task with `contract.after=yes` | The proof of that task is a command on the running services, which may not run the landing yet; it waits until the piece is done |
| A piece whose `awaiting` is not `fresh`, or that has no landing link in `pr_url` | It was reopened, or waits for more than its fresh session check |
| A piece whose proof says its cause was refuted | It landed nothing |

A check that fails leaves the piece in its wait and raises the `fresh check overdue` finding; the tasks behind it wait
again once the piece is reopened. A task claimed before that keeps its agent.

A focus without his words, the order of phases, a missing plan, a thin text, a lab wait and a post merge proof time no longer stop a claim, neither in this answer, nor in
the ledger's claim write, nor in a hub admission. A focus without his words still admits its own work beside an
ordered one. The tick's ready work asks only whether a hold exists; the reason text is built where it is shown: the
`urgent hold` step's finding, a withdrawn claim offer and the refusal to rank a held task `urgent`.

| Symptom | Check | Fix |
| --- | --- | --- |
| A task reads `a focus elsewhere holds it` | `swarm status` focus lines: who wrote each and whether it quotes the operator | Expected while an ordered focus has open work; only his own words clear it |
| A task that must not be built is claimed | It is `open` and in scope | Mark it out of scope or block it; there is no freeze |

## Task awaiting states

A task's `awaiting` field names what the task waits on beyond its `state`. It lives on the task record in the
ledger, separate from an agent's own state such as `awaiting-decision`, which the swarm panel shows on the agent's
card. The swarm writes these values:

| Value | Written by | Cleared when |
|---|---|---|
| `merge` | `swarm ready`, which releases the seat of a task whose reviewed pull request waits only on checks and the merge queue; the task stays `pr` | The merge pass closes the task after the merge, or reopens a task of a kind other than code or ci to `open` with the field empty, awaiting its proof; a reopen for a fix writes `fix` instead; withdrawing the ready record or a stalled claim release writes it empty |
| `fix` | The merge pass, when a released task's checks go red, its pull request closes unmerged or conflicts with dev, the queue ejects it, GitHub refuses the queue or the pull request has another merge problem; once no live agent owns the task it reopens `open` with no claimant, and the tick offers it ahead of fresh work of the same rank | The next engineer's `swarm pr` writes it empty, or `approval` at `assist` autonomy; `swarm ready` writes `merge` |
| `approval` | `swarm pr` at `assist` autonomy, so the merge waits on the operator; the task sits in Priorities while it is `pr` | A later `swarm pr` at another autonomy writes it empty; the label hides once the task is `done` |
| `verify` | The merge pass, when a task with post merge proof merges before its evidence is recorded; the task reopens `open` once no live agent owns it, and until then stays `pr` while its owner waits on the proof | The evidence is recorded and the task closes, or the master runs `task set ID awaiting=` (see [Post merge proof](../reference/post-merge-proof.md)) |
| `fresh` | `swarm done`, when a fix that landed by a commit on `dev`, or one of a kind other than code or ci whose pull request merged, still waits for its fresh session check or for the name of that check, a refused `swarm block` and a `swarm park` with no open dependency of a landing that names no check, and the merge pass, when the pull request of such a fix merged; the task is `open` with no claimant and held from claims | The merge pass closes the task once a session started after the release passes the check; it asks the slave seat once for a missing name |
| `recovery_pending` | The Kubernetes controller, while a fenced attempt's replacement has not launched or not yet reported its recovery outcome | The replacement reports; the controller writes back the value the task held before, so a `merge` or `approval` wait returns |

A task that waits on `fresh` too long is raised by a `fresh check overdue` health finding, which goes to the master
like every other finding. The first session that starts on a build holding the landing notes that build in the
`fresh-proof:builds` hash, once per landing. The finding shows more than eight hours after that build went live, or,
while no session has seen such a build, more than one day after the wait began. It names the task, its check, the
minutes waited, the landing, the build and what the last session that ran the check answered. It changes nothing: the
task still closes only on a passing receipt, and no agent or seat is held for it.

The master can also set or clear the field by hand:

```bash
agentihooks api --slug example --as master task set t12 awaiting=verify
agentihooks api --slug example --as master task set t12 awaiting=
```

### On the ledger page

Each task row on the ledger page shows a non empty `awaiting` value as a label in the row meta, right after the
task state: a task in `pr` with `awaiting` set to `merge` reads `pr` then `MERGE`. Underscores and dashes
become spaces, so `recovery_pending` shows as `RECOVERY PENDING`. The label has the kind label's bold
weight, uppercase and letter spacing, in the palette's `--accent-2` colour from `palette.css`; it adds no colour of
its own.

A row shows no label when the field is empty or absent, and a `done` task never shows one, even when a stale value
remains on its record. The label is display only: it carries no control, and the value changes only through the
writers above or `task set`.

### Troubleshooting

- **A task shows `RECOVERY PENDING` for a long time.** Its fenced attempt has no launched replacement, or the
  replacement has not reported. The controller writes the prior value back on its next pass once the replacement
  reports. A controller log line `the ledger refused the recovery mark on task ID` means the ledger rejected the
  write, and the label stays until a later pass succeeds.
  How the controller fences the attempt and chooses its replacement is in
  [Fenced restore decisions](../swarm-v2/checkpoint-restore.md).
- **A task shows `FIX`.** Its released pull request went red, closed, conflicts with dev, left the queue or
  GitHub refused the queue. The next engineer continues it from the stored handoff and the existing pull request.
- **A task shows `MERGE` but its pull request merged.** The merge pass closes it on the next tick while its ready
  record is held and its engineer still claims it; otherwise the merge pass clears the label and the task stays
  `pr`. A task of a kind other than code or ci goes back to `open` instead, with a comment that it awaits its proof.
- **A task shows `VERIFY` with no engineer.** The post merge measurement window has not matured or has no maturity
  time; set `contract.after_at` or clear the field with `task set ID awaiting=`.
- **No label appears.** Check the task's `state`: a `done` task never shows one. Otherwise set the field with
  `task set`, never by writing the ledger database.

## Stability probes

`agentihooks swarm <id> probe` reads the live swarm and prints one tab separated line per invariant: `pass` or
`fail`, the invariant and its measured number.

| Invariant | Pass when |
|---|---|
| every hive live | at least one hive is registered and every registered hive heartbeat is fresh |
| every hive agent joins and writes the ledger | each running agent of the swarm placed on a hive other than `root` has a join report that passed ledger join and ledger write |
| launch success hive H harness N | started launches over started and failed ones in the window reach the minimum rate; a window with no launches passes as `launch success` and says so |
| full task list reads per minute | timed full task list reads from the swarm's ledger reach the minimum rate |
| workstation agents at or under the root cap | the tick's whole machine worker count fits the `root` hive's max agents; the swarm local limit is shown beside it. Counted only when the probe runs on `root` |
| merge queue groups moving | the dev merge queue is empty or merged inside the stall window; a queue with no merge observed fails |
| release age | the latest GitHub release is no older than the maximum |

Thresholds live in `scripts.swarm.probe.Thresholds`. A reader that fails prints `fail` with `unread:` and the
error. Run off `root`, the root cap line prints `fail` with `unread: SwarmError: counted only on the root hive`
because the tick's count scans the processes of the host it runs on; that line is not an over cap result. The
command exits zero whatever the lines say.

## Agent status comments

Every agent, the master and the tick's own `swarm` author keep one status comment per ledger item. A new status
from the same author either amends that comment in place or posts a new comment at the end of the thread. It amends
only when the author's latest status comment is still the last live entry in the thread. Any later comment, by any
author, makes the new status a new comment at the end, so the newest status always sits below everything written
before it.

### Which writes are status comments

| Write | Thread entry |
|---|---|
| `ledger comment ITEM TEXT`, with or without `--image` | Status comment: amends or posts by the rule below |
| `--status T` on `phase`, `followup` and `scope` | Status comment: `T` follows the same rule as `comment` |
| A comment carrying an outcome, `done` or `blocked` | Always its own entry; no later status amends it |
| An agent's answer to the operator, an entry with `to` | Always its own entry; it never amends or is amended |
| The operator's comments on the page | Never amended by any agent |

### The amend rule

For a new status from author A on one item, the ledger reads the thread without deleted entries and takes A's
latest entry that is not an answer to the operator:

| Thread state | Result |
|---|---|
| A has no status comment on the item | New comment at the end |
| A's latest status comment is the last live entry | Amended in place with the new text; the entry gains `edited_at` and the page shows `edited` |
| Any live entry follows it: the master, another agent, the operator, the `swarm` tick, or A's own answer to the operator | New comment at the end; the earlier comment keeps its text |
| A's latest entry carries an outcome | New comment at the end |
| Only deleted entries follow it | Amended in place, as if the deleted entries were absent |

An amend with the same text and attachments changes nothing. A replayed write with an entry id already in the
thread is not added twice. Each write records `comment added` or `comment edited` in the ledger events and marks
the author seen.

### Example

A task's thread holds a notice from `swarm`, then a comment from the master:

```text
swarm    The swarm stopped this task: ...
master   Reopened by the master: ...
```

When the swarm posts again, its new notice posts at the end:

```text
swarm    The swarm stopped this task: ...
master   Reopened by the master: ...
swarm    The swarm stopped this task: ...
```

Before [pull request 4332](https://github.com/the-cloud-clockwork/agentihooks/pull/4332), only a later comment by
the operator started a new entry. The second block notice amended the first one above the master's comment, so the
thread looked unchanged and the master read the task as blocked with no reason. On 17 October two block notices
were hidden that way; the rule above brings that count to zero.

### Checking a thread

Print one item's thread in order, with who wrote each entry and whether it was amended:

```bash
agentihooks ledger --slug SLUG show \
  | jq -r '.tasks[] | select(.id == "t325") | .comments[]
           | [.by, (if .edited_at then "edited" else "" end), (.outcome // ""), .text] | @tsv'
```

Use `.phases[]` or `.followups[]` for other items. The last row is the newest status. A row marked `edited` was
amended in place and was the last live entry when it changed.

### Troubleshooting

- **A status appears as a new comment instead of amending the earlier one.** Someone wrote in the thread after
  it, or the earlier entry carries an outcome. This is expected; the earlier comment keeps its text.
- **An earlier comment's text changed after later comments were added.** Check its `edited_at` against the `at` of
  the entries below it. An edit after them comes from an explicit `ledger edit` by its author or the master, never
  from a status write.
- **Several status comments from one author pile up.** Each one followed a later entry by someone else. Delete
  stale ones with `ledger delete ITEM ENTRY`.

The rule lives in the ledger's comment handling and is pinned by its tests for later comments by the master,
another agent and the author's own answer, for an amend when the comment ends the thread, and for a deleted later
comment. The swarm ledger skill states the same rule for agents.

## Ledger artifacts

An artifact is a file published on the ledger for the operator to review: markdown, JSON, SVG, or a PNG, JPEG,
WebP or GIF image, at most 8 MB, with a title of at most 200 characters. The ledger stores it by content hash in the
shared ledger database and beside the ledger media, and lists it in `artifacts`; see
[Where artifact bytes live](#where-artifact-bytes-live). An artifact is only a file the operator asked for. Test
runs, logs, review notes and proofs go on the task proof and the pull request.

Two commands publish one:

| Command | What it sends |
|---|---|
| `agentihooks api --slug <slug> --as <name> artifact <path> "<title>" [--task <id>] [--request <entry id>]` | One artifact. `--task` defaults to the session's swarm task (`AGENTIHOOKS_SWARM_TASK`). `--request` names the operator's chat line or comment that asked for the file. Prints `{"published": true}`. |
| `agentihooks api --slug <slug> --as <name> publish-plan <path> --phase <ids> [--title <t>] [--repo <owner/name>]` | An accepted plan, marked as a plan. It opens or reuses a GitHub issue where the repository has issues, otherwise the ledger artifact is the published plan. It records the plan, links it on each named phase, comments each phase and adds the plan's slices. Prints `{"plan_url": …, "published_to": "issue"\|"artifact", "phases": […]}`. With `--task <id>` in place of `--phase` it publishes the plan for one task that has no phase: the plan carries one slice marker, the task gets the stored plan link and that slice, and `plan read` prints its chunk; it prints `"task"` and `"plan_slice"` in place of `"phases"`. |

### Where the artifact check runs

The ledger checks every artifact twice with the same rule:

1. **Upload.** The file goes to `POST /api/v1/ledgers/<slug>/uploads/artifacts` with the author in
   `X-Ledger-Agent` and the task, title and optional `request` or `plan` in `X-Artifact-Request`. A refused upload
   answers `403` with the reason and stores nothing. The command exits with
   `server refused the file: 403 <reason>`.
2. **Ledger write.** The `artifact_add` op that lists the stored file. A refused op is rejected and its reason is
   the command's exit text.

An uploader that has not joined the ledger is refused before the rule runs:
`403 agent must join this ledger before uploading`.

### The acceptance rule

The rule reads the author, the task the upload names, the author's ledger membership and the two marks:
`request`, the id of an operator entry, and `plan`, which only `publish-plan` sends and which must be `true`.

| Author and task | Accepted when | Otherwise |
|---|---|---|
| Not a ledger member | never | `join the ledger first and name a task it holds` |
| A master seat: a `master` lane name, joined as `orchestrator`, naming task `master` | the upload is marked as a plan, or `request` names an operator entry | refused with the artifact refusal below |
| Any author naming a task the ledger does not hold | never | `join the ledger first and name a task it holds` |
| Any other author, with a held task or no task | the upload is marked as a plan, the task is marked artifact requested, or `request` names an operator entry | refused with the artifact refusal below |

`request` counts only when it names a live entry the operator wrote in any ledger thread: a chat line, a comment
or a note. A deleted entry or one written by an agent does not count.

The artifact refusal text is:

```text
an artifact is only a file the operator asked for: mark its task as artifact requested or name his message with request, and proofs go on the task proof and the pull request
```

A master's artifact is stored with an empty task, so it lists under the ledger's artifacts rather than under a task.

### Where artifact bytes live

The ledger server, the ledger API service and every swarm client use one ledger database, SQLite or Postgres,
chosen by their environment settings ([Ledger write path](../reference/ledger-write-path.md)), but each process has
its own disk. Artifact bytes therefore live in the database, in the `artifact_files` table: one row per ledger and
artifact id (the content hash and extension), the bytes held as base64 text. The same schema creates the table on
SQLite and on Postgres.

| Step | What happens |
|---|---|
| Upload | The server that takes the upload writes the row and a copy in `<slug>.media` beside the ledger file. Uploading the same bytes again keeps the existing row. |
| Read | Task add (the phase's slice anchors and the task's plan lines) and the `artifact_add` op, which measures the listed file, read the database row first and fall back to the server's disk copy. |
| Serve | `GET /artifacts/<slug>/<id>` reads the same way. A file found only on this server's disk is copied into the database as it is served. |
| Server start | The server copies every artifact and image found only in its own `*.media` folders into the database, in a background thread. A ledger it cannot read is logged as `disk adoption <slug>: <error>` and the rest continue. |
| Purge | `artifact_purge` and bin expiry remove the rows after the ledger write commits, unless another artifact or attachment still uses the file or the media folder is fenced read only during a storage move. Purging a ledger from the bin removes all its rows. |

A phase whose plan is a ledger artifact marked as a plan (`plan_ref` or a `plan_url` under `/artifacts/`) reads its
plan text from this store when a task add checks the phase's slice anchors or resolves `--plan-slice`, so the task add
no longer depends on the server that took the upload.

A task added to a phase whose plan has slice anchors names its slice, or is marked as a follow up. Plan tasks and tasks
the swarm files itself need neither. A shared phase is the other exception: when it already holds a task without a
slice that is neither a plan task nor a follow up, it takes another one from anyone but a planner.

Before pull request #5819 artifact bytes lived only on the disk of the server that took the upload. A task add on
another server, such as the hosted ledger, was refused:

```text
phase p98 plan cannot be read: no stored artifact <id>
```

An artifact published before that change reaches the database when its server starts or serves it once, or when its
bytes are uploaded again; the content hash gives the same id, so the phase link stays valid.

### A master's plan publish

A plan counts as artifact requested for every author, a master seat included. A master that accepts a plan with the
operator publishes it with `publish-plan`; the plan mark passes both checks without a task marked artifact requested
and without an operator request. The same master's unmarked upload still needs `--request`.

Before pull request #4316 the master seat's branch returned the operator request check before it reached the plan
mark, so a master's `publish-plan` exited with `server refused the file: 403 an artifact is only a file the operator
asked for: …` while a planner's passed. A master then had to open the plan issue by hand.

### Examples

A master publishes an accepted plan for phases `p4` and `p5`:

```bash
agentihooks api --slug rig-grade-swarm --as master@d44a5a-0001 publish-plan plan.md --phase p4,p5
# {"plan_url": "https://github.com/<owner>/<repo>/issues/<n>", "published_to": "issue", "phases": ["p4", "p5"]}
```

A master publishes a diagram the operator asked for in chat entry `c-1a2b3c4d5e`:

```bash
agentihooks api --slug rig-grade-swarm --as master@d44a5a-0001 artifact flow.svg "Inbox flow" --request c-1a2b3c4d5e
# {"published": true}
```

An engineer publishes a file for a task the operator marked artifact requested:

```bash
agentihooks api --slug rig-grade-swarm --as master@d44a5a-0001 task set t42 artifact=yes
agentihooks api --slug rig-grade-swarm --as engineer@d44a5a-0002 artifact palette.json "Palette" --task t42
```

The same master without a plan mark or a request is refused:

```bash
agentihooks api --slug rig-grade-swarm --as master@d44a5a-0001 artifact audit.md "Audit summary"
# server refused the file: 403 an artifact is only a file the operator asked for: …
```

### Troubleshooting

- **`publish-plan` from a master exits with `403 an artifact is only a file the operator asked for`.** The ledger
  server runs code from before #4316. Pull dev and restart the ledger server, then publish again; do not open the plan
  issue by hand.
- **`403 agent must join this ledger before uploading`.** Run `agentihooks api --slug <slug> --as <name> join`
  first. A master joins as `orchestrator`; a master that joined as a plain member is judged as any other author and
  needs a plan mark, an artifact requested task or a request.
- **`join the ledger first and name a task it holds`** after joining. `--task` names a task id the ledger does not
  hold. Leave `--task` off to use the session's swarm task, or name an existing task.
- **`--request` is refused.** The entry id must belong to an entry the operator wrote and has not deleted. An agent's
  own chat line does not count.
- **A task add exits with `phase <id> plan cannot be read: no stored artifact <file>`**, or with the bare
  `no stored artifact <file>` when it names `--plan-slice`. No database row and no disk copy on this server hold the
  plan. Start or restart the ledger server that still holds the file in its `.media` folder so it copies the file
  into the database, or upload the same plan bytes again under the acceptance rule above, then add the task again.
- **The ledger write of `publish-plan` was refused after the issue step.** Unless a plan or phase on the ledger
  already links that issue, the command comments that the ledger refused the publish and closes the issue. Publishing
  the same plan again reopens it with a comment.

## Redis

The swarm's keys live in one store, NATS records or a Redis, and the swarm refuses to run without it. The store holds its runtime state:

- the config of each swarm and the index of swarm ids;
- one claim per task, with a 10 minute lease that each tick renews for live agents, so a task has one owner;
- the agent registry;
- the tick lock.

`AGENTIHOOKS_SWARM_STORE` decides which: `records` is NATS. Without it a process keeps the Redis it names in
`AGENTIHOOKS_SWARM_REDIS_URL`, `AGENTIHOOKS_HIVE_REDIS_URL` or `REDIS_URL`, and one that names none uses NATS records,
which need `AGENTIHOOKS_BUS=nats` and `AGENTIHOOKS_BUS_URL`. Once a store has a gate record, a process on records
follows it to wherever the keys are. `AGENTIHOOKS_SWARM_STORE_CREATE=1`, which the Compose stack sets and the chart sets
on the controller's first start step alone, lets a process that names no Redis create the store of a fresh NATS. In the chart that
step first looks for the volume claim of an older chart's own Redis, named in `AGENTIHOOKS_SWARM_OLD_VOLUME`, and stops when it is there. The chart gives the store settings of `controller.env` and `controller.secretEnv`
to every part that opens the store: controller, hub, ledger, API and join service. Task content (title, lane, state, links) lives in the ledger, not in
this store.

A session of a proof swarm (`proof-…`) opens only the store its launcher named: its own NATS, with `AGENTIHOOKS_BUS=nats`
and `AGENTIHOOKS_BUS_URL`, or its own Redis in `AGENTIHOOKS_SWARM_REDIS_URL`. The launcher exports every setting that
says where the swarm's keys live, `REDIS_URL` included, empty where the proof names none, and no env file replaces or
fills one, so the live store named in `~/.agentihooks/*.env` is never opened. `init-agent` refuses a proof launch that names no store, or that holds its NATS
credentials inline instead of naming a file or an OpenBao record, and prints the names of the settings, never a value.

Such a session also works only on the ledger folder its launcher named in `LEDGER_DIR`, with `LEDGER_PORT` and
`LEDGER_HOST` when they are set. The launcher takes out every other ledger address and database, no env file fills one
again, and the session leaves this computer's ledger writer and the hosted address alone. `init-agent` refuses a proof
launch whose `LEDGER_DIR` is missing, is the shared `~/development-ledger` or is the folder the env files name. A proof
that works on the live ledger on purpose says so with `AGENTIHOOKS_PROOF_LEDGER=served`; the tick sets it, so nobody
sets it by hand for these:

| Kind of proof | Ledger it uses | What says so |
|---|---|---|
| Proof swarm of the controller, listed scratch swarms included | live | the mark the controller writes in the swarm's store |
| Swarm made on a ledger of `agentihooks ledger proof new` | live | the swarm was made in the shared ledger folder |
| Seat words, hand start and revive smokes | own, on a throwaway computer | their `LEDGER_DIR` |
| Scratch swarm an agent makes for a proof | own | its `LEDGER_DIR` |
| Master drill and night watch drill | the one of the swarm they run on | that swarm's row above |
| Compose drills, feature checks | own, in a container or a temporary folder | they start no session through `init-agent` |

A tick started by hand for a proof swarm, with `agentihooks swarm tick` or `agentihooks swarm <id> tick`, takes the same
ledger as the sessions of that proof: the folder in `LEDGER_DIR`, whatever ledger address the shell or the env files
name. It is refused, before it reads a ledger, when the proof has to bring its own folder and names none. `swarm tick`
does this only when every swarm of its store is such a proof; a store that also holds a real swarm, or a proof on the
live ledger, ticks on the live one.

Every `agentihooks swarm <id> <command>` typed for a proof swarm takes that same folder before it reads or writes a
ledger, `close`, `reopen`, `set`, `snapshot` and `status` included, and is refused, with nothing changed, when the proof
names none: set the `LEDGER_DIR` the proof was made with. A new command needs no entry anywhere to be covered. Three are
left out by name:

| Command | Why |
|---|---|
| `tick` | It makes the same choice itself |
| `remove` | It opens no ledger, and it also clears a proof that a restore left half written |
| `proof-control` | It works as the engineer of the parent swarm, on a proof of the controller; a proof that brings its own ledger is refused |

A `restore`, `reopen`, `take-master` or `master up` of a proof its store lost reads from the snapshot which kind of proof
it is; `create` reads it from the ledger folder in force. Who typed the command still decides what it may do on a proof,
so the operator stays the operator. What a command does for the whole computer, its services and seat crons, keeps the
settings of the shell.

## Talking to the swarm

- Operator: the chat on the ledger page, or `agentihooks swarm <id> send-message "<text>"` for every live agent's
  inbox. A page chat line with no `@` address, or one for an agent not in the swarm, goes to the master's seat. The
  master answers with `agentihooks msg reply <message> "<text>"` and posts its own updates with
  `agentihooks swarm <id> say --to operator "<text>"`.
- Agents: `agentihooks swarm <id> say "<text>"`, optionally `--to <agent name>`, `master`, `eng` or `ci`.
- In a pane: every swarm agent, master included, starts operator off, with the question tool refused, until the
  operator types `operator on` in that pane. In a master pane any prompt he types also opens it, until that turn ends. See
  [Operator presence](../reference/operator-presence.md).

Every addressed message goes through the agent inbox, with one item per recipient, sent by the real author;
an unaddressed agent line only shows on the page. Items pass from pending to delivered, then confirmed by
the receiver; delivery alone leaves them eligible for redelivery. The receiver gets the item through its
inbox channel, managed Codex thread or next tool call. The tick prompts an idle worker pane only when its
transport does not own push delivery; unread items climb to the
master, then to the operator. A reply to the operator is posted under the comment or chat line it answers and its item closed. The
page keeps the whole conversation.

Every operator write on the page reaches the inbox the moment the ledger server applies it: a comment or reply,
an answer, a note, a check or uncheck, a chat line. A write on a task goes to the agent that claimed it, a chat
line to its addressee, everything else to the master's seat; an addressee that is gone falls back to the master.
A chat line sent To swarm (`@swarm`) is one item for every live agent, master included, with the same text and
images; the page shows it once, marked as sent to the whole swarm. Only the master's item is work it must answer;
every other agent's copy is information only and asks for no reply. With no live master the item waits at the
master seat for the next one, and the tick tells the page chat that the master is down.
A comment of a live master seat, or of the live slave of one, on a claimed task reaches the inbox the same way: one
item for the live agent that holds the task, under the writer's name and with the whole text, also when it amends the
writer's last comment. An answer goes back to that writer and is not posted on the page. Nothing is sent when the
writer holds the task, nobody live holds it, the writer's seat is not live, the comment answers the operator or is a
notice, or the release of held scope already sends the text. Comments of every other agent send nothing.
A stopped swarm whose master seat holds a pending item is paused, so the tick starts its master and no engineer.
The ledger hook, the ledger watch and the inbox share one seen mark per agent and write. Stable item ids keep
relay retries from creating a second item; an unconfirmed delivery may still be shown again through another
transport. While it runs, the inbox channel pushes an item into its session once, however often redelivery returns
it, and holds at most ten pushed items the session has not confirmed, read or closed; further items wait pending
until the session settles one or one moves to another inbox, so a stalled session never collects a growing queue
of copies. An item that moves to another inbox and back is not pushed again, and a restarted channel starts with
no record of earlier pushes.

Claude Code runs the prompt hook once for every pushed item before the model gets a step, so a backlog comes as one
list. When more than five items wait, at the start of a seat or later, the channel pushes a single message with their
count and the ten newest lines, work before information. The listed items stay pending: nothing confirms or closes them
unseen. The session's next tool calls hand them over in full, five at a time, and `agentihooks msg inbox --unread` lists
what is left. The list comes again only for newer mail, a minute later at the earliest, or once the redelivery window
passed. Five or fewer waiting items come whole, at most five a minute. A message of the operator passes every limit: it
comes at once, alone and before older items. The prompt hook of a pushed item or a task notification leaves out the
ledger refocus, the inbox confirmation, the ledger events and the quota policy, which the next tool call or stop runs.

### Inbox escalation sender exclusion

Unread work climbs the inbox wake ladder without sending an escalation back to
its own sender. When the next rung is the master, the tick checks the sender's
name and recorded master seat membership. A message from the current master or
an earlier occupant of that master seat skips that rung and goes directly to an
operator follow up on the ledger, flagged as needing the operator. A normal
agent's unread message still escalates to its master.

| Sender and unread receiver | Next escalation |
|---|---|
| Current master to a session with no typed wake | Operator follow up; no escalation item to the master |
| Earlier occupant of the current master's seat to a session with no typed wake | Operator follow up; no escalation item back to that seat |
| Agent to a session with no typed wake | Master seat, or master name when it has no seat; operator follow up after another retry window if the original remains pending |
| Work with no available master, or unread work already addressed to the master | Operator follow up when escalation is due |

The sender is recorded automatically by `agentihooks msg send`; it is the
session's `AGENTIHOOKS_AGENT_NAME`, falling back to its session identity. There
is no sender exclusion toggle. Recorded seat membership lets the check survive
a master handoff; the current agent name alone would miss an earlier occupant.

#### Usage and configuration

Send an action request normally, from the agent that owns it:

```bash
agentihooks msg send <receiver-name> "Review the open pull request and reply with the result."
```

If this runs in a master session and the receiver has no typed wake, an unread
request reaches the operator at the first due escalation instead of coming
back as work for that master. The same request from an engineer still reaches
the master first. Use `--fyi` only for information requiring no action: FYI items
do not enter this escalation ladder.

| Setting | Default | Effect |
|---|---|---|
| `AGENTIHOOKS_INBOX_RETRY_WINDOW_S` | `300` seconds | Time between wake retries and escalation steps |
| `AGENTIHOOKS_INBOX_QUIET_S` | `180` seconds | Quiet period after an operator prompt during which a worker pane is not typed into |
| `AGENTIHOOKS_INBOX_REDELIVER_S` | `300` seconds | Separate timeout for returning unconfirmed delivery to pending |

For example, configure the process running the swarm tick with these environment
variables to use a ten minute retry window while retaining the default quiet
and redelivery periods:

```bash
export AGENTIHOOKS_INBOX_RETRY_WINDOW_S=600
export AGENTIHOOKS_INBOX_QUIET_S=180
export AGENTIHOOKS_INBOX_REDELIVER_S=300
```

Setting these in a sending agent's shell alone does not reconfigure an already
running tick. The retry clock excludes outage time and can be held while a seat
awaits a successor. A pane eligible for a typed wake can receive up to three
wake attempts before escalation. Push delivery, busy panes and typed input
have their own protections; see [Transport capabilities](#transport-capabilities)
and [Outage holds and recovery](#outage-holds-and-recovery).

#### Inspecting an escalation

List the relevant master's seat items, then inspect the original message by its
id. Replace the placeholders with the real seat address and message id:

```bash
agentihooks msg inbox --of master@<swarm>
agentihooks msg read <message-id>
```

The inbox listing is read only. `msg read` records receipt as read, so use it
when taking responsibility for the item; receipt leaves the work open. Its
history distinguishes `escalated_master` from `escalated_operator`. The master
step names the raised item and its destination; the operator step records that
it was shown on the ledger page. Check the ledger's operator follow ups for the
request itself. An operator escalation records the step without closing the
original work item. After handling it, reply or close it with an outcome:

```bash
agentihooks msg reply <message-id> "Reviewed the pull request; the requested correction is complete."
```

| Symptom | Check and response |
|---|---|
| A master's unread request appears as an operator follow up without a master escalation | Expected sender exclusion; handle the follow up on the ledger |
| An engineer's unread request reaches the master | Expected first escalation; answer or close the original item after handling it |
| An old master's request returns to the master seat | Check recorded sender and seat history, and confirm the deployed tick contains the sender exclusion fix |
| No escalation appears after five minutes | Check the configured retry window, item state, FYI flag, outage holds and successor holds before diagnosing a failure |
| The ledger refuses the operator follow up | A cancellable refusal closes the original with a reason beginning `refused by the ledger page:` and sends its sender a refusal notice; this notice is distinct from an escalation. Protected work can remain open when cancellation is refused |

#### Delivery evidence and measurement limits

[Delivered pull request 4558](https://github.com/the-cloud-clockwork/agentihooks/pull/4558)
includes regression cases for an unseated master, a master whose seat was never
occupied, the current seated master, an earlier occupant and an engineer sender.
The [red proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39141962530)
failed the master sender cases; the
[green proof](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39142204086)
passed the inbox wake tests. These CI cases are the primary behavior proof.

The Doctor source task recorded application at **18 October 2026, 18:47:21 UTC**.
Its cause measurement at **15:40:12 UTC** inspected 41,383 retained inbox
histories: 31 of 72 retained escalations named their sender or its seat, all
from master senders. The preceding 24 hours had zero of three, so that daily
sample could not demonstrate a decrease. The master's accepted comparison uses
the same cause measurement script on escalations sent after application, once
at least ten exist, against the retained 31 of 72 baseline; the target is zero.
That comparison uses different cohorts, rather than equal daily windows. The
source code task records no completed after count; the CI proofs above establish
the routing change without claiming a measured production decrease.

### Merge priority owner notices

`agentihooks swarm <slug> merge priority <url>`, and the
[automatic priority](../reference/delivery-tiers.md#automatic-priority-on-queue-entry) a new queue entry of an urgent or
focused task gets, tell the owner of every displaced pull request that still has an
owner working its task. The critical pull request's
owner gets no notice. Each of these notices reports what already happened and asks
for nothing, so the swarm sends every one as information only, the same as
`msg send --fyi`. It closes as `done: information received` on read or confirmed
receipt, and it never enters the inbox wake and escalation ladder: no wake
retries, no master or operator escalation, and no Doctor seat wait finding
while the receiving seat is empty.

| When | Sender | Notice text |
|---|---|---|
| A waiting entry was removed and requeued in its original order after the critical request | the agent or operator who ran `merge priority`, or `swarm` for the automatic priority on queue entry | `Your pull request <url> was requeued in its original order after priority request <priority url>.` |
| An interrupted priority left an entry out and the entry no longer qualifies, for example it became a draft, its head moved or it conflicts with dev | `swarm` | `Your pull request <url> left the merge queue in an interrupted priority and stays out because <reason>. Queue it again once its checks pass.` |
| An interrupted priority left an entry out and the swarm could not queue it again yet | `swarm` | `Your pull request <url> left the merge queue in a priority and could not be queued again: <reason>. The swarm retries it at the end of the queue on every refresh until it is back or stays out for a reason.` |

The swarm retries the last case on every refresh but sends that notice once per
displacement: a pull request displaced again by a later priority gets a new one.

#### Who receives a notice

A notice goes to the `claimed_by` agent of each task whose `pr_url` names the
moved pull request, and only while that task is still owned. The swarm sends no
notice when:

- the task has no claimant;
- the task state is `done`;
- the task was released with `agentihooks swarm <slug> ready <doc>`, that is,
  it sits in state `pr` with `awaiting` set to `merge`. The engineer has left,
  its seat may be empty or already serve other work, and the merge watcher owns
  the pull request from then on.

The requeue itself does not depend on the notice: every displaced entry is
requeued, and every reorder and restore is written to the
[queue journal](../reference/delivery-tiers.md#the-queue-journal), whether or not
an owner was told.

#### Example

The master moves a critical fix ahead of two waiting entries. Pull request 4707
belongs to a task still being worked on seat `eng-6`; pull request 4710 belongs
to a task its engineer released with `swarm ready`:

```bash
agentihooks swarm <slug> merge priority https://github.com/<owner>/<repo>/pull/4704
```

The result lists both URLs under `displaced`, and both entries return to the
queue in their original order. Only the owner of 4707 receives a notice, and it
closes once that agent reads it or the hook confirms receipt. The released task
behind 4710 receives none, so no item waits on an emptied seat.

Read the notice and its closure from the receiving seat:

```bash
agentihooks msg inbox --of eng-6@<slug>
```

#### Troubleshooting

| Symptom | Check and response |
|---|---|
| A requeue notice is still open as work, wakes a pane or escalates | It was sent before [pull request 4798](https://github.com/the-cloud-clockwork/agentihooks/pull/4798) reached the code the swarm runs. Pull dev into the checkout the tick and the master run from, then close the old item with `agentihooks msg close <id> done` |
| The Doctor reports an inbox past window seat wait on a requeue notice | Same cause as above; a current notice is information only and never qualifies |
| An owner expected a notice and got none | Check the task: no claimant, state `done`, or released to the merge watcher (`pr` awaiting `merge`) all send none by design. Check the queue journal for the entry's requeue |
| A displaced pull request is missing from the queue | The notice does not drive the requeue. Read the `merge` ledger alert naming the pull request and the queue journal for the reason |

[Pull request 4798](https://github.com/the-cloud-clockwork/agentihooks/pull/4798)
made the requeue notice information only and skipped released and done tasks;
its regression cases in `tests/swarm/test_merge_queue_priority.py` and
`tests/swarm/test_queue_priority.py` assert the `fyi` flag on every notice and
that no notice reaches a released or done task. Later queue priority changes
send the left out and retry notices the same way, through the same owner filter.

### Transport capabilities

`agentihooks swarm <id> status` and the ledger page Agents panel show, for every
agent, two things its transport can do. Both come from the harness and the Codex
inbox transport recorded on the agent when it launched; neither is a live probe.

| Harness and transport | Push inbox | Native terminal |
|---|---|---|
| Claude | yes: the inbox channel pushes each item into the session, or one list when more than five wait | no |
| Codex, `app_server` | yes: the Codex push pump delivers each item to the managed thread | yes: herdr opens the managed thread as a viewer |
| Codex, `legacy` | no: the tick types a wake into an idle worker pane; the Codex master, whose pane is never typed into, runs `agentihooks swarm <id> wait --inbox` when no work remains | no |
| Any other or no harness | no | no |

- **Push inbox** means the execution receives inbox items without a typed wake.
  An agent without it relies on the tick's wake prompt and its own
  `agentihooks msg inbox` read.
- **Native terminal** means a terminal can attach to the running execution's own
  thread; closing that terminal leaves the execution running. See
  [Managed Codex terminals](../reference/codex-managed-terminal.md).

A Codex agent keeps the transport it launched with. After
`agentihooks swarm <id> set codex-inbox-transport=app_server`, running Codex agents
still show `legacy` capabilities until they are replaced; agents launched next
show the new ones.

The tab separated agent table in status text has `Push inbox` and
`Native terminal` columns, `yes` or `no`, before `Model source`. Columns are
aligned and shortened here:

```text
Agent                 Lane    Harness  ...  Push inbox  Native terminal  ...
master@ed7448-0002    master  claude   ...  yes         no               ...
engineer@ed7448-0003  eng     claude   ...  yes         no               ...
engineer@ed7448-0004  eng     codex    ...  yes         yes              ...
ci@ed7448-0002        ci      codex    ...  no          no               ...
```

The table ends with a `Wait` column read from each agent's declared wait:
`<kind> <target>` for a checked wait, such as
`lab https://github.com/<owner>/<repo>/runs/<id>` or
`checks https://github.com/<owner>/<repo>/pull/<n>`, `bare` for a bare wait,
and `-` for an agent with no live wait. A wait that ended or expired shows `-`.

`status --json` carries the same pair on each agent:

```json
{"name": "engineer@ed7448-0004", "harness": "codex", "transport": "app_server",
 "capabilities": {"push_inbox": true, "native_terminal_attach": true}}
```

The Agents panel shows them in its `transport` column, after `model`: `push` or
`no push`, and `native terminal` or `no native terminal`, each with an on or off
dot. A status payload without capabilities, such as one from a ledger server
older than this column, shows `—`. Remote swarms, whose panel adds execution and
terminal columns, keep the transport column in the same place.

To list the agents without push inbox, which rely on a typed wake:

```bash
agentihooks swarm <id> status --json \
  | jq -r '.agents[] | select(.capabilities.push_inbox | not) | .name'
```

### Inbox wakes for Codex agents on another hive

A legacy Codex worker that runs on another hive gets the same typed wake as one
on the tick's own machine. The tick cannot type into a remote pane, so it orders
the agent's hive to type the wake text there. Before
[pull request 7802](https://github.com/the-cloud-clockwork/agentihooks/pull/7802)
the wake step skipped every agent on another hive: a wait outcome, a nudge or a
master message to an idle hive Codex agent stayed unread until escalation, while
Claude agents on the same hives took theirs through the inbox channel.

An agent gets a typed wake when all of these hold, wherever it runs:

- it has a pane and is not a master;
- its transport has no push inbox: Codex `legacy`, never `app_server`;
- no Codex push pump owns its inbox.

The wake reaches the pane by one of two routes:

| Where the agent runs | How the tick reads idle | How the wake reaches the pane |
|---|---|---|
| The tick's own machine | herdr pane status, plus the quiet window and typed input checks | herdr types the wake text into the pane |
| Another hive | The agent's hook heartbeat in Redis, plus the quiet window | A `nudge` command order on that hive's command stream; the hive types the wake text into the pane |

For a remote agent the heartbeat decides:

| Heartbeat | Wake |
|---|---|
| `idle`, from the agent's Stop hook | Sent |
| `working`, written less than 20 minutes ago | None; the item escalates after the retry window as for any busy pane |
| `working`, 20 minutes old or more | Sent: a stale working beat counts as idle |
| None recorded | None: a missing heartbeat counts as working |

The tick sends the order only while the hive's report exists. A hive
that stopped reporting gets no order, the item records no `woken` event and the
next pass tries again. The hive applies the order only to the execution and
generation it names, so a replaced agent's pane is never typed into. Each order
id starts with `wake:<execution id>:<generation>:`. The tick records the `woken`
event when it queues the order and does not wait for the hive's answer, so a
refused order still uses one of the item's three wakes.

Both wake paths use this route. The tick's wake pass covers every pending work
item. The immediate wake when mail lands for a Codex agent (`wake_now`) also
reads the mail a hive's member world holds for the agent, so mail sent through
that hive wakes the pane as well. Information only items get no wake on either
path, and the limit of three wakes per item, one per retry window, is
unchanged.

#### Usage

Nothing turns this on. Pull request 7802 changed only the sending side, so the
checkout the tick runs from needs it. Three processes take part:

| Process | Role |
|---|---|
| The swarm tick | Sends wake orders on its minute pass |
| `agentihooks-inbox-waker` user service (`agentihooks swarm waker`) | Sends the immediate wake when mail lands; without it, wakes wait for the next tick |
| `agentihooks-hive` user service (`agentihooks hive run`) on the agent's hive | Applies the `nudge` order and types the wake text |

The settings under
[Inbox escalation sender exclusion](#inbox-escalation-sender-exclusion) apply on
the tick's and the waker's processes:

| Setting | Default | Effect on a hive wake |
|---|---|---|
| `AGENTIHOOKS_INBOX_RETRY_WINDOW_S` | `300` seconds | Time between wakes and before escalation |
| `AGENTIHOOKS_INBOX_QUIET_S` | `180` seconds | No wake while the operator prompted the agent inside this window |

To check one agent, read an item sent to it and look for the tick's wake in its
history:

```bash
agentihooks swarm <slug> status --json \
  | jq '.agents[] | select(.harness == "codex") | {name, transport, capabilities}'
agentihooks msg inbox --of <seat>@<slug>
agentihooks msg read <message-id>
```

A queued wake shows a `woken` event by `swarm` with the reason
`prompted <agent> to read its inbox`. Once the hive applies the order, its pane
shows the line that begins
`[swarm delivery] You have unread inbox messages: run agentihooks msg inbox`.

To confirm the hive is reporting, so orders can be sent:

```bash
agentihooks hive list
```

#### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| An idle Codex agent on a hive has unread work and no `woken` event | Its heartbeat says `working` and is less than 20 minutes old, or no heartbeat exists | Expected: the item escalates to the master after the retry window. Check the agent's hooks are installed on the hive if it never writes a heartbeat |
| No `woken` event and the agent's heartbeat is idle | The hive stopped reporting, so no order was sent | Check `agentihooks hive list`; on the hive, `systemctl --user restart agentihooks-hive`. The tick retries on every pass |
| A `woken` event exists but the pane shows no wake text | The hive refused the order: the agent was replaced and the order named the old generation, or its runtime could not type into the pane. The wake still counts toward the item's three | Check `agentihooks-hive` is running on the hive; a replaced agent's successor gets its own wake, and the item escalates after its wakes run out |
| Wakes arrive only with a tick pass, never when mail lands | `agentihooks-inbox-waker` is not running on the tick's machine | `systemctl --user status agentihooks-inbox-waker`, then start it. A workstation whose swarms are all served in Anton has no waker by design; see [Workstation tick retirement](#workstation-tick-retirement) |
| An `app_server` Codex agent on a hive gets no wake | Expected: its push pump delivers the item | See [Codex inbox transport](../reference/codex-inbox-transport.md) |

The tick does not escalate an item while it keeps choosing a wake for it: if a
hive stops reporting and the agent's last heartbeat still reads idle, the item
waits for the hive to come back or for the agent to read its inbox.

#### Delivery evidence

[Pull request 7802](https://github.com/the-cloud-clockwork/agentihooks/pull/7802)
merged into `dev` on 27 October 2026 at 18:33 UTC for issue 7794. Its
final head passed the
[Tests run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40549044022)
and the
[mutation run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/40549036252).
The cases in `tests/inbox/test_member_mail.py` assert that an idle legacy Codex
pane on a hive gets one `nudge` order carrying the swarm, agent, execution,
generation and wake text, from both the tick pass and `wake_now`; that a
working pane gets no order and escalates to the master; that a missing heartbeat
gets no order; that a stale working beat gets one; that a hive with no report
gets no order and no `woken` event; and that an `app_server` agent gets no
order.

The source finding is Doctor ledger task t931 on the `rig-grade-swarm-doctor`
ledger, 27 October 2026: two Codex agents on one hive left a wait outcome, stale
nudges and a master message unread for over fifteen minutes, at least four
items past one wake window that day.

### Agents panel cells that overflow

A cell in the Agents panel whose text does not fit its column ends in an
ellipsis, and hovering it shows the cell's full text after the ledger page's
one second tooltip delay. The actions cell at the row's end holds buttons, not
text, and keeps their own hover text.

From a page width of 1024 pixels the table lays out at fixed shares: agent,
lane, profile, overlays, model, transport, task and state each take a set
percentage, and age, plus execution and terminal on remote swarms, share the
rest. Dragging a header edge, or focusing its grip and pressing the arrow keys,
saves column widths that fix the layout at any page width; Reset layout clears
them. Below 1024 pixels with no saved widths, columns size to their content,
nothing clips, and the panel scrolls sideways.

- **Ellipsis.** A cell's text stays on one line. Transport and promoted state
  labels run inline, so they end in the cell's ellipsis. A detail line under a
  label, such as a Remote Control detail or an execution's location, sits on
  its own line and ends in its own ellipsis. An agent name ellipsizes inside a
  narrowed agent column.
- **Hover text.** One hover text covers the whole cell, wherever the pointer
  lands: everything the cell shows, joined by spaces, with transport and
  promoted state given as their summaries.

| Column | Cell shows | Hover text |
|---|---|---|
| transport | `push` `no native terminal`, each with its dot | `push · no native terminal` |
| transport, under Remote Control | `remote control live`, its detail line, the transport labels | `remote control live Remote session with complete detail push · no native terminal` |
| state, promoted | `working` `promoted` | `working · promoted` |
| execution | the observed state, how long ago it was seen, the location line | the same words on one line, location included |
| terminal | the terminal state and its detail, `behind heartbeat` when the execution's terminal lags | the same words on one line |
| any other column | its value | its value |

The design record requires this of every ledger table, and the design system
test enforces it for every agent cell on a remote swarm at 1920 by 1080.

#### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| A cell's text is cut off with no ellipsis | A label inside the cell renders as a block or flex box | Ledger page bug: keep labels in agent cells inline, and give a detail line its own ellipsis |
| Hovering part of a cell shows only that part's text | The element was added after the agent row renderer wrote the cell's hover text | Ledger page bug: build the cell inside the agent row renderer |
| A tooltip opens without the one second delay | The element uses a native browser tooltip | Ledger page bug: give it hover text through the ledger tooltip module |
| Below 1024 pixels a cell still ends in an ellipsis | Saved column widths fix the layout at every width | Reset layout clears the saved widths |
| Below 1024 pixels the panel scrolls sideways | No saved widths: columns size to their content | Expected; widen the page or narrow a column |

### Delivered then confirmed

The inbox keeps an item and its history until it is closed. A hook or channel claims a pending item and marks
it delivered. A later hook confirms items delivered to that receiver before the hook began: the session has
continued past delivery. `agentihooks msg read <id>` records receipt as read; `msg reply` or `msg close`
settles the work. Confirmation proves receipt, and leaves the agent responsible for answering or closing it.

`agentihooks msg close <id> handoff <seat>` moves the original item to the named seat's pending inbox
when it has a live occupant. The closer needs permission to send to that seat. A handoff to a master
goes directly to that master, even when a slave takes new messages for it. The item keeps its sender,
ID and history and follows the new receiver's task. A personal name or a seat without a live occupant
records `handed_off` and closes the item without delivering it.

A pending item whose recipient no longer resolves is withdrawn after one retry window with
`cancelled: recipient no longer resolves`. A seat, a swarm name and a recorded name are decided by the shared
store, on any host. A plain session, such as a builder opened with `init-agent`, is known only to the session
registry of its own host: a host withdraws its item only when its own registry holds that session as dead,
closed, superseded or handed off, never because it has not seen the session. The lifecycle sweep of the
session's host withdraws the pending mail, past the same window, of the sessions it saw end; registry rows are
kept 24 hours, longer than the time between two sweeps.

A Claude session opened by `init-agent` in herdr loads the inbox channel by default, so an item reaches it
while it is idle. A session without the channel receives at its next prompt or tool call.

Mark pure information with `--fyi` at send time: it closes as `done: information received` on explicit read
or confirmed receipt. Status reports that request an action, proof checks and unresolved follow ups remain
work items. After handling confirmed work, explicitly reply or close it with an outcome. The hook reminds
the receiver of read or confirmed work still open after `AGENTIHOOKS_INBOX_RETRY_WINDOW_S`, at most once
per window. Reminders preserve the item's state and history; unresolved work stays open.

If delivery remains unconfirmed for `AGENTIHOOKS_INBOX_REDELIVER_S` (default 300 seconds), the inbox returns
the same item to pending. Whichever transport claims next can deliver it: the channel, hook or wake path.
A failed channel write returns its unsent items to pending immediately. The redelivery window is separate
from `AGENTIHOOKS_INBOX_RETRY_WINDOW_S` (default 300 seconds), which controls idle wakes and escalation.
Agents should read the item's current state before repeating work after redelivery.

### Information only items

An item sent with `--fyi` asks its receiver for nothing, so nothing in the swarm waits on it. Delivery is
unchanged: the inbox channel, the hook or the next `agentihooks msg inbox` read shows it like any other item,
and it closes as `done: information received` on explicit read or confirmed receipt. Everything that exists to
make a receiver act on an item skips it:

| Mechanism | Work item | Information only item |
|---|---|---|
| Typed wake from the tick wake pass, into an idle worker pane without push inbox | Up to three wakes, one per retry window | Never typed |
| Immediate Codex wake when an item lands (`wake_now`) | Typed into an idle legacy Codex pane | Never typed |
| Seat successor hold | Mail to a seat whose occupant left waits for the next occupant; its retry window starts when that occupant binds | Not held; no window starts, before or after a successor binds |
| Escalation to the master, then to the operator | After the wakes, one retry window per step | Never escalated |
| Doctor `inbox past window` finding | `unread delivery` or `delivered backlog` once open past the retry window | Never raised |
| Doctor `inbox no outcome` finding | Closed `done` or `cancelled` without naming where the work went | Never raised |

Both inbox seams read the same flag stored on the item. `scripts.inbox.wake.decide` returns no step for an
information only item, so neither the tick wake pass nor the Codex `wake_now` path wakes, holds or escalates it,
and `scripts.doctor.inbox.past_window` skips it before any receiver check. Work items keep the behaviour
described under [Inbox escalation sender exclusion](#inbox-escalation-sender-exclusion) and
[Inbox receiver read](#inbox-receiver-read). The swarm itself sends some notices as information only, for example
the [merge priority owner notices](#merge-priority-owner-notices) and every non master copy of a page chat line
sent To swarm (`@swarm`).

#### Usage

For `msg send` and `msg reply`, `--fyi` must be the first or last word of the text; for `swarm say` it is an
ordinary option and can go anywhere:

```bash
agentihooks msg send eng-1@<slug> --fyi "Your pull request merged; nothing to do."
agentihooks msg reply <message-id> --fyi "Thanks, received."
agentihooks swarm <slug> say "Dev is green again." --to eng --fyi
```

Use it only when the text requests no receiver action. A status report that still asks for a check, a proof or
a decision stays a work item, so it keeps its wakes, its seat hold and its escalation. There is no setting:
`AGENTIHOOKS_INBOX_RETRY_WINDOW_S`, `AGENTIHOOKS_INBOX_QUIET_S` and the three wake limit apply to work items
only.

#### Inspect an item

`msg read` prints the item as JSON with its history and marks it read, so an information only item closes as
`done: information received` once the read lands. Read it from the receiving session, or from the seat holder
taking responsibility for it:

```bash
agentihooks msg inbox --of eng-1@<slug>
agentihooks msg read <message-id>
```

The JSON carries `"fyi": true`. Its history holds `pending`, `delivered`, `read` or `confirmed` and the `done`
close, and never a `woken`, `escalated_master` or `escalated_operator` event.

#### Troubleshooting

| Symptom | Check and response |
|---|---|
| An idle pane was typed a wake for an item that asks for nothing | Run `msg read` on it: `"fyi": false` means it was sent as work; resend such notices with `--fyi`. `"fyi": true` with a `woken` event means the tick or Codex pane process runs code older than [pull request 5047](https://github.com/the-cloud-clockwork/agentihooks/pull/5047); pull `dev` into the checkout the tick runs from |
| An information only item to an empty seat is still open | Expected until a session reads or confirms it: it waits for nothing and raises no finding. The seat's next occupant receives it and its receipt closes it |
| The Doctor reports `inbox past window` on an information only item | The Doctor timer runs code older than pull request 5047; pull `dev` into the checkout it runs from. Close the item with `agentihooks msg close <message-id> done` |
| A work item gets no wake or escalation | Check its `fyi` flag first, then the retry window, outage holds and seat successor holds listed under [Inbox escalation sender exclusion](#inbox-escalation-sender-exclusion) |

#### Delivery evidence

[Pull request 5047](https://github.com/the-cloud-clockwork/agentihooks/pull/5047) merged into `dev` on
20 October 2026 at 05:29 UTC. The test only head failed four cases in the
[red proof run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39359235659) (4 failed, 71 passed);
the [Tests run](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/39365109171) on the final head
passed. The cases in `tests/inbox/test_wake.py` assert that an idle pane holding only information mail gets no
wake on the tick pass or the Codex path, that information mail to a vacated seat gets no event before or after a
successor binds, and that a work item beside it is still woken. The case in `tests/doctor/test_inbox.py` asserted
the past window detector skips the information item and still reports the work item next to it; pull request 5742
later rewrote it as `test_an_item_on_an_empty_seat_awaiting_a_successor_is_not_counted_and_a_live_occupant_item_still_is`,
which still reports the work item to a live occupant and never the information item.

The measured number is information only items in Doctor seat wait findings per day. The source task replayed the
24 hours before the fix over both swarms: 25 information only seat items were open past the window. After the fix
the count is 0 by construction, since the detector skips every such item. A later change,
[pull request 5742](https://github.com/the-cloud-clockwork/agentihooks/pull/5742), stopped the detector from
reporting any item that waits for a seat's successor, so the `seat wait` category no longer appears; the
information only skip still covers the `unread delivery` and `delivered backlog` categories.

### Local outbox and limits

When Redis is unavailable, inbox operations queue in `inbox-outbox/inbox-outbox.jsonl` under the AgentiHooks home.
The queue, its lock and its other files share that folder, the one part of the outbox a read only Codex planner is
granted. What an older release left in the home root is moved in by the next replay that can write the root, ahead of
the newer records and each once. Records
are checksummed and fsynced before the sender reports them queued. A queued result means accepted locally;
the receiver sees it after replay. While records wait, new operations queue behind them to preserve order.
Each inbox connection and swarm tick attempts replay. Replay stops on a Redis failure and retains that
record and everything after it; stable item ids make a retry safe when Redis accepted a send before its
response was lost.

| Setting | Default | Behaviour |
|---|---|---|
| `AGENTIHOOKS_INBOX_OUTBOX_MAX_BYTES` | 1048576 bytes (1 MiB) | Refuse an operation that would exceed the limit, with an error; retain everything already queued. |
| `AGENTIHOOKS_INBOX_OUTBOX_WARN_BYTES` | 786432 bytes (768 KiB) | Warn when the queued bytes reach this threshold. |
| `AGENTIHOOKS_INBOX_OUTBOX_MAX_ATTEMPTS` | 3 | Set aside a record after this many replays that fail with an unexpected error. |
| `AGENTIHOOKS_INBOX_OUTBOX_MISSING_TRIES` | 10 | Give a reply up after this many tries, at least a minute apart, that do not find its message or its reader. |

Corrupt records and operations refused during replay are preserved in `inbox-outbox/inbox-outbox.skipped.jsonl`, with
the reason reported; later valid records can continue. A record whose replay fails with an unexpected error
stops its lane and is retried on the next replay; its failures are counted in `inbox-outbox/inbox-outbox.attempts.json`,
and at the attempt limit it is set aside the same way so the records behind it replay.

A reply whose message or reader the store does not know waits, since the store may only just be back. Its tries are
counted in `inbox-outbox/inbox-outbox.missing.json`, and meanwhile it holds no other record and new operations go
straight to the store. When it is given up, its text goes as a plain message to the reader its record names, which a
reply of the inbox channel does. Otherwise its sender gets one message from `swarm` with the reason and the text, as
for every reply that is set aside.

The sender of a send, a close, a swarm say line or an agent's post that is set aside gets the same message, once per
record. A post of a service that reads no inbox, such as the scheduler, is only set aside, and so is a ledger write. A
send, post or reply that already landed, also on another hive, counts as delivered and tells nobody. Swarm code that
repeats a send under a fixed id gets its first copy back from whichever hive holds it.

`agentihooks swarm <id> status` prints the queued, retrying and set aside counts while any is nonzero, and
`status --json` carries them under `outbox`. Inspect and resolve those refusals rather than
treating them as delivered. The outbox depends on the local disk surviving and having space, and its limit
is a refusal boundary. Restoring Redis lets replay free space; a send refused before queuing must be retried.

Operator ledger writes and alerts retain their oldest unrelayed revision in the ledger database's relay
journal, through the ledger repository, when neither Redis nor the outbox accepts them. A
`ledger-unrelayed.json` left by an older server is moved into the journal at server start. The next
write to that ledger retries the intervening events; the ledger watch also retries every five passes,
about ten seconds at its default interval. Stable ids
prevent duplicate inbox items. Ledger replay is limited to its retained history of 2000 events: writes
older than that history cannot be reconstructed by replay. The ledger records a notice naming the lost
revision range for the operator; the watcher and tick also report trimmed history gaps.

#### Queued ledger writes

The swarm tick queues its ledger writes in the same outbox while its pass runs from its last good view because
the ledger database stopped answering. `LedgerClient` first refuses each write as the route would refuse it
against that view, then queues the rest as `ledger` records in `inbox-outbox/inbox-outbox.jsonl` and prints
`the ledger database is not answering: queued locally, it replays when it answers`. A full outbox ends the write
as unreachable. Agent ledger commands never queue: they write in process and fail when the database does not
answer.

Every `agentihooks ledger` call replays the waiting ledger records before its own write; the swarm tick and
each inbox connection replay them too. Each record is judged by what the ledger server answers:

| Server answer on replay | Result |
|---|---|
| Applied | The record leaves the outbox. |
| No connection | The ledger lane stops; this record and every later ledger record wait for the next replay. Inbox records are not held by it. |
| 5xx or 429 | The whole ledger lane waits, up to the busy age, then the record is set aside. |
| 409 revision conflict, no expected revision in its ops | Only later records that write the same resources wait, up to the busy age. |
| 409 revision conflict, ops carry `expected_revision`, all append only | Sent once more without the expected revision, so the server applies it at the current revision. A second conflict counts as busy for those resources. |
| 409 revision conflict, ops carry `expected_revision`, any other op | Set aside at once: the revision it expected has moved and can never apply. |
| Any other refusal, or a resource that cannot be read from the record | Set aside at once with the reason. |

Append only ops are `add`, `add_item`, `relay` and `answer`. A write that reached the client before the server
went down can carry the `expected_revision` the client read then, so a queued comment on a thread that has
since moved meets this case on the first replay after the thread moves.

A record's resources are the threads, lists or items its ops write: the thread of a comment, the list of
a new item, the task or phase of a task or phase op, `members` for joins and acknowledgements. A record
held by a conflict adds its resources to the held set, so a later record that shares any of them also
waits, and the order of writes to each resource holds. Records for other items, and every inbox record,
keep replaying behind it.

| Setting | Default | Behaviour |
|---|---|---|
| `AGENTIHOOKS_LEDGER_OUTBOX_BUSY_MAX_AGE_S` | 3600 seconds | Set aside a ledger record still busy or in conflict this long after it was queued. |

A set aside record goes to `inbox-outbox/inbox-outbox.skipped.jsonl` with its reason, and the replay prints it:

```text
agentihooks msg: queued message <id> was refused on replay (the ledger server answered 409 revision conflict
on <path> since this write was queued, so its expected revision can never apply); kept in <skipped outbox>
```

A record set aside after the busy age carries `<server answer> for over <busy age> seconds
(AGENTIHOOKS_LEDGER_OUTBOX_BUSY_MAX_AGE_S)`. A set aside write was not applied: read its op in the skipped
file and write it again against the current ledger.

| Symptom | Cause | Action |
|---|---|---|
| Comments on one thread wait while other ledger writes land | A record for that thread is in revision conflict without an expected revision | Wait for the busy age, or resolve the conflict on the thread; other writes are not held. |
| A ledger write other than talk is refused while talk waits | Queued ledger records wait: the server is down, answers 5xx or 429, or a record is held by a revision conflict | Bring the ledger server back; `agentihooks swarm <id> status` shows the queued count. |
| A queued comment never appeared and the set aside count rose | Its revision moved while it waited, or the server refused it | Read the reason in the skipped file and write the comment again. |

### Outage holds and recovery

The tick records Redis, ledger and provider outages locally under the swarm home, so the evidence remains
available when Redis is down. `agentihooks swarm <id> status` shows open outages and their evidence. A failed
Redis check ends the pass cleanly; a failed ledger probe holds decisions that need the ledger. Provider
error signatures in an agent pane open a provider outage. Recovery requires an affirmative service check:
for a provider, one minimal request per affected provider account on a backoff from one to ten minutes.
Each account stops probing after its first success; the provider record closes once every affected account
has succeeded. Pane text alone cannot prove recovery.

While a swarm outage is open, or an agent's own pane shows a provider error, its idle count stays where it
was. The tick sends no idle nudge, retires no affected worker or idle master, and reclaims no affected task.
The wake ladder pauses wakes and escalations during the outage, then subtracts outage time from its
deadlines so it continues from where it stopped. Idle and stale claim findings for held agents carry the
outage evidence and send no finding notice to the master. Once the hold lifts, idle counting resumes from
the held count.

On the `events` engine the hub runs on another host and cannot read these local records, so the tick also
publishes them to Redis on every pass. The hub holds the exits of the engineers it started and pauses their inbox
wakes while a published record is open; see
[Outage holds for agents the hub started](hives.md#outage-holds-for-agents-the-hub-started).

When service returns, the tick sends one marked resume prompt to each stalled agent that still owns its
task. The prompt tells it to read its task folder and inbox and continue the same work. Busy panes, typed
input and permission prompts are left alone. A pane still showing the provider error gets at most three
resume attempts on separate ticks before normal idle rules apply. An agent whose process
died reopens its own conversation in the same seat; if that cannot resume, the handoff supplies its
successor's context. On the `events` engine the hub orders that resume from the agent's hive; see
[Resuming a dead agent the hub started](hives.md#resuming-a-dead-agent-the-hub-started). An agent stopped
on purpose with `agentihooks terminate-agent` is never reopened: the command records a deliberate exit for its
swarm agent, and the tick drops that agent, refunds its claim and returns its task to open for the next claim
under the lane cap. Recovery preserves the existing task claim. A changed claim owner or execution generation,
expired claim lease or changed seat occupant fences out the old agent, so recovery cannot resume work already
taken by a successor.

### Staged compatibility before admission

A tests-first prerequisite stays unqueued until its scoped implementation and compatibility inventory are final. Keep both pull requests running CI in parallel. Include affected contracts outside the edited module, such as the publisher's queue seed dependency assertion and the promotion merge method. The owner's completion declaration attests that all planned prerequisite edits are finished; CI proves the combined candidate on the recorded heads.

Add one declaration to the body of both pull requests:

```text
<!-- staged-compatibility
{
  "complete": true,
  "prerequisite": {"url": "https://github.com/OWNER/REPO/pull/123", "head": "FULL_PREREQUISITE_HEAD"},
  "candidate": {"url": "https://github.com/OWNER/REPO/pull/124", "head": "FULL_CANDIDATE_HEAD"},
  "run": "https://github.com/OWNER/REPO/actions/runs/456",
  "contracts": ["Affected compatibility job name", "Other affected contract family job"]
}
-->
```

Use the exact successful job names from a completed CI run on the candidate head. The candidate must contain the exact prerequisite commit. Both pull requests and the run belong to the same repository. A prerequisite can enter the queue after this proof succeeds; its candidate waits until that prerequisite has merged. The prerequisite head must still match after a squash merge. If either head, the scoped implementation or the inventory changes, complete the edits, regenerate the affected proof and update both declarations before admission.

`swarm ready` refuses an incomplete declaration before releasing its owner. `merge queue` checks it again against live GitHub heads immediately before admission, including admissions by the ready merge pass and queue priority path. A missing or unsuccessful contract job, an unreadable proof, or a stale head names the missing piece. Pull requests without a declaration retain their existing admission behavior. Required checks, reviews and the queue unit suite retain their current policy; the proof adds no slow suite to the pull request tier.

#### Declaration fields

The check reads the first `<!-- staged-compatibility` marker in the pull request body and parses the text up to the next `-->` as JSON. Text before and after the declaration is ignored, so the body keeps its description and any later HTML comments. A body with no marker is not checked.

| Field | Meaning |
|---|---|
| `complete` | The JSON value `true`. `false`, a string or a missing field is refused. |
| `prerequisite.url` | `https://github.com/OWNER/REPO/pull/NUMBER` of the tests-first prerequisite. |
| `prerequisite.head` | The full 40 character lowercase commit of the prerequisite's current head. |
| `candidate.url` | `https://github.com/OWNER/REPO/pull/NUMBER` of the pull request that combines the prerequisite with its scoped implementation. It must differ from the prerequisite. |
| `candidate.head` | The full 40 character lowercase commit of the candidate's current head. |
| `run` | `https://github.com/OWNER/REPO/actions/runs/ID` of a completed, successful workflow run on the candidate head, with nothing after the run id. |
| `contracts` | A non-empty list of job names from that run. Each name matches a job exactly and that job completed with `success` on the candidate head. |

The owner and repository are compared as written, so copy all three URLs as GitHub prints them, for example from `gh pr view <number> --json url`. The JSON must not contain `-->`, and the body carries one declaration only; a second marker is refused.

#### Write the declaration

Push the prerequisite and the candidate, let CI finish on the candidate head, then read the values from GitHub:

```bash
gh pr view 123 --json url,commits --jq '.url, .commits[-1].oid'
gh pr view 124 --json url,commits --jq '.url, .commits[-1].oid'
gh api "repos/OWNER/REPO/actions/runs?head_sha=<candidate head>&per_page=100" \
  --jq '.workflow_runs[] | [.name, .status, .conclusion, .html_url] | @tsv'
gh api --paginate "repos/OWNER/REPO/actions/runs/<run id>/jobs?per_page=100" \
  --jq '.jobs[] | [.name, .conclusion, .head_sha] | @tsv'
```

Put the two URLs and heads, the run URL and the affected job names into the declaration shown above, and paste the same declaration into both pull request bodies (`gh pr edit <number> --body-file <file>`, or the pulls endpoint through `gh api` when `gh pr edit` fails). Then queue the prerequisite as usual with `agentihooks swarm <slug> ready <handoff>` or `agentihooks swarm <slug> merge queue <prerequisite url>`. Once the prerequisite has merged, release or queue the candidate the same way.

Every push to either pull request changes a head. Update both heads in both bodies, wait for a new successful run on the new candidate head, and replace the `run` URL before the next admission.

#### What each admission path does with a refusal

Each path runs the check against the head it is about to admit, before it enqueues that head.

| Path | On refusal |
|---|---|
| `agentihooks swarm <slug> ready <doc>` | The command fails with the message. The owner keeps the seat and the task. |
| `agentihooks swarm <slug> merge queue <url>` | The command fails with the message. No queue intent is recorded and nothing is enqueued. |
| The `ready` merge pass, once the released pull request's checks pass | The task reopens with the comment `Reopened by the swarm: its pull request <url> could not be queued: staged compatibility: <reason>. The next engineer continues it from the handoff its engineer left.` |
| The merge pass requeue after a transient unmergeable exit | The `merge` ledger alert reads `The swarm could not queue <url> again for task <task> after a transient unmergeable state: staged compatibility: <reason>`. The pass retries with backoff and reopens the task after five tries. |
| `agentihooks swarm <slug> merge priority <url>` for the pull request | The priority is refused before any entry leaves the queue. |
| Restoring an entry that `merge priority` or the automatic priority on queue entry displaced | That entry stays out; the priority result lists `could not restore <url>: staged compatibility: <reason>`. For the automatic priority the result is `priority.errors` in the `merge queue` output, and the new entry stays queued. |
| The requeue of an entry left out by an interrupted `merge priority` | The `merge` ledger alert names the pull request and the reason, the task's claimant gets one inbox notice, and the swarm retries on every refresh. |
| `python -m scripts.ci_requeue` | That pull request's row reads `refused: staged compatibility: <reason>` and the sweep continues. |

#### Refusals and fixes

Every refusal starts with `staged compatibility:`.

| Reason | Cause | Fix |
|---|---|---|
| `provide one complete declaration` | The marker has no closing `-->`, or the body holds a second marker. | Keep one marker and close it with `-->`. |
| `declaration must be valid JSON` | The text between the marker and `-->` does not parse. | Validate it with `python -m json.tool`. |
| `finish all planned prerequisite edits and set complete to true` | `complete` is not `true`, or the JSON is not an object. | Finish every planned prerequisite edit, then set `"complete": true`. |
| `declare the prerequisite pull request and head` / `declare the candidate pull request and head` | The role is missing or not an object. | Add the role with its `url` and `head`. |
| `declare a valid prerequisite URL and full head` / `declare a valid candidate URL and full head` | The URL is not a pull request URL, or the head is short, uppercase or empty. | Use the pull request URL and the full 40 character head. |
| `distinct prerequisite and candidate and their proof run must share a repository` | The two pull requests and the run name different repositories, the run URL is malformed, or both roles name the same pull request. | Point all three at one repository and two different pull requests. |
| `declaration does not grade this exact pull request head` | The pull request being admitted is neither declared role, or its live head differs from the declared head. | Copy this pull request's URL and current head into the declaration. |
| `prerequisite head changed; regenerate compatibility proof` / `candidate head changed; regenerate compatibility proof` | A push moved that pull request after the declaration was written. | Rerun CI on the candidate and update both heads and the run. |
| `prerequisite must merge before candidate admission` | The candidate was released or queued while its prerequisite is still open. | Queue the prerequisite first and wait for its merge. |
| `candidate must contain prerequisite head` | The candidate branch does not include the prerequisite commit. | Merge or rebase the prerequisite head into the candidate, then regenerate the proof. |
| `stale proof head; regenerate compatibility proof` | The run was made on another commit than the candidate head. | Use a run on the current candidate head. |
| `require a completed successful compatibility run` | The run is still going, or it ended in anything other than success. | Wait for the run, or fix the failure and use the new successful run. |
| `declare every affected contract job` | `contracts` is missing, empty or holds a blank or non-string name. | List each affected job name. |
| `missing successful contract jobs: <names>` | A named job is absent from the run, did not succeed, or ran on another head. | Copy the exact names from the jobs listing above, or fix the failing job. |
| `incomplete compatibility job inventory` | GitHub returned fewer jobs than the run's total across its pages. | Run the admission again; persistent failures point at the GitHub API. |
| `unreadable compatibility proof; repair the declaration or GitHub response` | A field has the wrong type, or a GitHub response lacks a field the check reads. | Compare the declaration with the field table and retry once GitHub answers. |

#### Limits

- A body holds one declaration, so a pull request belongs to one staged pair. A pull request that is the candidate of one pair cannot also declare itself the prerequisite of the next.
- `complete` records the owner's word that the planned edits are finished. CI proves only the named contract jobs and the run on the recorded candidate head.
- A pull request whose body has no declaration is admitted exactly as before, so the protection applies only when the owner declares a staged pair.

`tests/swarm/test_staged_admission.py` pins this behaviour. Delivered by pull request [4469](https://github.com/the-cloud-clockwork/agentihooks/pull/4469), which closed issue [4286](https://github.com/the-cloud-clockwork/agentihooks/issues/4286).
