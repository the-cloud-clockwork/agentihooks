---
title: Documentation Agents
parent: Getting Started
nav_order: 11
---
# Documentation Agents

The `documentation` package role documents delivered features and changes to
code or business logic. It uses the engineering lane and follows the project's
documentation source, audience and navigation. Its base toolset mounts the task
Playwright browser. A bundle profile or selected overlay can add capabilities.

## Start documentation work

Assign the role to a task in an existing swarm:

```bash
agentihooks api --slug example task add - "Document retry behavior" \
  --profile documentation \
  --description "Explain the delivered retry setting, examples and failure handling"
```

Use an existing task identifier to change its profile instead of adding another
task. A documentation agent works in a worktree, writes complete documentation,
updates navigation and verifies the project's documentation checks. It delivers
the change through the repository's normal review and pull request workflow.

The role's default `create-simple-docs` skill detects an existing documentation
source before creating anything. It extends established pages and conventions.
With no existing source or override, it uses `docs/`, numbered domain pages and
a master index. The skill belongs exclusively to this role's kit; engineer and
planner profiles do not receive it by default.

## Customize the role in a bundle

A bundle's documentation profile extends the package role:

```yaml
name: documentation
extends: [package:documentation]
description: Writes the team's public handbook
```

Its persona can specify an audience, a handbook destination or a documentation
build. A role-specific skill named `create-simple-docs` replaces the package
default. Keep that customization in the documentation profile rather than the
bundle's global kit. The package role says `disclosure: on`, so this profile
starts compiled and reads the skill on demand; `disclosure: off` in it keeps the
whole text and the listed skills at the start.

An overlay can instead declare `wears: [documentation]` and be selected through
the existing [swarm overlay controls](overlays.md). Bundle instructions decide
the destination and format; the default skill follows them.

## Session completion classifier

Every harness uses the shared SessionEnd handler. SessionStart records a Git
baseline; SessionEnd gathers delivered change evidence and uses the named
`documentation-needed` classifier. Its questions are:

| Decision | Meaning |
| --- | --- |
| Documentation needed | The delivered feature or logic change needs an explanation for its users, operators or maintainers. |
| Already covered | Existing documentation sufficiently explains the new behavior and its configuration. |
| Change size | The impact is none, small, medium or large. |

Evidence includes bounded delivered changes, source task requirements, discovered
documentation sources and case-insensitive regex matches for changed terms.
Documentation mentions are retrieval evidence, rather than proof of adequate
coverage. Credential files and linked documentation files are excluded, and
text is redacted before it reaches the classifier.

The default affirmative threshold is 0.7 and the negative threshold is 0.3.
Documentation is queued when the change needs documentation, existing coverage
is insufficient and the size decision is confident. Uncertain decisions remain
pending. Unchanged standalone sessions record a negative verdict without a model
call. Classifier child sessions do not create documentation work.

## Queued work and retries

In a swarm, classification runs through the detached hook worker. The new task
stays on the closing agent's own ledger, uses `profile: documentation`, retains
its source requirements and documentation evidence, and depends on the source
task. Queueing happens immediately with the source dependency, including when the
closing agent leaves CI and merge completion to the controller. Repeated
completion events use a stable documentation task identifier.

The task is added at rank low. At delegate and full autonomy, the claim queue
places a low rank the swarm set behind every other band and outside the chain
guard, so a free seat takes any claimable urgent, high or normal task first.
Below delegate the rank order alone does this. The dispatcher never proposes
such a task for a higher rank or puts it at the head of the queue. An open
documentation follow-up with no rank, such as one generated before tasks carried
rank low, sorts as low too. The task depends on its source task when that id
is a task on the ledger.

Classifier or ledger failures retain a pending request. Documentation tasks do
not queue more documentation tasks. Session teardown continues while the
background worker performs this work.

Standalone sessions create no ledger, swarm or documentation task. They record
the verdict in the session log. When documentation is needed, the detached
worker stores a notice for the repository. The next session starting in that
repository receives one short line naming the change and how to start a
documentation agent; the notice is then marked shown.

The classifier follows the existing definition precedence: package defaults,
bundle classifier definition, then runtime classifier definition. Use the
standard classifier override mechanism to adjust its prompts or thresholds.

## Pending request retries

A request stays `pending` when the classifier cannot decide, or when evidence
collection, the classifier or the ledger raises an error. Each request carries
its own retry schedule, so it is retried even when no other session of its swarm
ever ends.

Every pass of the host swarm tick starts a detached `documentation-retry` worker when the
`~/.agentihooks/documentation/` folder exists. The worker takes the
non-blocking `retry.lock` in that folder; a pass that finds the lock held skips
its turn. It processes every pending request whose `retry_at` time had passed
when the worker started, from every swarm and from standalone sessions, oldest
write first. It starts no further request once 90 seconds have passed since it
started; requests left over wait for the next pass. A request already running at
that point runs on until the worker's 180 second timeout. A request started
near the 90 second mark can still reach that timeout, for example when every
classifier backend times out and the command line fallback runs. When the
timeout kills a request mid call, the request stays `pending` with the attempt
already counted, so a later pass retries it.

Each attempt is counted and schedules the next one before the classifier runs:

| Attempt | Run by | Next retry due after |
| --- | --- | --- |
| 1 | The session's own SessionEnd worker | 5 minutes |
| 2 | Retry worker, or a SessionEnd worker of the same swarm | 15 minutes |
| 3 | Retry worker, or a SessionEnd worker of the same swarm | 30 minutes |
| 4 | Retry worker, or a SessionEnd worker of the same swarm | 60 minutes |
| 5 | Retry worker, or a SessionEnd worker of the same swarm | 120 minutes |

SessionEnd marks the request `pending` with a `retry_at` 180 seconds ahead, the
SessionEnd worker's timeout, so the timer leaves the first attempt to that
worker. That worker also retries up to three other due requests of the same
swarm. A SessionEnd that finds its request already `pending` dispatches nothing
and leaves it to the timer.

The first retry due after the fifth attempt's delay ends the request without
another classifier call. Its status becomes `abandoned` and its `outcome` names
the bound and the last failure:

```text
gave up after 5 attempts: classifier undecided
gave up after 5 attempts: RuntimeError
gave up after 5 attempts: unknown
```

`classifier undecided` means neither the yes nor the no rule reached its
threshold; an exception class name means the worker raised it; `unknown` means
no reason was recorded. The hook log records `documentation request abandoned`
with the outcome and session. An abandoned request is never retried or
dispatched again.

A successful retry finishes the request as `queued`, with exactly one
documentation task added, or `complete` when no documentation is needed. A
standalone request that needs documentation ends `complete` with a repository
notice. The stable documentation task identifier keeps a repeated retry from
adding a second task.

Request records live in `~/.agentihooks/documentation/`, one JSON file per
session named by the SHA-256 of the session id. List requests still pending
with their attempt count, due time and last reason:

```bash
jq -r 'select(.status == "pending")
  | [.swarm, .attempts // 0, (.retry_at // 0 | floor | todate), .reason // "-"] | @tsv' \
  ~/.agentihooks/documentation/*.json
```

Pending requests normally wait up to two hours between attempts. Count those
whose retry is more than one hour overdue; a record without `retry_at`, written
before timed retries, counts as overdue:

```bash
jq -r 'select(.status == "pending" and (.retry_at // 0) < now - 3600) | .session' \
  ~/.agentihooks/documentation/*.json | wc -l
```

List abandoned requests with their outcome:

```bash
jq -r 'select(.status == "abandoned") | [.swarm, .outcome] | @tsv' \
  ~/.agentihooks/documentation/*.json
```

## Sessions that file no documentation task

A swarm session's source task comes from `AGENTIHOOKS_SWARM_TASK`. When that
value names no task on the ledger, such as the `master` seat or a task removed
since the session started, the request completes with the verdict
`no ledger task` and size `none`. No classifier call runs and no task add
reaches the ledger, so the ledger raises no refused-add sync alert. A bound
session with an empty `AGENTIHOOKS_SWARM_TASK` still classifies its changes and
queues a task with no dependency.

## Delivered change evidence

Where the change evidence comes from depends on whether the session has a source
task on the ledger.

| Session | Change evidence |
| --- | --- |
| Bound to a source task that closed with `agentihooks swarm <slug> done --commit <link>` | The diff of each recorded commit, read with `gh api repos/<owner>/<repo>/commits/<sha>`, even when the record still holds an earlier pull request |
| Bound to a source task that records a pull request and no such commit | The diff of that pull request, read with `gh pr diff <pr_url> --color never` |
| Bound to a source task that records neither | None: no changed files and no diff |
| No source task, such as a standalone session or an empty `AGENTIHOOKS_SWARM_TASK` | The local git range described under [Local git evidence](#local-git-evidence) |

### Commit and pull request evidence

A source task's documentation task carries only the diff of the commits or the
pull request recorded on that task. A commit counts when the
task's `pr_url`, or the evidence of a code, ci, ops or tune task, holds nothing but
full GitHub commit links. Beside other text, a commit counts only when it is the
task's own by the rule of `swarm done`: `dev` contains it and its message names the
task or its issue. Any other commit the text mentions does not count, and neither does
one in the evidence of a task of another kind. A split task has no commit of its own,
so its pull request counts. The checkout's history after the session started plays
no part, so merges that reached `dev` from other tasks, or a primary checkout
used after the task worktree was removed, never add their changes to it.

The diff is split into one section per file. Each file passes the
same filter as local evidence: code and documentation file types only, with
credential files dropped. The first 80 kept files form the attached diff, which
is redacted and capped at 24,000 characters like local evidence. Documentation
matches are searched for terms from that diff.

The queued task description names the pull request or the commit on its second line:

```text
Document the delivered behavior of Add retry policy.
Source task: t1. Delivered pull request: https://github.com/example/repo/pull/7.
```

```text
Source task: t2. Delivered commit: https://github.com/example/repo/commit/<sha>.
```

When the source task records neither, the classifier still runs on the
source task's requirements. Documentation matches are searched for terms from
its description, or its title when it has none. If a documentation task is
queued, its description says why no diff follows and its delivered change
evidence is empty:

```text
Source task: t1. Delivered pull request: none recorded on the source task, so no delivered diff is attached.
```

Record the pull request on the source task before it closes, or close it with
the commit it landed on `dev`, so its documentation task carries the delivered
diff:

```bash
agentihooks swarm <slug> pr https://github.com/<owner>/<repo>/pull/<number>
agentihooks swarm <slug> done --commit https://github.com/<owner>/<repo>/commit/<sha>
```

The `gh` call runs as the hook worker's user with a 60 second timeout. When it
fails or times out, the request stays pending with the error name, such as
`CalledProcessError` or `TimeoutExpired`, and later session completions in the
same swarm retry it. The same holds, with the error name `SwarmError`, when GitHub
does not answer whether a commit beside text is the task's own.

### Local git evidence

A session with no source task uses the local git range. Change evidence is the
diff from an evidence base to the head, the checkout's HEAD. The checkout is the
session's worktree, or the primary repository checkout when that worktree no
longer exists. The evidence base starts at the merge base of
the SessionStart baseline and the head, then moves past `origin/dev` commits
that reached the checkout by a pull or fast forward. The first matching row
applies:

| Condition at SessionEnd | Evidence base |
| --- | --- |
| No `origin/dev` ref in the repository | SessionStart baseline |
| The merge base of `origin/dev` and head is the baseline or one of its ancestors | SessionStart baseline |
| `origin/dev` commits after the baseline were pulled or fast forwarded in, and none has a `commit` entry in the checkout's HEAD reflog | Merge base of `origin/dev` and head |
| `origin/dev` commits after the baseline include one with a `commit` entry in the checkout's HEAD reflog | SessionStart baseline |
| Neither the baseline nor the merge base of `origin/dev` and head is an ancestor of the other, for example after merging newer `origin/dev` into a branch | Merge base of `origin/dev` and head |

A reflog entry counts when its subject starts with `commit`, which covers
`commit`, `commit (amend)` and `commit (merge)`. The reflog decides only the
base; once the baseline is kept, the whole diff from it is counted, pulled
commits included. Commits on the head that are not on `origin/dev` always count.

A session with no source task and no changed code or documentation files left
after this records the `no changes` verdict without a model call.

## Troubleshooting

| Symptom | Cause and check |
| --- | --- |
| A documentation task says `none recorded on the source task, so no delivered diff is attached` | The source task held no `pr_url` when the request was processed. Check with `agentihooks ledger --slug <slug> get tasks/<source task>`. Record the pull request with `agentihooks swarm <slug> pr <url>` or `swarm <slug> done --pr <url>`. A task already queued keeps its description, because a repeated completion finds the existing documentation task and adds nothing. |
| A documentation task's diff shows files its source task never touched | Compare the files in the description with `gh pr diff <pr_url> --name-only` for the pull request named on its second line. They match for any task queued since pull request evidence shipped. If the source task records the wrong pull request, correct `pr_url` on the source task. |
| A request stays pending with error `CalledProcessError` or `TimeoutExpired` | `gh pr diff` failed or exceeded 60 seconds for the source task's pull request. Run `gh pr diff <pr_url> --color never` as the same user to see the cause, such as missing `gh` authentication or an unreachable host. Later session completions in the swarm retry the request. |
| A master or seat session left no documentation task | Expected when `AGENTIHOOKS_SWARM_TASK` is set to an id the ledger does not hold. Its request record under `~/.agentihooks/documentation/`, named by the SHA-256 of the session id, has status `complete` and verdict source `no ledger task`. With an empty value the session is classified and can queue a task with no dependency. |
| A session that only pulled `dev` reported no changes | Expected. No pulled `origin/dev` commit has a `commit` entry in the checkout's HEAD reflog, so the evidence base moved to the merge base with `origin/dev`. |
| Delivered commits were missed | The commits were created outside this checkout, for example in another worktree, so this checkout's reflog holds no `commit` entry for them. Document the change from its own task. |
| A request stays `pending` past its `retry_at` | No host swarm tick runs on this machine, or a retry pass holds `retry.lock`. A pass runs only while no earlier pass holds the lock, and it stops starting requests 90 seconds in, so a large backlog drains over several passes. Count the requests more than one hour overdue with the command under Pending request retries; the count falls with each tick while the timer runs. |
| A request ended `abandoned` | Five attempts failed. Its `outcome` names the last reason; document the change from its source task by hand if it still needs documentation. |
| A session that committed to `dev` and also pulled reports pulled changes | Expected. One of its commits is on `origin/dev`, so the baseline is kept and the full diff from it is counted. |
