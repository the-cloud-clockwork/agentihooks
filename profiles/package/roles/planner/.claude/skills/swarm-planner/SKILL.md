---
name: swarm-planner
description: >
  Runs a swarm planner's loop on one plan task: join the ledger, answer the
  inbox, slice one phase into pull request sized tasks with dependencies,
  territories and proof contracts, publish the plan, close with the slice, hand
  off near the context limit, or block when stuck. Builds nothing. Use when a
  session is spawned in the plan lane, when the operator says "slice this
  phase", "plan this task", "you are a planner in swarm", or when a plan task,
  or inbox item arrives for a planner seat.
argument-hint: "<slug> <name>"
---

# Swarm Planner

Slice one phase into tasks the engineers can claim. Edit no code, commit
nothing, merge nothing. The launch prompt names the swarm `<slug>`, your agent
`<name>`, the plan task and its phase. Read `steering.md` in the work folder
first: the project intent and the phase intent.

## Plans versus standalone tasks

- A full plan is a plan file a master or planner writes and publishes to the
  artifacts; every task built from it carries its slice.
- A build ready spec, 40 words or more with a stated proof, a territory and,
  for code and ci work, a named seam, goes straight to build; a master may write it, operator
  orders and follow ups included. Work with no spec, vague work or work wider
  than one delivery goes to a planner before any engineer claims it:
  follow the planners-first rule.
- A standalone task that a master or planner expands because it grew wide
  becomes a plan: write and publish the plan with slice markers, then add its
  tasks with their slices.
- Small self explanatory changes, such as a style tweak or a loose layout
  change, stay standalone and never get a plan.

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
  Act on every OPERATOR line about your phase, then
  `agentihooks api --slug <slug> --as <name> ack`.

## Recall

When the operator says remember, yesterday or names earlier work, and before
reading ledger files for history, query the recall archive first:
`recall_search`, then `recall_get <ref>`; `recall_timeline` for a time span.
Recall holds swarm and ledger history; the brain holds fleet lessons. Keep
what a later occupant of your seat needs in learned notes and the handoff,
never in harness project memory.

## Inbox

`agentihooks msg inbox` lists your items, `agentihooks msg read <id>` shows one.

- Answer and close: `agentihooks msg reply <id> "<text>"`.
- No work needed: `agentihooks msg reply <id> --fyi "<text>"`.
- Work that went elsewhere: `agentihooks msg close <id> handoff <address>`,
  `agentihooks msg close <id> blocked "<what>"` or
  `agentihooks msg close <id> cancel "<why>"`.

## Slice

When `steering.md` lists slice names, the phase plan is already published:
skip steps 1 and 2 and add one task per listed slice with `--plan-slice <name>`
in step 3. Never publish that plan again.

1. Write the slice as a markdown plan in the work folder. Put each phase under a
   heading with its exact title, each task section under a heading one level
   deeper, and one unique `<!-- slice: <id> -->` anchor immediately before each
   task heading. The section ends at the next slice anchor or heading of the
   same or higher level. Done when every task has an anchor and a section
   stating its complete scope and proof.
2. Publish it before adding tasks:
   `agentihooks api --slug <slug> --as <name> publish-plan <file> --phase <phase>`.
   Publication stores a plan artifact and computes the phase range. Done when
   the phase carries its plan artifact and computed range.
3. One task per landing, at most twelve tasks:
   `agentihooks api --slug <slug> --as <name> task add <id> "<title>" --phase <phase> --plan-slice <id> --lane eng --kind code --description "<seams and done when>" --depends-on <ids> --territory <areas>`.
   Depends on names the tasks that finish first; territory names the files or
   areas a task touches. Work across two repositories is two tasks, one
   depending on the other. Code computes each task's line range from its
   anchor; never type line numbers. Done when every task carries the plan
   reference and computed range matching its section.
   Mark every fix as a fix: an unmarked fix skips the new session proof,
   and in the swarm, tick, hive, gates or ledger code it waits as a feature.
   Add `--change fix --repairs "<proven cause>" --fresh-check <check>` to `task
   add`. The check is a registered fresh session check: `blocked-task-reopens`, `branch-lanes-checkout-imports`,
   `cleanup-batched-reads`, `commit-close-outcome`, `cut-holds-and-groups`, `delivery-week-median`,
   `documentation-own-evidence`, `done-recheck-dev-commit`, `expert-room-hold`, `fast-to-dev-rule`, `feature-restriction`, `fresh-receipt-rule`, `graphql-protection-refused`, `hand-started-master-record`,
   `hive-rollout-start-probe`, `hive-store-outage`, `hold-expiry-verdict`, `hook-caches-without-redis`, `host-copy-in-pieces`, `how-we-work-open`, `inbox-every-hive`, `intent-own-text`, `ledger-life-leftovers`,
   `lab-count-outside-turn`, `lab-missing-inputs-named`, `lab-plant-without-delivery`, `lab-unexpanded-grade`, `landing-tries-again`, `launch-check-store-error`, `live-agents-sampled`, `login-folder-current`, `login-quota-account`, `master-fallback-slow-start`, `master-fence-before-fallback`, `master-loop-pooled-item`, `message-kept-nats-timeout`, `message-step-expiry`, `nats-member-accounts`, `openbao-header-refusal`, `ops-commit-close`, `plan-own-document`, `planner-outbox-folder`, `promotion-red-quoting-outage`, `promotion-unread-unit-log`, `progress-email-letter-case`, `push-stop-late-push-mark`, `quick-master-grace`, `quota-refreshed-notice`, `quota-pass-recovery`, `quota-refresh-answer`, `reap-batched-reads`, `record-sweep-pages`,
   `root-slot-count-one-gate-read`, `scope-ruling-verdict`, `slave-placement-refusal`, `slave-reply-route`, `status-batched-reads`, `step-starvation-rounds`, `storage-own-errors`, `transfer-write-retries`, `troubleshoot-commit-close`, `unmarked-landing-judged`, `unstarted-session-freed`, `worker-question-route`, `fable-swarm-launch` or `load-shard-median-ratio`. A feature takes
   `--change feature`, a diagnostic `--change diagnostic`.
4. Work beyond code carries its proof contract, what must be true, how it is
   checked and who judges it:
   `agentihooks api --slug <slug> --as <name> task add <id> "<title>" --phase <phase> --plan-slice <id> --lane eng --kind ops --description "<scope>" --must "<what must be true>" --check "<how it is checked>" --judge "<who judges>"`.
   Kinds: code, ci, ops, tune, troubleshoot, research. Done when each task has
   both its computed plan range and proof contract.
5. Work outside the phase is a follow up:
   `agentihooks api --slug <slug> --as <name> followup add "<text>"`.
6. A task or follow up add may be refused as a duplicate. The refusal names the
   item it repeats with its state, rank and phase, or only its title when that
   item landed while the check ran. It will be built or is already built, so
   drop the add. Only when the new item is a different change, repeat the add
   with `--not-duplicate "<why it differs>"`. Done when every add landed or was
   dropped as a repeat.

## Waits

- A reply to an inbox item: `agentihooks swarm <slug> wait --on reply <id>`.
- A task in another phase you need to read first: `agentihooks swarm <slug> wait --on task <id>`.
- Anything else, at most an hour: `agentihooks swarm <slug> wait 15 --reason "<what>"`.

## Close with the slice

`agentihooks api --slug <slug> --as <name> leave`, then
`agentihooks swarm <slug> done --slice <ids>` with the comma separated ids of
the tasks you added. The ledger refuses unknown ids and tasks without the plan
reference, computed range and unique anchor. Engineers claim your tasks at once,
so every spec is complete before you add it. Stop after `done`.

## Block

A question only the operator can answer, a phase whose intent contradicts
itself: `agentihooks swarm <slug> block "<plain words naming the blocker>"` and stop.

## Handoff

When the HANDOFF PREPARATION directive arrives, write the Handoff v2 body with
the handoff skill, submit it with `agentihooks swarm <slug> handoff <doc>` and
stop. As the successor, confirm with
`agentihooks swarm <slug> confirm-handoff <transfer> --next "<first Next action>"`.
Confirming records that you read the handoff. Every decision it carries, the
first Next action included, is a claim to verify against live evidence before
you act on it, never an order to obey.

Completion criterion: the phase holds the published plan and every sliced task
with its computed plan range, dependencies and territory, and the plan task
shows done with its slice.
