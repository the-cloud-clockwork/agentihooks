---
title: Reproducible hive
parent: Reference
nav_order: 21
---

# Reproducible hive

Two workstation commands add and remove a Kubernetes hive: `agentihooks hive create` brings a new hive live in herdr
with an engineer working on it, and `agentihooks hive remove` drains a hive and deletes everything it owns. Every
other step, the antoncore pull request, the OpenBao record, the member credential and the herdr entry, runs inside
them. Both print each step with its UTC time as the step ends, so the output of the two commands is the timed record of
a hive from nothing to gone. [Hive commands by hand](hive-by-hand.md) holds every command that runs one part alone.

1. TOC
{:toc}

---

## What a hive is made of

| Piece | Where it lives | Written by |
|---|---|---|
| The release: worker hive Deployment and its worktrees ConfigMap | the agentihooks chart with `hiveOnly: true` and `nats.enabled: false`, values in antoncore `k8s/values-overlays/<release>/values.yaml` | `hive create`, as a pull request into antoncore `dev` |
| The ArgoCD application, which creates the namespace | antoncore `k8s/argocd/apps/<release>.yaml` | the same pull request |
| ExternalSecrets for the member credential, ledger address and CA, accounts and settings | antoncore `k8s/manifests/<release>/` | the same pull request |
| The member credential (`credential`), ledger address (`swarm_url`) and ledger CA (`ca_pem`) | OpenBao `secret/k8s/<release>` | `hive create` |
| Claude and Codex accounts, agent settings, GitHub App | OpenBao `agentihooks/claude-creds`, `agentihooks/codex-creds`, `k8s/agentihooks-swarm-workstation-hive-settings`, `k8s/agenticore` | shared with every hive, by reference |

`hiveOnly: true` renders only the worker hive: no controller, ledger, Redis, network policy or ledger test hook, so a
second release never starts a second swarm. One release is one hive, because one credential is one hive id.

`nats.enabled: false` leaves out the bundled NATS, which the chart otherwise installs with every release.

## Create a hive from nothing

On the workstation (the UI hive), with `OPENBAO_URL` and `OPENBAO_TOKEN` set and `gh` and `kubectl` logged in:

```bash
agentihooks hive create --node <kubernetes node> --max-agents <N> --dry-run   # every step and every rendered file, nothing written
agentihooks hive create --node <kubernetes node> --max-agents <N>
```

`--node` is the node the hive runs on, `worker-001` when left out. `--max-agents` is the most agents it runs at once, 28
when left out. The command sizes the pod so that this many agents pass the hive's own [admission](../pillars/hives.md#headroom),
which counts half a CPU and 850 MB for each agent under 80 percent of the pod's limits. The CPU limit is 625m for each
agent, the memory limit 1063 MiB for each agent and 640 MiB for the hive itself, and the CPU request 8, or the CPU limit
where that is lower. The memory request for each agent stands in the template. Five agents get 3125m CPU and 5955 MiB;
28 get 17500m and 30408 MiB. The node needs room for the requests, not for the limits.

| Step | What it does | Skipped on a rerun when |
|---|---|---|
| name | a random code nothing holds, such as `hive-jr63` (see [Hive names](#hive-names)); it is the release, namespace, NFS home folder and herdr label, and is reserved for this run before any write. The LAN address is the one the `agentihooks-swarm` shared MetalLB services carry; the SSH port is the port of the existing `<name>-ssh-lan` service, else the first port from 2222 free on it | an unfinished create is saved in `hive-create.json` under the agentihooks home |
| invite | mints the hive's member and writes its credential into `k8s/agentihooks-hive-<name>`, like `k8s/agentihooks-swarm-workstation-hive` | the record holds a credential |
| ssh keys | a new ed25519 host key and every `~/.ssh/*.pub` as `ssh_host_key`, `ssh_host_public_key` and `ssh_authorized_keys` in the same record | the record holds a host key |
| manifests | renders antoncore `k8s/templates/agentihooks-hive.yaml` and opens one pull request into antoncore `dev`; the rendered manifests make the hive's NFS home folder, so the NFS server never restarts | the saved create holds the pull request |
| merge | lands the pull request by the base branch's merge path, grading only the checks the base requires (see [Merge and required checks](#merge-and-required-checks)), then waits for the merge | the pull request merged |
| settings | writes the workstation's agent settings into the hive settings record | the create finished; until then it rewrites the same keys |
| live | waits for the member's heartbeat | never; a live hive passes at once |
| registry | records the hive name and its repos in the member's hive registry record, so every list of hives shows it by name; the repos are `--repos` (comma separated `host/owner/name`, kept across a resumed create), else the repos of every swarm the hive joins. Every heartbeat keeps these repos listed beside the checkouts the hive reports | the create finished; until then it rewrites the same fields |
| herdr | trusts the host key in `~/.ssh/known_hosts`, then saves `ssh://worker@<LAN address>:<port>` in herdr under the hive's name; the pod keeps the member the invite wrote, so the step mints no second member and delivers no credential | the saved create holds the added member |
| engineer | waits for a non master agent working on the hive | the create finished |

It needs antoncore `k8s/templates/agentihooks-hive.yaml` on `dev` and at least one running swarm that places work on
hives, because the engineer comes from that swarm's placement; without one it refuses before naming a hive. A swarm
whose controller is hosted, or runs on another host, always places on hives. A swarm this machine controls in local mode
does so with `hive-placement=on`. Each wait is bounded by `--timeout` (1800 seconds).

A dry run prints every step and file even where a check would refuse the real run. The step then reads
`a real run would refuse: <reason>`, and the last line names every refusal and exits 1. A refusal prints `hive create refused: <reason>` and exits 1; a
rerun resumes the saved create from its first unfinished step, keeping its name, record, port, pull request and
member. `--node`, `--max-agents`, `--repo`, `--base` and `--like` override the node, the most agents, the GitOps
repository, its branch and the record copied.

### Hive names

Every hive is named `hive-` and four random characters, such as `hive-jr63`: lower case letters and digits, at least
one of each, and never the look alikes `0`, `o`, `1`, `l` and `i`. `scripts/hive/names.py` is the one place that makes a
code. A hive gets it once, when it is made or first named, and keeps it for life. No two hives share one, removed hives
included. The name says nothing about the hive: which hive is headed is its `ui` setting.

`hive create` makes the code itself and takes no name. Every way to give an existing hive its name refuses any other
name:

```text
'swarm-hive-009' is not a hive name: a hive is named hive- and four random characters, lower case letters and digits with at least one of each and never 0, o, 1, l or i, such as hive-jr63
```

A code is held by:

- a hive member, a hive registry record, a herdr label or a hive that was removed;
- a value of the machine map, the Redis hash `agentihooks-hive:machines`, which names joined machines;
- an antoncore file the hive template would write on the base branch;
- an open antoncore pull request whose branch is that name;
- another hive create run's reservation, the Redis key `agentihooks-hive:create:name:<name>` set for one hour.

`hive create` never takes a code anything above holds. A run whose reservation another run took is refused until
`hive-create.json` is removed. A failed or finished run releases its own reservation.

### Run it again

A rerun of the command changes nothing that is done. After an unfinished create it goes on from the first unfinished
step, on the node and with the most agents of the first run. After a finished create on the same node it checks the hive
it made, starting with `hive create <name>: already made on <node> for <N> agents; checking it`, and makes no second
hive. On another node, or once that hive is removed, it names a new hive.

### One machine, one hive

A hive is one physical machine. Anton's two compute nodes are two hives, a cloud machine is one more, and nothing else
should add one. Grow a hive with larger CPU and memory requests and more max agents in its antoncore values, never with a
second hive on the same node. To grow `swarm-hive-001`, edit antoncore `k8s/values-overlays/swarm-hive-001/values.yaml`
by pull request into `dev`:

```yaml
workers:
  maxAgents: 24              # agents the hive runs at once
  memoryPerAgentMi:          # pod memory scales with maxAgents
    request: 256
    limit: 341
  resources:
    requests:
      cpu: "1"
    limits:
      cpu: "7"
```

The overlay pins the pod to its node with a `kubernetes.io/hostname` node affinity, because its home is that node's
disk; [Hives](../pillars/hives.md#worker-hives-in-kubernetes) explains `memoryPerAgentMi`.

`hive create` knows the node of the last hive it made, not of the others: `--node` set to a node that runs another hive
names a new hive and renders a second release pinned to that node. Read the list of live hives and the overlays'
hostname affinity first, and create a hive only for a node or cloud machine that has none.

A machine joined by hand keeps the same rule: [Join a machine under the one hive rule](hive-by-hand.md#join-a-machine-under-the-one-hive-rule). An extra hive on a node leaves only through `hive remove`, which drains its agents
to other hives before it deletes anything.

### Merge and required checks

The merge step reads the required status checks from the base branch rules
(`gh api repos/<repo>/rules/branches/<base>`) and grades only those. A check the base does not require, such as
antoncore's `Gate — Protected`, never stops the create.

| Base branch | What the step does |
|---|---|
| has a merge queue | waits for the required checks, then enqueues the pull request at its current head; a rerun finds it queued and does not enqueue it again |
| allows auto merge | `gh pr merge --squash --auto` |
| refuses auto merge | waits for the required checks, then `gh pr merge --squash` |

A required check not reported yet counts as waiting. A check rerun that passed counts as passed, in either order in
the rollup; a rerun still running counts as waiting. A base that requires no check waits on none. A failed required
check stops the create:

```text
hive create refused: pull request <url> has failed checks: Gate — Required; fix them and rerun hive create
```

## Remove a hive

On the workstation, with the same settings:

```bash
agentihooks hive remove <name> --dry-run   # every step, nothing written
agentihooks hive remove <name>
```

Every line a step reports carries its UTC time and prints as the step ends, and the last line is `hive remove <name>: every step ended`. The
pod itself leaves once the removal pull request reaches the branch ArgoCD reads.

`<name>` is the hive name, such as `hive-jr63`, or its member id.

| Step | What it does |
|---|---|
| drain | marks the hive's registry record draining, so placement sends it no new agent, and orders each agent on it, through its inbox, to finish its step and hand off; its successor starts on another hive. Waits up to `--wait` (3600) seconds for them to end. Then every claim an unfinished agent on the hive still holds without a handoff is released; a finished agent closed through ready or done and keeps its task with the swarm, and its task reopens; every unfinished agent left on the hive is then retired, before any later step deletes the hive. A retirement the store refuses stops the remove, and a rerun retries it. It reports how many agents it ordered, how many handed off, which claims it released and which agents it retired |
| host | stops and disables the hive and scheduler user services over the hive's SSH route, where the host has them |
| member | revokes the hive's member credential, and its NATS credential when a NATS signer is configured |
| signer | takes the member off the hub signer record and asks the hub's sync to refresh it |
| herdr | deletes the hive's herdr entry and its `known_hosts` line |
| registry | deletes the hive's registry records, keeping its wait history in the swarm, releases the hive name of every node holding that name and deletes the saved create when it names that hive |
| manifests | opens one pull request into antoncore `dev` deleting the hive's ArgoCD application, manifests and values, and turns on auto merge; where the repository refuses auto merge, it prints that the pull request must be merged once its checks pass |
| openbao | deletes the hive's record `k8s/agentihooks-hive-<name>` |

A refusal prints `hive remove refused: <reason>` and exits 1. `--label`, `--path`, `--repo` and `--base` override the
herdr label and manifest name, the OpenBao record, the GitOps repository and its branch.

## Troubleshooting

| Symptom | Reading | Action |
|---|---|---|
| `the hive template has no place for --max-agents <N>` | the template on the `--base` branch fixes its own number of agents | use a base branch whose template reads `${max_agents}` |
| `has failed checks: <names>` | a check the base branch requires failed on the manifests pull request | fix that check on the pull request, then rerun hive create; it resumes at merge |
| `timed out after <n>s waiting for pull request <url> checks to pass` | a required check has not passed within `--timeout` | rerun hive create; it resumes the same pull request |
| `live` times out | the pod is not Ready or cannot reach the NATS address named in its credential | describe the pod and read its log: [Check by hand](hive-by-hand.md#check-by-hand) |
| the pod stays in `CreateContainerConfigError` | a Secret its ExternalSecrets write is missing | describe its ExternalSecrets ([Check by hand](hive-by-hand.md#check-by-hand)); check the record the invite step printed |
| the pod stays in `ContainerCreating` | its NFS home folder does not mount on the node it landed on | the pod events name the mount; the node must reach the hive home NFS server |
| `engineer` times out | placement is off, no engineer task is open, or the hive lacks the task's repo | read the hive's repos and slots: [Check by hand](hive-by-hand.md#check-by-hand) |

## Related pages

- [Hive commands by hand](hive-by-hand.md)
- [Hives](../pillars/hives.md)
- [Deployment modes](deployment-modes.md)
