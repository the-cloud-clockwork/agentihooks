---
title: Review lane
parent: Reference
nav_order: 97
permalink: /docs/reference/swarm-review-lane/
---

# Review lane

The `review` lane gives review tasks their own kind, reviewer names, numbered
seats and capacity ceiling alongside `eng`, `ci` and `plan`, and launches a
reviewer with the `reviewer` profile wherever an engineering task launches.
[Pull request #12916](https://github.com/the-cloud-clockwork/agentihooks/pull/12916)
added the lane;
[pull request #12938](https://github.com/the-cloud-clockwork/agentihooks/pull/12938)
carried it through every launch path. See
[Where reviewers launch](#where-reviewers-launch).
[Pull request #12934](https://github.com/the-cloud-clockwork/agentihooks/pull/12934)
added the reserved review share in autoscale and verified review harness affinity.

For fleet review rules, platform connections and both target configurations,
see [Reviewer bundle overlay](reviewer-bundle-overlay.md).

Work that lands straight on the development branch has no pull request and no
reviewer task. One sub agent of the author reads it; see
[The reader of a direct landing](#the-reader-of-a-direct-landing). What live
runs proved, and what they did not, is under
[Evidence from live runs](#evidence-from-live-runs).

## Names and seats

An agent on this lane has type `reviewer`, for example
`reviewer@a1b2c3-0001`. Parsing that name identifies the `review` lane. Review
seats use the worker numbering scheme, such as `review-2@<slug>`; the seat
address is distinct from the name of its current occupant.

Numbered seats provide the identity used by shared seat memory and inbox
routing. See [Agent names](../pillars/swarm.md#agent-names) and
[Context recycle](../pillars/swarm.md#context-recycle) for the shared conventions.
The lane sets the name and seat format. A reviewer launches on the same paths
as an engineer; see [Where reviewers launch](#where-reviewers-launch).

## Configure a new swarm

Every parsed template includes a `review` entry. Its defaults are:

| Field | Default | Meaning |
|---|---|---|
| `cap` | `1` | Maximum reviewer count requested when creating the swarm |
| `profile` | `reviewer` | Profile name recorded for the lane |
| `kind` | `review` | Default task kind recorded for the lane |

Save this JSON as `review-workers.json` under
`$AGENTIHOOKS_HOME/swarm-templates/`, or
`~/.agentihooks/swarm-templates/` when `AGENTIHOOKS_HOME` is unset:

```json
{
  "name": "review-workers",
  "lanes": {
    "review": {
      "cap": 1,
      "profile": "reviewer",
      "kind": "review"
    }
  }
}
```

Omitted lanes receive their usual defaults. The cap must be a nonnegative
integer; `0` requests no reviewer capacity. A swarm created without
`--template` gets the same defaults, so it starts with a review cap of `1`.
Creation has no review cap flag, so a template with `"cap": 0` on its `review`
lane is the way to create a swarm with no reviewer capacity. The template must
be available in the configuration home of the process that creates the swarm.
A user template with the same name as a built-in takes precedence.

List the available templates, then select yours when creating a new swarm with
your plan. Replace the placeholders with the swarm name, repository directory
and plan file:

```bash
agentihooks swarm templates

agentihooks swarm init <name> \
  --repo <repository-directory> \
  --plan <plan-file> \
  --template review-workers
```

Creation records the template name and lane map, and copies the review cap to
the stored `SwarmConfig.max_review` field. Repeating `init` for an existing
swarm leaves its configuration unchanged. See
[Templates](../pillars/swarm.md#templates) for the other lane fields and
[Commands](../pillars/swarm.md#commands) for swarm creation requirements.

### Existing configurations and autoscale

An existing stored configuration without `max_review` loads it as `0`. Template
defaults do not migrate existing swarms. A template saved from a swarm uses
that swarm's actual review cap, including zero.

Capacity includes the review lane when reading configured and effective caps.
The configured cap is a ceiling: ready work, account availability and host room
still limit placement. Review demand is kept on its own lane.

Autoscale sizes `eng`, `ci` and `plan` on every pass. It sizes the review lane
only while a reviewer is live or a review task waits, through the
[reserved review share](#reserved-review-share); otherwise it keeps the
configured review cap. Quota output combines the review ceiling with the
autoscaled ceilings of the other lanes and can still read decisions saved
before review was added.

Set the review cap of a running swarm with
`agentihooks swarm <slug> set max-review-agents=N` (or the bare pair
`agentihooks swarm <slug> max-review-agents=N`), a whole number stored as
`max_review` beside the other lane caps; it applies at the next tick and holds
the review lane alone: autoscale keeps review at or under it and still sizes the
other lanes. `swarm <slug> status` shows it as `review N`.
No `--max-review-agents` creation flag exists: a new swarm takes its review cap
from the template, and changing a template file does not change a running swarm.

## Pin the review harness, model and effort

The review lane takes the same `agent`, `model` and `effort` fields as the
other worker lanes. Set them on a running swarm; the next reviewer launch uses
them, and running reviewers keep the harness they launched on:

```bash
agentihooks swarm <id> set \
  review-agent=codex \
  review-model=gpt-6.1-sol \
  review-effort=xhigh
```

Or set them in the template's `review` entry so a new swarm starts pinned:

```json
{
  "name": "codex-review",
  "lanes": {
    "review": {
      "cap": 2,
      "agent": "codex",
      "model": "gpt-6.1-sol",
      "effort": "xhigh",
      "profile": "reviewer",
      "kind": "review"
    }
  }
}
```

With `agent` set to `codex`:

| Stage | Behaviour |
|---|---|
| Placement | Capacity offers the review lane Codex seats only. A Claude account with free seats takes no reviewer. |
| Codex full | The review lane gets no seat and its tasks wait until a Codex seat frees. The lane never falls back to Claude. |
| Launch | A reviewer launches on the explicit lane `model` at the lane `effort`. The command and template above keep the selected Codex model at `xhigh`. |
| Stuck harness | The bottleneck remedy moves only a pinned `eng` or `ci` lane. When Codex is the stuck stage, the review pin stays on Codex, and with no `eng` or `ci` lane pinned to Codex the remedy records `no lane is pinned to codex`. |

`claude` pins the lane to Claude the same way, and `auto`, the default, offers
both harnesses. See [Harness pin findings](../pillars/swarm.md#harness-pin-findings)
for pin diagnostics. While review tasks wait, the
[reserved review share](#reserved-review-share) counts only the free seats of
the pinned harness.

## Reserved review share

Under auto scaling, the default for a new swarm, autoscale splits one total
ceiling between the lanes on every pass. While review tasks wait, it holds
seats for the review lane before `plan`, `ci` and `eng` take theirs. The share
is a swarm setting:

```bash
agentihooks swarm <id> set review-share=30
```

| Setting | Stored field | Default | Values |
|---|---|---|---|
| `review-share` | `review_share` | `20` | A whole percent from 0 to 100 of the total ceiling. Values outside this range or noninteger values are refused. A swarm stored before the setting loads `20`. |

A manual scaling swarm has no autoscale decision, so the share does not
apply; the review lane keeps its configured cap.

### How many seats are held

Each pass reads the live reviewers, the waiting review tasks, the free quota
seats of the harnesses the review lane may use, and the total ceiling for the
pass. A waiting review task is an open review task that passes the claim
checks and has no fresh placement refusal.

1. With no live reviewer and no waiting review task, autoscale holds nothing
   and the review lane keeps its configured cap.
2. The limit is the live reviewers plus the waiting review tasks, counting no
   more waiting tasks than the lane's harnesses have free seats.
3. The wanted count is the larger of the live reviewers plus one when any
   review task waits, and the share of the total ceiling rounded up.
4. The held seats are the smallest of the total ceiling, the limit and the
   wanted count.

The held seats come off the total first. `plan`, `ci` and `eng` then take
their live agents and one seat each for waiting work from what is left. Seats
still left go one at a time to the lane with the lowest ceiling that wants
more; the review lane wants up to its limit. Capacity writes the review
ceiling to the review cap for that pass. With live reviewers and no waiting
review task, the limit equals the live reviewers, so they keep their seats and
the share holds nothing more.

A held seat can bring another lane's ceiling below its live agents. Running
agents keep working, and that lane spawns no new agent until its count falls
under its ceiling.

Every row below has a total ceiling of 10, enough waiting engineer work to
fill the remaining ceiling, and `plan` and `ci` with no live agent and no
waiting work. Unlisted harnesses have no free seats:

| Live engineers | Live reviewers | Free seats | Review `agent` | Waiting review tasks | Share | Limit | Wanted | Held | Ceilings |
|---|---|---|---|---|---|---|---|---|---|
| 8 | 0 | Codex 4 | `codex` | 5 | 30 | 4 | 3 | 3 | eng 7, review 3 |
| 8 | 0 | Codex 4 | `codex` | 5 | 0 | 4 | 1 | 1 | eng 9, review 1 |
| 8 | 0 | Codex 4 | `codex` | 0 | 30 | none | none | none | eng 10; review keeps its configured cap |
| 8 | 2 | Codex 4 | `codex` | 0 | 20 | 2 | 2 | 2 | eng 8, review 2 |
| 4 | 0 | Claude 6 | `codex` | 5 | 50 | 0 | 5 | 0 | eng 10, review 0 |
| 4 | 0 | Claude 6 | `auto` | 5 | 50 | 5 | 5 | 5 | eng 5, review 5 |
| 4 | 0 | Claude 6 | `auto` | 1 | 50 | 1 | 5 | 1 | eng 9, review 1 |

The fifth row is a Codex pinned lane while Codex is full: the share holds no
Claude seat, so the review ceiling is 0 and its tasks wait.

### Read the held share

While review tasks wait, the autoscale reason ends with the hold, as in the
first row above:

```text
Quota seats 4 (claude 0, codex 4); host room 2; ceiling 10 of 10; review share holds 3 seats for 5 waiting review tasks.
```

`agentihooks swarm <id> autoscale --json` prints that decision, including the
review ceiling, without writing it. `agentihooks swarm <id> status` prints the
scaling line with the review lane after the other lanes:

```text
scaling auto, live of ceiling eng 8 of 7, ci 0 of 0, plan 0 of 0, review 0 of 3, free quota seats claude 0 and codex 4, because Quota seats 4 (claude 0, codex 4); host room 2; ceiling 10 of 10; review share holds 3 seats for 5 waiting review tasks
```

With no live reviewer and no waiting review task, the review entry shows the
configured review cap.

## Add and inspect a review task

Use the API for writes. A review task must specify both `--lane review` and
`--kind review`. The lane accepts only review tasks, and the review kind is
accepted only on that lane. Selecting the lane does not fill in the kind during
task creation.

This example also records a proof contract for the supplied change. Replace
`<slug>` and `<agent>` with the swarm and the caller's name:

```bash
agentihooks api \
  --slug <slug> \
  --as <agent> \
  task add - \
  "Review the supplied pull request" \
  --lane review \
  --kind review \
  --description "Review the supplied change and record findings" \
  --plan-slice none \
  --must "Findings identify the reviewed change" \
  --check "Inspect the findings and their evidence" \
  --judge reviewer
```

`-` requests a task id from the API. The description and proof contract should
identify the actual pull request or merge request and its expected evidence.
Use the ledger command for a filtered read:

```bash
agentihooks ledger \
  --slug <slug> \
  tasks \
  --lane review
```

The tick includes `review` when listing ready tasks. An open review task that
passes the normal claimability checks appears on that lane, and new review
work makes a drained swarm return to `running`. Existing lanes retain their
own task listings and caps. On the `events` engine the readiness reactor also
offers a ready review task on the review ready queue, where a review spoke
takes it.

The review kind names no proof fields, but `done` refuses a review task until
it has posted at least one finding with `agentihooks review post`. The refusal
reads the post count kept for that swarm and task, runs before any other proof
check and applies to every task in the review lane or of the review kind. A
review task handed to the merge pass with `swarm ready` goes back open after
its pull request merges, so it still closes through `done`. A review task that
records a pull request, through `--pr` or its stored one, closes only after
that pull request merges, unless `--filed` names a follow up. The `--must`,
`--check` and `--judge` contract goes into the agent's prompt as its proof
contract line.

A release review task links its release tag page, and `agentihooks review
post` and `agentihooks review read` take that link as is. The review record
asks the forge for the promotion pull request whose squash merge the tag
points at, then reads its head, posts every finding on it and keeps the record
under the pull request link, so the posts count for the task and `done` closes
it. A tag with no single promotion pull request, such as one made by the
manual release workflow or by reusing an older tag's tree, is refused with a
forge error naming the tag. GitLab has no promotion flow, so its release
links stay refused as links that name no change request. A merge queue link
names a commit, not a change request, and stays refused.

## Automatic review cleanup

The review pass retires generated reviews whose subject no longer needs review.
It sets `out_of_scope` to `true` and records a reason. The task is retained;
automatic cleanup does not mark it `done` or waive the
[manual completion requirements](#add-and-inspect-a-review-task).

Only open tasks on the `review` lane with no claimant and no existing scope out
qualify. The write checks that the task is still open and unclaimed, so a
reviewer who claims it after the pass reads it keeps ownership. Claimed reviews
remain with their reviewer, even after their pull request closes or their
release is superseded.

### Pull requests and merge groups

A hub `pull.merged` or `pull.closed` event scopes out the matching open,
unclaimed pull request and merge group review tasks. A merge group review's
commit link resolves to the pull request of its stored group record when that
record names the same repository. A group with no stored record resolves to the
pull request number its generated title names, when the title also names the
commit link's repository. A group recorded for another repository, or an
unrecorded group whose title names no pull request of that repository, is left
unchanged.

A newer merge group of the same repository and pull request scopes out its older
open, unclaimed merge group reviews, newer meaning later in ledger order.

For example, a pull request has an open pull review and an open merge group
review. When the pull merges, both become out of scope. If a reviewer already
claimed the group review, only the unclaimed pull review is scoped out. Closing
the pull without merging produces the same cleanup for unclaimed reviews.

### Superseded release reviews

A newer valid release version scopes out older open, unclaimed release reviews
of the same repository. Tags are URL decoded and compared using Python
`packaging.version.Version` ordering; publication time and event arrival order
do not decide which version is newer. An invalid version tag is left unchanged.

For example, a repository has an open, unclaimed review of `v1.2.0`. Learning
about `v1.3.0` retires that older review. A `v1.2.0` review from another repository
and a claimed `v1.2.0` review are preserved. If the `v1.2.0` event arrives after
`v1.3.0`, reconciliation still recognizes the older version. A persisted newer
release review can establish supersession even when it is claimed or done.

### Recovery after missed events or refused cleanup

Each pass also reconciles existing review tasks. Pull and merge group reviews
are checked against retained hub pull tracking state for `merged` or `closed`
pulls. Merge group reviews also reconcile against newer persisted reviews of the
same pull. Release reviews are compared with versions known from
persisted release review tasks. For merge group pulls without hub tracking state,
one GraphQL request checks at most ten pull requests per pass, within twenty
seconds and under its own reader name. It is skipped while the fleet GitHub
backoff holds, and a rate limited answer holds that backoff for every reader
until the GraphQL quota resets, or one minute when that quota is not spent. The
reset read stays within the step deadline, and a hold that fails leaves the
pass and its other closes running.
One `review-github` mark keeps a read cursor for each candidate window position,
so open pulls cannot hold later reviews when a window's first review closes;
positions past the current window count are dropped. A position follows the
open review count, so closing earlier reviews can move a window onto a
neighbouring cursor and delay some pulls by one rotation. Refused and rate
limited reads leave the affected reviews open while other cleanup continues;
the cursor still moves past them, so their pulls are checked again on the next
rotation of that window. When a group record has
expired, the pull number in the generated review title resolves its subject; the
repository must match the commit link. Reviews without a resolved pull stay open.

Reconciliation handles at most **50 candidates per pass**, shared across pull,
merge group and superseded release reviews. A saved cursor advances past pulls
that remain open and wraps at the end, allowing later tasks to be checked on
subsequent passes. Event cleanup is separate from this limit: one terminal pull
or newer release event can retire more than fifty matching reviews.

If a cleanup write is refused, stderr names the task and refusal:

```text
review pass: the ledger refused <task>: <reason>
```

For example, cleanup of an older release review can be refused during a service
failure. Once writes recover, a later reconciliation pass uses the persisted
newer release review to retry it, without another release event. Recovery can
take several passes because the batch and the tick deadline bound the work.

### Configuration and inspection

Automatic cleanup uses the existing review pass. It runs while the swarm is
`running` or `drained` and the tick has a shared event bus, whatever the stored
review cap; with a cap of zero the pass closes stale reviews and queues no new
ones. There is no separate cleanup switch. The default
`AGENTIHOOKS_BUS=memory` disables this pass.

For an existing NATS deployment, the tick process needs its bus connection and
an already provisioned credential. These environment examples use references
to the deployment's existing values:

```bash
export AGENTIHOOKS_BUS=nats
export AGENTIHOOKS_BUS_URL="$NATS_URL"
export AGENTIHOOKS_BUS_CREDENTIALS="$NATS_CREDENTIALS"
```

See [Swarm scoped bus settings](swarm-bus-scope.md#settings) for credential
scope, binding and hub provisioning. Set these values where the tick runs;
changing only a client shell does not configure a running service.

Enable review capacity on an existing swarm, then inspect its status and review
tasks. Replace `<slug>` with the swarm name:

```bash
agentihooks swarm <slug> set \
  max-review-agents=1

agentihooks swarm <slug> status

agentihooks ledger \
  --slug <slug> \
  tasks \
  --lane review
```

An older stored configuration without `max_review` defaults to zero. Editing a
template does not change an existing swarm; see
[Existing configurations and autoscale](#existing-configurations-and-autoscale).

Inspect one task's recorded state, claimant and scope out reason with a filtered
read, replacing `<review-task>` with its task id:

```bash
agentihooks ledger \
  --slug <slug> \
  get tasks/<review-task>
```

A cleaned up review has `out_of_scope: true`; it need not have `done: true`.
A claimed review remains the reviewer's responsibility. Do not use `done` to
force automatic cleanup past its proof checks.

## Where reviewers launch

A review task launches a reviewer on every path an engineering task takes. The
reviewer runs the lane's profile, `reviewer` unless the template's `review`
lane names another; a profile set on the task, or a saved profile decision,
takes precedence.

| Path | What a review task gets |
|---|---|
| Workstation spawn | `review` is a model pick lane with `eng` and `ci`. With effort `auto` the spawn picks the model inside the task's size and rank band; any other effort keeps the lane's model and effort. The launch command carries `--profile reviewer`. |
| Opening prompt | The first line names the role: `You are reviewer@a1b2c3-0001, a reviewer in swarm <slug>, working in the repo <repo>.` A lane `role` replaces `a reviewer`. |
| Hive placement | `review` is a hive lane, so with hive placement on the routed runtime sends a review launch to a hive. A task pinned to the workstation stays there. |
| Kubernetes backend | The backend's default lanes are `eng`, `ci` and `review`, so a review launch runs as a worker Pod. A task pinned to the workstation, a task with `needs`, or a `frontend` profile stays on the workstation. |
| Kubernetes proof | In a proof swarm whose slug starts with `proof-` and equals the value of `AGENTIHOOKS_CONTROL_KUBERNETES_PROOF`, the controller keeps `review` launches off hives, as it does `eng`; `ci` still goes to hives. |
| Hive lane spokes | `agentihooks hive run` on a worker hive, and `agentihooks swarm spoke` on a workstation with `AGENTIHOOKS_DEPLOYMENT=distributed`, run a review spoke for every `events` swarm beside the `eng`, `ci` and `plan` spokes. |
| Ready queue | On the `events` engine the readiness reactor opens `swarm.<slug>.ready.review` with the other lane queues and offers each ready review task on it. |
| Hive member grant | A member's NATS grant takes from and acknowledges the review queue stream, `QUEUE_review`, like every other lane queue. |
| Hive starts | A start placed on a hive carries its task's lane and profile. A review task's start launches on the `review` lane with role `reviewer`, and its launch assignment keeps the `reviewer` profile. Placement maps the `reviewer` profile to the `review` role. |
| Seat spawn | Seat spawn accepts the review lane and launches a `reviewer` agent through the same runtime. |

### Keep reviewers off a hive

A hive runs a review spoke unless `HIVE_EXCLUDED` names `review`. The value is
a comma separated list with no spaces. On a worker hive Pod the chart sets it
from `workers.excluded`, default `[master]`, and the Pod's start step writes
the same list to the hive record's `excluded` setting. This change leaves the
Pods with `eng`, `ci` and `plan` spokes and no review spoke:

```yaml
workers:
  excluded: [master, review]
```

On a workstation or VM, set it for the process that runs the spokes:

```bash
HIVE_EXCLUDED=master,review agentihooks hive run
```

`HIVE_EXCLUDED` decides only which spokes run there. Placement reads the hive
record's `excluded` setting and drops a hive whose list names the lane, the
role or the profile, so `review` or `reviewer` keeps reviewer launches off it:

```bash
agentihooks hive set desk excluded=eng,ci,review,plan,dispatch
```

See [Placement by role](../pillars/hives.md#placement-by-role).

### Check that a reviewer can launch

1. Confirm the reviewer profile is installed where the reviewer launches. A
   workstation spawn that cannot find it fails with
   `task <id> needs profile reviewer, which is not installed`; install it with
   `agentihooks init`.
2. On a hive, read the spoke log for the line
   `hive spoke for swarm <slug> lane review takes swarm.<slug>.ready.review`.
3. Check that the swarm's review cap is above zero; see
   [Existing configurations and autoscale](#existing-configurations-and-autoscale).

### Upgrade an existing hive

A hive member's credential keeps the grant it was minted with. A member minted
before the review queue was added is refused when its review spoke takes from
`QUEUE_review`, and the spoke logs
`hive spoke for swarm <slug> lane review poll failed (...)` on each poll, with
the NATS client's permissions violation in the parentheses. The other lane
spokes keep running. On a workstation or VM member run
`agentihooks hive refresh`, then restart its hive service with
`systemctl --user restart agentihooks-hive`. On Kubernetes a pod roll is
enough: the worker start step runs `hive join`, which mints the grant again.
The workstation root hive mints its stored credential again
when `hive run` starts and finds its grant differs from a fresh mint. See
[Upgrading to the stop stream](swarm-bus-scope.md#upgrading-to-the-stop-stream)
for the same steps.

## Review records, author reads and the queue

A reviewer posts findings and the author marks them read with two commands.
Both run as an agent of the swarm: the name in `AGENTIHOOKS_AGENT_NAME` must
be a live agent record of `<slug>`, or the command fails with
`review: <name> is not an agent of swarm <slug>`. Both take the forge from the
origin remote of the current folder, so run them from a checkout of the
change's repository.

### A review from start to finish

This is the whole path of a pull request review. The sections it links hold
the rules.

1. **The task appears.** The tick's review pass reads `pull.opened`,
   `merge_group.requested` and `release.published` events from the shared bus
   and adds one review task for each change. The task id comes from the change,
   so a repeated event adds nothing. The pass needs a running or drained
   swarm, a review cap above zero and a shared event bus; the default memory
   bus creates no task. The description links the change and names the
   author's task when one records that pull request.
2. **A reviewer takes it.** The swarm launches a reviewer on the task when the
   review lane has room; see [Where reviewers launch](#where-reviewers-launch).
3. **The reviewer posts.** `agentihooks review post` stores each finding on the
   head commit the change has at that moment; see [Post findings](#post-findings).
4. **The author reads or answers.** `agentihooks review read` marks the findings
   of the current head only; see
   [Read or answer findings](#read-or-answer-findings).
5. **A push moves the head.** The new head starts with no findings. The pull
   request keeps its one review task, so nothing asks for a second review by
   itself: the reviewer has to post again on the new head. A merge queue group
   gets a review task of its own.
6. **The author queues the change.** Findings play no part in admission; see
   [What the queue checks](#what-the-queue-checks).
7. **The review task closes.** `agentihooks swarm <slug> done` accepts it after
   at least one posted finding. A review nobody claimed is scoped out when the
   pull request merges or closes; see
   [Automatic review cleanup](#automatic-review-cleanup).

### Post findings

```bash
agentihooks review post https://github.com/<owner>/<repo>/pull/<n> \
  --slug <slug> \
  --finding '<first finding>' \
  --finding '<next finding>'
```

The command reads the change request's current head commit from the forge,
then posts each finding as a plain comment, on GitHub with
`gh pr comment`, so the pull request's review decision does not change. Each
finding is stored against that exact head with an id counted per head (`f1`,
`f2`, ...), the comment link, the poster and its task, state `open`, an empty
answer and no readers. The record's 30 day lifetime is refreshed on every
later write, so it is 30 days from the most recent post, read or answer, not
from the first post. Each finding also adds one to the post count of the
poster's task, which `swarm done` reads; see
[Add and inspect a review task](#add-and-inspect-a-review-task). The command
prints the head's record:

```json
{"url": "https://github.com/<owner>/<repo>/pull/<n>", "head": "<sha>",
 "findings": [{"id": "f1", "body": "...", "comment": "https://github.com/<owner>/<repo>/pull/<n>#issuecomment-<id>",
   "by": "reviewer@<code>-0001", "task": "<task>", "state": "open", "answer": "", "read_by": []}]}
```

A command with no non empty `--finding` is refused with
`a review posts at least one finding`. A link whose forge target differs is
refused with `does not match forge target`.

`post` also takes two other link forms, each resolved to a pull request
before it posts. A release tag link
(`.../releases/tag/<tag>`) resolves to the pull request that released it. A
merge queue group commit link (`.../commit/<sha>`) asks the forge for the
pull requests merged into that commit (falling back to the one pull request
number the tick recorded only when the forge names none), and the finding is
posted on each one, stored at that member pull request's own live head, not
the group commit, so it is read the same way as any other pull's finding;
only the first pull request's post counts toward the poster's task, so
`swarm done` still needs one finding, not one per group member. The finding
attaches to each member's head at post time, which can be later than the
head the group itself tested if a member moved since the group formed.

### Read or answer findings

The author marks the findings read, or answered with a reply:

```bash
agentihooks review read https://github.com/<owner>/<repo>/pull/<n> --slug <slug>
agentihooks review read https://github.com/<owner>/<repo>/pull/<n> --slug <slug> \
  --finding f1 --answer '<reply>'
```

| Rule | Behaviour |
|---|---|
| Head | `read` resolves the change request's current head and marks only findings stored on that head. |
| Selection | With no `--finding`, every finding on the head is marked; an id not on the head is refused with `no finding <id> on head <sha> of <url>`. |
| State | Without `--answer` a finding becomes `read`; with it, `answered` and the answer stored. The caller's name is added once to `read_by`. Each call rewrites state and answer, so a later plain `read` on an already answered finding clears its answer back to empty. |
| No review | A head with no findings is refused with `no review on head <sha> of <url>`. |
| Own findings | A reviewer cannot mark its own findings: `a reviewer cannot mark its own findings read: <ids>`. |

`read` takes a release tag link the same way `post` does, resolving it to the
released pull request first. It takes no merge queue group commit link: a
group post's per-member findings are stored at each member pull request's own
live head, so read them the normal way, on that pull request's own url.

A push after the review moves the head. The findings stay on the old head's
record, `read` then answers `no review on head <new sha>`, and the old
findings can no longer be marked. Read them before pushing again, or ask for a
new review of the new head.

### What the queue checks

`swarm merge queue` admits a pull request after the claimant's intent check
and a fresh last group run, and the squash merge path in
`scripts/swarm/merge_queue.py` reads GitHub's review decision. Neither path
reads the review record store: an open or unread finding does not hold the
queue, and an author's `swarm done` does not check that its findings were
read. `scripts/swarm/merge_queue.py` never imports `scripts.review` itself;
`tests/swarm/test_merge_queue_module.py` pins that module's own import set,
so a future change that imports the record store into it has to update this
page. (The intent check the queue admits through is wired separately from
`scripts/swarm/cli.py` into `scripts.review.gate`, a different module that
runs the intent check and the fresh last group run and never reads the record
store either.) No close reads the findings: the reviewer's own `swarm done`
reads only the post count of its task; `scripts/tick/steps/review.py` also
reads and writes a merge group's own record, separately from a reviewer's
findings.

### The review check the queue used to run

Older proof can mention a check named `review` on the first queue admission.
Commit
[`c9b7e397c`](https://github.com/the-cloud-clockwork/agentihooks/commit/c9b7e397c98e1214c06ddf2a0622af9670d0f228)
of 24 November 2026 added it, and commit
[`ce8e67c3b`](https://github.com/the-cloud-clockwork/agentihooks/commit/ce8e67c3bdee13ce7fe1fb5ad874e7307b60bb25)
of 15 December 2026 removed it. A mode still stored for it is ignored. Read
that proof with these rules:

| What the record shows | What it proves |
|---|---|
| A row in `observe`, the default mode | The check refused the head, logged the refusal and let the pull request into the queue. The head had no recorded author, no independent review, or findings its author had not read. |
| A refusal in `enforce` | The check refused the head and kept the pull request out of the queue. |
| No row | Nothing by itself. A satisfied check wrote no row, and neither did a check that never ran. Look for the finding and the author read on the queued head. |
| An author read on an earlier head | A read of that earlier head only. |

## The reader of a direct landing

A repository that lands work straight on its development branch opens no pull
request, so no reviewer task is created and `agentihooks review` holds no
record for the landing. The author starts one reader instead. The reader reads
the landed diff once, and the landing never waits for it.

1. The author pushes the commit, then spends a review round on its own task:

   ```bash
   agentihooks swarm <slug> review
   ```

   ```json
   {"task": "<task>", "round": 1}
   ```

   The command counts the round and starts no reader. The third round adds a
   closing notice and a fourth is refused.
2. The author launches one sub agent named `standards-reader` or
   `spec-reader` and gives it the landed commit, for example
   `git show <commit>`.
3. The reader answers in the author's session. Its instructions are to report
   and change nothing; no gate enforces that on a sub agent, so say it in the
   brief.
4. The author fixes a finding in a new commit that names the same task, or
   keeps the code and writes the reason in the task's proof. Nobody reads the
   fix a second time.

Read what the ledger recorded from the task:

```bash
agentihooks ledger --slug <slug> get tasks/<task>
```

| Field | Meaning |
|---|---|
| `review_readers` | Names of the readers launched for the task. Each name appears once, however many times it was launched. |
| `review_rounds` | One stamp per round. A task with no pull request counts them under `rounds-before-pr`. |

The launch is recorded when the session is pinned to a task and the gate lets
the launch through. Besides the two names above, the gate records
`code-reviewer` and any name or type that contains `reader` or `critic`, one
for each launch. Any other name leaves no
reader on the task, and a failed ledger write is reported on stderr while the
launch goes on.

`review_readers` proves that a reader was launched. It holds no commit, finding
or answer. To prove a landing was read, match the reader's launch and
answer in the author's session to the commit, then find the commit or the
written reason that answers each finding. The launch limits are
`AGENTIHOOKS_REVIEW_READERS` and `AGENTIHOOKS_SUBAGENT_LAUNCHES`; see
[Configuration](configuration.md).

`agentihooks review post` refuses the link of a landed commit with
`no merge queue group <sha> is recorded in swarm <slug>`, unless that commit is
a recorded merge queue group. Pull requests, merge groups and releases keep the
record described in
[Review records, author reads and the queue](#review-records-author-reads-and-the-queue).

## Evidence from live runs

### Reviewers on a pull request, a merge group and a release

In November 2026 three reviewers on the review lane each posted a finding of
their own, and the swarm's master
[accepted the proof](https://github.com/the-cloud-clockwork/agentihooks/issues/14037#issuecomment-7223188629):

| Subject | Finding |
|---|---|
| Pull request #14021 | [comment](https://github.com/the-cloud-clockwork/agentihooks/pull/14021#issuecomment-7217315438) |
| Merge queue group of #14021 | [comment](https://github.com/the-cloud-clockwork/agentihooks/pull/14021#issuecomment-7219023379) |
| Release v2.17.1268 | [comment](https://github.com/the-cloud-clockwork/agentihooks/pull/14042#issuecomment-7218156052) |

The author then queued pull request #14027 on head
`f103544fe4f2ab64a997e63dbbd7d27de223462c`. That head had no independent
review, so the check of that time logged an `observe` refusal and the pull
request entered the queue. This proves the check ran. It proves no author read
on that head. Pull requests #15050, #15072 and #15121 were checked later for a
finding, its author's read and the queue admission on one head. None had all
three, so that chain stays unproved.

### Direct landings

Three landings of 23 December 2026 were traced from the commit to the answer,
through the author and reader sessions:

| Landed commit | What the reader found | Answer |
|---|---|---|
| [`ec4b93683`](https://github.com/the-cloud-clockwork/agentihooks/commit/ec4b936838aa3710204a0f26c4ae3c6f306f94b2) | A drill marked as failing although a workflow runs it, with more notes | [`75e197187`](https://github.com/the-cloud-clockwork/agentihooks/commit/75e19718783969807b18a6fd6dffb9559556e38c) corrects the marks |
| [`2ab23fd77`](https://github.com/the-cloud-clockwork/agentihooks/commit/2ab23fd77c8005d66ba5708eca04c429f60b7a99) | A count that is not a number escapes as an error, with three more findings | [`810cb5490`](https://github.com/the-cloud-clockwork/agentihooks/commit/810cb549036aec3ff1a79c8d673a2df8bf592405) records that week as incomplete; two findings were kept with a written reason |
| [`1ee69d5ff`](https://github.com/the-cloud-clockwork/agentihooks/commit/1ee69d5ffe9d50d76a5e912c8d3edd47bb71fffd) | A sentence in the docs reads badly, and a test bypasses the command | [`c17cd0137`](https://github.com/the-cloud-clockwork/agentihooks/commit/c17cd0137b3fec85dc9a6ba744f9b1bfd09bf668) rewrites the sentence; the test was kept with a written reason |

The third reader read the branch diff two minutes before the push, and the
other two read after it.

The trace also found a landing whose reader was missing from its task, because
the gate recorded only the two names listed above and this one ran as
`code-reviewer`. Commit
[`c486b4e32`](https://github.com/the-cloud-clockwork/agentihooks/commit/c486b4e32d81dea86e0d84ccdc5ef500bc5e4888)
records the other names. On the task's branch its test
[failed before the repair](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51484850711)
and [passed with it](https://github.com/the-cloud-clockwork/agentihooks/actions/runs/51503889587),
at branch commit `4282285fd`.

A landing after the repair,
[`49fb5ba9d`](https://github.com/the-cloud-clockwork/agentihooks/commit/49fb5ba9d2bf1fe432aedb5f472fd362e295b518),
has `code-reviewer` on its task. Its author reported five findings:
[`bb0172257`](https://github.com/the-cloud-clockwork/agentihooks/commit/bb01722574dc993f0a35bfc5a924b3d03f4ebba5)
answers one and four were kept with reasons. That session was not reread by a
second agent.

## Limits

The `reviewer` package role runs the `swarm-reviewer` skill. Its conditions
refuse edits, Serena writes and shell writes outside `~/scratchpad` and the
seat's task folder; see [Read only roles](read-only-roles.md). Another profile
named on the template's `review` lane launches reviewers with that profile
instead. The reserved review share holds seats only while review tasks wait
or a reviewer is live, and only under auto scaling.

## Troubleshooting

| Symptom | Check or action |
|---|---|
| Task creation says review tasks must use the review lane | Supply `--lane review --kind review` together. A review kind on another lane, or another kind on the review lane, is refused. |
| `swarm done` says a review task is done only after it posts at least one finding | The task has no finding counted for this swarm and task. Post the findings with `agentihooks review post <url> --slug <slug> --finding <text>` as the reviewer seat, then repeat `done`. |
| A merged or closed pull still has an open review | Inspect its claimant and `out_of_scope` field. Claimed reviews are preserved. For unclaimed reviews, check the running or drained swarm, positive review cap, shared bus, retained hub tracking state and stored group identity; reconciliation may need several passes. |
| An older release review remains open | Check that the newer version belongs to the same repository and has a persisted release review. Invalid version tags and claimed tasks remain unchanged. Refused writes retry through bounded reconciliation after recovery. |
| Stderr says `review pass: the ledger refused` | Read the named task and refusal. Restore the refused write's prerequisite and allow later reconciliation to retry; a new release event is unnecessary when the newer release review is persisted. |
| A template has no visible review entry | Check the installed version and the configuration home used by `swarm templates`. Parsed templates include review even when the JSON omits it. |
| An older swarm has zero reviewer capacity | Configurations missing `max_review` default to zero. Editing a template or repeating `init` does not migrate that stored cap; raise it with `agentihooks swarm <slug> set max-review-agents=N`. |
| Autoscale changes the other ceilings but leaves review unchanged | Autoscale holds review seats only while a review task waits or a reviewer is live, and only with `scaling=auto` or `scaling=quota`. List open review tasks with the ledger read above and check the scaling mode in `agentihooks swarm <id> status`; otherwise review keeps its configured cap. |
| The reason says the review share holds 0 seats | Check the total ceiling and the free seats of the review lane's harnesses. A zero total ceiling holds nothing. A lane pinned to Codex counts Codex seats only; wait for a Codex seat, or set `review-agent=auto` to let the share count Claude seats too. |
| Review takes more seats than its share | The wanted count is at least the live reviewers plus one while a task waits; the hold remains bounded by the total ceiling and the review limit. Remaining room can increase the final ceiling up to that limit. Lower `review-share` to shrink the initial hold. |
| A Codex pinned reviewer waits while Claude has free seats | Expected: a pinned lane never moves harness, and the bottleneck remedy moves only `eng` and `ci` pins. Free a Codex seat, add Codex quota, or set `review-agent=auto`. |
| `set review-share=N` is refused | The value must be a whole number from 0 to 100. |
| Review capacity is below its configured ceiling | Inspect account capacity, host room and claimable review demand. A cap permits capacity but does not reserve an account or force placement. |
| A review task is listed but no reviewer starts | Check that the review cap is above zero and the reviewer profile is installed where the launch lands. On the `events` engine, check that a hive logs `hive spoke for swarm <slug> lane review takes swarm.<slug>.ready.review`; a hive whose `HIVE_EXCLUDED` names `review` runs no review spoke. |
| A workstation spawn fails with `needs profile reviewer, which is not installed` | Install the profile with `agentihooks init`, or name an installed profile on the template's `review` lane. |
| A review spoke logs `poll failed` with a permissions violation | The hive member's credential predates the review queue grant. Run `agentihooks hive refresh` on a workstation or VM member and restart its hive service, or roll the pod on Kubernetes; see [Upgrade an existing hive](#upgrade-an-existing-hive). |
| Reviewers launch on the workstation although worker lanes run on the pods | The workstation hive's `excluded` list names `eng`, `ci`, `plan` and `dispatch` but not `review`. Add `review` to it with `agentihooks hive set`. |
| A kubernetes proof swarm launches reviewers off the hives | Expected: in a kubernetes proof the controller keeps `eng` and `review` launches off hives. |
