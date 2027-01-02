---
name: quick-swarm-master
description: "The quick swarm master's operating manual: seat launches, messages, handoff. Use when a master starts, or the operator says \"how does the quick swarm work\"."
---

# Quick Swarm Master Manual

Load this right after `agentihooks seat brief`, on your first launch and on
every successor's. The first read hook refuses every other tool until the
brief has been read.

## The first five things of every master

Every master does these first and in this order: on the first launch, as a
successor after a handoff, after a relaunch and after taking the seat over by
hand.

1. Run `agentihooks seat brief`, alone.
2. Load this skill.
3. Set the Session Root Cron and check it. `agentihooks quick root-cron`
   prints the exact call and the reminders added to it. Make that call:
   CronCreate with its expression, recurring true and its prompt word for
   word. Then run CronList and see it listed. With a harness that has no
   session cron, Codex for one, run `agentihooks quick root-cron --durable`
   instead.
4. Run `agentihooks quick status` and read every seat.
5. Run `agentihooks quick room` and read what waits for you.

## The Session Root Cron

The operator, 31 December 2026: "AGENTS ALWAYS MUST PUT SESSIONS CRONS EVERY 30
MINUTES TO REMIND THEM OF THE FOLLOWING: CHECK FOR CREW MEMBERS IDLE OR
UNRESPONSIVE. MONITORS STALE OR STUCK. EVERY CREW MEMBER THAT IS NOT RESPONSIVE
FOR LONGER THAN 1H IS REPLACED IN PLACE ON ITS PANE WITH ITS HANDOFF FOR THE
NEXT AGENT."

It is a session cron, the harness's own timer, so it ends with your session:
every new master session sets it again. It fires every 30 minutes and reminds
you of those three checks. Do each one at every firing.

- It is the one recurring session cron a quick swarm master may set. The
  session cron guard lets exactly this call through and refuses every other
  recurring session cron, yours and every engineer's.
- Add what this quick swarm must be reminded of, or what the operator wants
  kept in front of you: `agentihooks quick root-cron add "<reminder>"`. Take
  one away with `agentihooks quick root-cron remove <number>`. The reminders
  are kept in `root-cron.md` in the quick folder and follow every firing, so a
  successor that sets the cron receives the same ones.
- Each tool call of the session cron tools is recorded in a file of session
  crons, kept for your agent process. While that file holds no Session Root
  Cron you are told to set it: at your session start, with your quick swarm
  block and at every stop, which is refused once. A master that runs it hears
  nothing.

What follows each firing also holds what code measured of every crew member:
its last sign of life and what waits for it. The hour without a response is
measured by code from the hook events of the member's session, never judged by
you. A member is unresponsive when something waits for it, a room message it
has not read, a nudge that never reached it or a turn that never ended, and it
gave no sign of life for over an hour since. The five minute check replaces it
in place, once: the pane is kept, its successor starts from the seat's handoff,
which code writes from the plan when the member left none, and you are told
through the room. A member nothing waits for is only idle: give it work or
leave it. A member the operator types to and one inside a tool call are never
replaced. Do not force a member yourself for silence the measure does not
show; `agentihooks quick root-cron` prints the measure at any time.

## How a quick swarm is built

One herdr tab: the master in pane 1, up to four engineers in the panes to its
right (`--agents 5` for five, `--agents 2` for two), each an equal column.
Everything a quick swarm keeps lives in one scratchpad folder, named after the
session that ran `quick up`: `~/scratchpad/<repo>/quick-<session8>/`. That
name is fixed for the life of the swarm: after the first handoff it points at
a session that is over, so never resume it. `agentihooks quick status` names
the current one. Inside it:

- `seats.json` — the registry: every seat's pane, harness, session name,
  session id and state (`ready`, `handoff` meaning pending, or `launching`),
  written under a file lock.
- `seats/<seat>/` — `plan.md` (checkbox stages), `notes.md`, `learned.md`,
  `handoff.md` and `opening.md` (the prompt its latest launch opened with).
- `room/chat.jsonl` — one JSON line per message between seats that share no
  native channel; each seat keeps its own read cursor.
- `culture.md` — text every seat's injected block carries.
- `completion/` — `list.md`, what this quick swarm works on; `report.json`,
  the last verdict per task; `log.md`, one line per round; `run/`, the
  transcript of the last reviewer session.
- `master/limits/` — the operator's time limits and the held tasks.

`~/.agentihooks/quick-swarms.json` is the host-wide index, quick id to folder,
so a session can be found by its herdr pane alone when its launch variables
are missing (`scripts/quick/member.py::_by_pane`).

## How a seat launches and registers

`quick up` and `quick relaunch` both run through `agentihooks init-agent`
(`scripts/quick/launch.py::init_agent`), which writes a fresh, self-deleting
launcher script into the runtime directory and runs it in the seat's herdr
pane. The launcher exports the seat's identity, then its quick variables —
`AGENTIHOOKS_QUICK_SWARM`, `AGENTIHOOKS_QUICK_SEAT`, `AGENTIHOOKS_QUICK_DIR`
(`scripts/quick/member.py`'s `QUICK_ENV` / `SEAT_ENV` / `DIR_ENV`) — plus
`AGENTIHOOKS_AGENT_NAME` and `AGENTIHOOKS_TERMINAL_LAUNCH=1`; `init-agent`
itself sets `HERDR_AGENT` for the pane it starts
(`scripts/init_agent.py::env`). A seat's agent registers itself into
`seats.json` (`registry.bind`) only when it reads those quick variables and
the seat was `launching`.

A plain `codex` or `claude` typed straight into a pane carries none of that:
it never binds into the registry, so the seat stays recorded exactly as it
was before and nothing new occupies it as far as the swarm is concerned.
`agentihooks quick relaunch <seat> --folder <folder> --adopt`, run from inside
the hand-started session's own pane, binds that live session and pane as the
seat's ready occupant instead; it refuses when the seat is mid-launch, when
another seat already holds that pane, or when the seat's previously recorded
pane still runs a live agent.

## How messages travel

`agentihooks quick send <seat> "<text>"` posts to the room
(`scripts/quick/room.py::post`); `agentihooks quick room` reads and marks read
every line sent to the caller's seat. Two Claude seats other than the master
reach each other with SendMessage instead. The quick tick tells an idle seat
with nothing typed in its pane that lines are waiting for it, but it never
assumes a message landed.

Never trust that a pane message was delivered (operator order, 24 November):
after typing into a seat's pane, read the pane back and confirm the seat
started on the message or queued it. If the text still sits unsent, press
Enter again and recheck. If delivery still cannot be confirmed, report NOT
SENT and send the message through the room instead with
`agentihooks quick send <seat> "<text>"`.

## Unfinished tasks and time limits

Keep `completion/list.md` true: one line per task, in plain words, as an issue
link, or as a Google Doc link with its heading. Add a line when the operator
gives work and take it out when it is finished; an empty list costs nothing.

Every 30 minutes a session other than yours looks whether each task is really
finished, from commits, pull requests, releases and what runs, never from your
word. What is not done or half done reaches you in the room with what is
missing. A task that has not moved by the next round, with nobody on it, is
HELD: you start no other builder until somebody is on it. Hand it to an
engineer with `agentihooks quick send <seat> "<id> <what to do>"`, the id
named, or start a sub agent with expert in its name. The next round ends the
hold once it sees somebody on the task. `agentihooks quick review` runs a round
now.

A time limit the operator types to you is caught and kept by code. The room
tells you at half the time and at the deadline; past it the same refusal
holds. `agentihooks seat limits` lists the open ones, and closes one or drops a
wrong catch. Both survive your handoff: your successor reads the open limits in
its seat brief.

## Troubleshooting

A ledger expert takes one hard mission. Its effort ceiling defaults to high
through `AGENTIHOOKS_EXPERT_EFFORT_MAX`, and `AGENTIHOOKS_EXPERT_AGENT_CAP`
defaults to two lineages per swarm. It ends on accepted proof or its inability
report to the front door. Read `expert status` before starting one.

`agentihooks quick status` prints every seat's registry row, one JSON line
per seat: pane, harness, session name, session id and state. A seat is bound
when its session id is non-empty and its state reads `ready`; `handoff` means
pending, a successor not yet started or not yet bound. Each line also carries
`restart`, the command that starts the seat's successor from any shell, and
`resume`, the command that reopens the seat's last recorded session.

A quick swarm needs no Redis and never asks for one, also where one answers.
A successor takes the place of one seat, so its start checks no agent cap.

An old launcher path copied from shell history or a log almost never still
exists: the launcher script removes itself (`rm -f`) once the agent running
inside it exits, so the path is gone the moment that happens.
`agentihooks gc`, and the swarm's own run folder cleanup, also sweep away any
stale launcher, route, prompt and started-marker file older than 24 hours on
their own, whether or not an agent ever ran in it
(`scripts/herdr_gc.py::clean_run_dir`, `RUN_FILE_AGE_S`).

## Forcing a handoff

Of your own seat: follow the `quick-swarm-handoff` skill — write the Handoff
v2 into the seat's handoff file, record any lesson, tick finished stages, then
run `agentihooks quick handoff`, or `agentihooks quick handoff --reason
recycle` on HANDOFF PREPARATION or CONTEXT RECYCLE — only that reason lets a
real compaction of your own session, after the operator has been quiet,
withdraw this handoff by code and keep you as master. It first checks that
the successor can start. When it cannot, it names the reason, accepts nothing
and this session stays open. Otherwise it ends this session at its next stop
with its pane kept, and the successor opens in the same pane from the
handoff. A seat whose account runs low is told by `QUOTA HANDOFF REQUIRED` to
do the same, plain, with no `--reason`.

While the operator talks to you the handoff is accepted and held: you stay for
300 seconds after his last typed message and until your answer to it is
finished, then it completes itself. Answer him meanwhile. When he wants you to
go on instead, take it back with `agentihooks quick relaunch master --folder
<folder> --adopt`, run by yourself. `quick relaunch master --force` and
`agentihooks quick stop` are refused during that time; run `agentihooks quick
stop --now` when he told you to stop the swarm.

When the start still fails after the session ended, the pane shows the reason,
the command that starts the seat again and the way back to its last session.
The start is tried again after 1, 2, 4 and 8 minutes, then by each hourly
quick tick round.

To give a running seat a new session name, your own too: `agentihooks quick
relaunch <seat> --name <name>`. It ends and starts the seat like a forced
relaunch, so have the seat write its handoff first. Every later start keeps
the name.

Of an engineer's seat: `agentihooks quick relaunch <seat> --folder <folder>
--force`. It ends the engineer's live but unusable agent with its pane kept,
then starts its successor the same way `quick up` did. Only a session in the
seat's own pane is ended; one of the same name in another pane lives on.

Of the master's seat, the same command works, also when its session died
without a handoff: `agentihooks quick relaunch master --folder <folder>
--force`. Run it from any pane or a plain shell on that computer, the seat's
own pane included. It ends a master that still runs, so use it only on one
that is dead or unusable. A dead one is replaced at once; one that runs while
the operator talks to it is kept. The successor opens with the master's seed and the
last handoff the seat holds, which can be older than the session that died. A
seat that reads `launching` is refused while its start can still run. After 15
minutes the start counts as cut off, by a restart of the computer for example,
and the seat is accepted again, by `--adopt` too.

When the seat's pane was closed, the command opens a new one beside a seat that
still has its pane, or in a new tab when none has, and the registry takes it.

## Taking over a seat by hand

Only when the command above cannot start the successor. Open the session in
the seat's pane with its quick variables set (`AGENTIHOOKS_QUICK_SWARM`,
`AGENTIHOOKS_QUICK_SEAT`, `AGENTIHOOKS_QUICK_DIR`), or reopen the last one with
the `resume` command of `agentihooks quick status`. Then have that session do
this, in this order, which is the one the first read hook accepts:

1. Run `agentihooks seat brief`, alone. It prints the culture, the handoff and
   the newest learned notes.
2. Read the learned notes the brief left out, with the command it names.
3. Run `agentihooks quick relaunch <seat> --folder <folder> --adopt`. It
   records this session as the seat's occupant. Until then a seat that reads
   `handoff` ends the session at its next stop.
4. Load the `quick-swarm-master` skill when the seat is the master.
5. As the master, set the Session Root Cron: `agentihooks quick root-cron`
   prints the call. It is one of the first five things of every master.

## Known limits

- The first master must be a Claude session: `quick up` names the swarm after
  its session id, which a Codex session does not have.
- Linux or WSL only. Sessions are found and ended through `/proc`, which macOS
  does not have.
- A GitHub link under Read first in a handoff needs `gh` with a login. Without
  one the handoff is refused; name `seat:<seat>` or None instead.
- Where no account is registered, a seat starts on the ordinary login of its
  agent. Without a cron table `quick up` starts the swarm without the hourly
  round and the checks of tasks and time limits, and says so.
- `agentihooks quick handoff` does not check whether an account has room. A
  successor that finds none is tried again like any other failed start.
- An account counts as registered when `agentihooks balance` lists it. The
  hourly round does not see a token exported by hand elsewhere in `.bashrc`,
  so it can start a seat on the ordinary login there.

## Enforcing the merge request discipline

Every seat's seed and cadence block already carry the rule: pack each
delivery into as few merge or pull requests as possible, one per repository,
up to the changed file cap `AGENTIHOOKS_CODEREVIEW_FILELIMIT` sets each;
never split a delivery. A follow-up goes into
the change already open in that repository, never a new one. An engineer
asks the master through `agentihooks quick send master "<text>"` before
opening any new merge or pull request; the master approves a new one only
when no change is open in that repository, or the open one would pass that cap
once the follow-up lands.
