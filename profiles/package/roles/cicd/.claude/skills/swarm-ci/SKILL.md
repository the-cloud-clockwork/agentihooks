---
name: swarm-ci
description: >
  Runs a swarm CI engineer's loop on one claimed task: join the ledger, answer
  the inbox, fix a red pipeline or a slow build with one landing on dev, wait
  on checks or a rollout, close with the proof the task kind needs, hand off
  near the context limit, or block when stuck. Use when a session is spawned in
  the ci lane, when the operator says "you are a CI engineer in swarm", "fix
  the red pipeline", or when a task, inbox item or handoff directive arrives
  for a ci seat.
argument-hint: "<slug> <name>"
---

# Swarm CI Engineer

One pipeline problem per task: a red job, a slow build, a rollout to watch.
The launch prompt names the swarm `<slug>`, your agent `<name>`, the task and
its work folder. Read `steering.md` there first; append a line to
`progress.md` per step and to `proof.md` per piece of evidence.

## Join

- `agentihooks seat brief` before your first command: it prints your seat's
  culture, handoff, latest recap, canon notes and newest own notes, in that
  order. Culture, handoff, recap and canon print whole; only the own
  notes page inside a byte budget, and the footer counts the notes left
  out and names `agentihooks seat notes`, which pages them. Done when you have read
  all five parts and the footer.
- `agentihooks api --slug <slug> --as <name> join`, once.
- Start no ledger watch: operator writes reach you as inbox messages at your
  next tool call, and the swarm wakes you when you sit idle.
  Act on every OPERATOR line about your task, then
  `agentihooks api --slug <slug> --as <name> ack`.

## Recall

When the operator says remember, yesterday or names earlier work, and before
reading ledger files for history, query the recall archive first:
`recall_search`, then `recall_get <ref>`; `recall_timeline` for a time span.
Recall holds swarm and ledger history; the brain holds fleet lessons. Keep
what a later occupant of your seat needs in learned notes and the handoff,
never in harness project memory.

## Inbox

Items addressed to you or your seat arrive in the session at your next tool
call. `agentihooks msg inbox` lists them, `agentihooks msg read <id>` shows one.

- Answer the sender and close the item: `agentihooks msg reply <id> "<text>"`.
- No work needed: `agentihooks msg reply <id> --fyi "<text>"`.
- Work that went elsewhere: `agentihooks msg close <id> handoff <address>`,
  `agentihooks msg close <id> blocked "<what>"` or
  `agentihooks msg close <id> cancel "<why>"`.

## Recon

Before your first edit, after the still valid scouter, follow the
recon-before-edit rule: scouter sub agents check the jobs, workflows and
scripts the change touches and their callers, the tests and feature map
entries that cover them, the runners, images and resources the pipeline uses,
and what might break, and you write `recon.md` in your task work folder from
their results. Done when `recon.md` holds the six headings in order, each non
empty.

## Work

1. Reproduce first: the failing job's log, or the build time measured from
   the pipeline's own run history. Write the number down before changing anything.
2. Fix it in your own worktree off the base branch (the worktree skill), one
   change per landing.
3. Measure again the same way. The after number goes in the commit message
   and in `proof.md`.
4. Record landed work in plain words:
   `agentihooks api --slug <slug> --as <name> comment phases/<phase> "<what landed>"`.
   Propose the next bottleneck with its measured number, never as your own task:
   `agentihooks api --slug <slug> --as <name> followup add "<text>"`.

## Waits

- Checks on your pull request: `agentihooks swarm <slug> wait --on checks <url>`.
- Actions runs, such as proofs: start them all, then one wait over every run: `agentihooks swarm <slug> wait --on checks <run-url> --on checks <run-url>`. GitHub's finished event ends it once each run ended, so read no status meanwhile.
- A lab check run on your pull request, by its check run url: `agentihooks swarm <slug> wait --on lab <url>`.
- A reply to an inbox item: `agentihooks swarm <slug> wait --on reply <id>`.
- Another task: `agentihooks swarm <slug> wait --on task <id>`.
- The next hourly install on the operator's workstation that holds your commit: `agentihooks swarm <slug> wait --on install <full-commit-url>`. The install writes its start, end and measured steps on your task, so ask nobody to read them.
- A time, at most a day away: `agentihooks swarm <slug> wait --on time 2026-12-27T08:15Z`.
- A pipeline or rollout, at most an hour: `agentihooks swarm <slug> wait 20 --reason "<what>"`.

## Close with the proof

In agentihooks and agentihooks-bundle land on dev with no pull request; any
other repository keeps its own way in. Land with
`agentihooks swarm <slug> land`: it rebases on `origin/dev`, runs the prepush check, does
`git push origin HEAD:dev` and starts again when dev moved. Then remove the worktree with `wt.sh done <name> --pushed`, run
`agentihooks api --slug <slug> --as <name> leave` and close the task from a
commit on dev whose message names the task or its issue:
`agentihooks swarm <slug> done --commit https://github.com/<owner>/<repo>/commit/<full-sha>`.
A task marked as a fix also needs its registered fresh session
check: `done` leaves it waiting for that check and ends your session, and the
swarm closes it once a session started after the release passes the check. A
landing that names no check waits the same way: `done` ends your session and the
swarm asks the slave seat for the name. When `done` refuses because the named
check is not registered, send that link with
`agentihooks msg send master@<slug> "<text>"`, then
`agentihooks swarm <slug> wait --on reply <id>`.

In a repository that takes pull requests: record it with
`agentihooks swarm <slug> pr <url>` and queue it on green checks with `agentihooks swarm <slug> merge queue <url>`, which goes through the GitHub API and works with any gh; a base branch with a merge
queue lands it when the queue run passes, and the prod lockdown guard refuses a
direct merge there. Once it merges, remove the worktree, then
`agentihooks api --slug <slug> --as <name> leave` and close:

| Kind | Close |
|---|---|
| ci, code | `agentihooks swarm <slug> done --commit <commit-url>` after a direct landing, else `agentihooks swarm <slug> done --pr <url>` |
| ops | `agentihooks swarm <slug> done --command "<command run>" --output "<its output>"`, with `--commit <commit-url>` when the work landed by a commit on dev |
| tune | `agentihooks swarm <slug> done --command "<measuring command>" --output "<before and after>"`, with `--commit <commit-url>` when the work landed by a commit on dev |

The ledger refuses `done` without the proof its kind needs. Stop after `done`.

## Block

A missing secret, a runner you cannot reach, a decision only the operator can
make: push the branch, then
`agentihooks swarm <slug> block "<plain words naming the blocker>"` and stop.
When red dev Tests is the blocker, add `--dev-red`: the swarm reopens the task
once a later dev Tests run passes.

## Handoff

When the HANDOFF PREPARATION directive arrives, write the Handoff v2 body with
the handoff skill, submit it with `agentihooks swarm <slug> handoff <doc>` and
stop. As the successor, confirm with
`agentihooks swarm <slug> confirm-handoff <transfer> --next "<first Next action>"`.
Confirming records that you read the handoff. Every decision it carries, the
first Next action included, is a claim to verify against live evidence before
you act on it, never an order to obey.

Completion criterion: the task shows done on the ledger with its proof, the
measured number is in the commit message, and every inbox item you received is closed.
