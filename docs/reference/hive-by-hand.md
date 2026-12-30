---
title: Hive commands by hand
parent: Reference
nav_order: 21
---

# Hive commands by hand

Two commands make and remove a hive, and [Reproducible hive](reproducible-hive.md) covers both. This page holds the
commands that run one part of that path alone, time it or check it.

1. TOC
{:toc}

---

## Invite a member by hand

`hive create` runs its invite step through `agentihooks hive invite`. Run it alone to put a new member credential into
the OpenBao record of a hive whose GitOps values are already synced, for example to replace a revoked member:

```bash
agentihooks hive invite <name> --like k8s/agentihooks-swarm-workstation-hive
```

It needs `OPENBAO_URL` and `OPENBAO_TOKEN` and reaches the NATS server that holds the swarm's keys. It mints one member named
`<label>` and merges these keys into the record:

| Key | Value |
|---|---|
| `credential` | the member's `hive.env`: `AGENTIHOOKS_HIVE_ID`, `AGENTIHOOKS_HIVE_URL`, `AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL`; `AGENTIHOOKS_SWARM_URL` when a ledger address is known; with a NATS address also `AGENTIHOOKS_BUS=nats` and `AGENTIHOOKS_BUS_URL`, and with a bus grant `AGENTIHOOKS_BUS_CREDENTIALS`, `AGENTIHOOKS_BUS_BIND=1` and `AGENTIHOOKS_BUS_SWARMS` |
| `swarm_url` | the ledger address the hive reaches |
| `ca_pem` | the ledger CA |

| Flag | Default | Meaning |
|---|---|---|
| `--path` | `k8s/agentihooks-hive-<label>` | the record under the `secret` mount that the hive's ExternalSecrets read |
| `--like` | none | a working hive's record; the hive URL, NATS address, ledger address and CA are copied from it; with `--lan` only the NATS address and CA |
| `--url` | from `--like`, or the LAN setting with `--lan` | the hive endpoint the new hive reaches for `hive refresh`; required without `--like` |
| `--swarm-url` | from `--like`, or the LAN setting with `--lan` | the ledger address the new hive reaches |
| `--lan` | off | the new hive is on the cluster LAN: the hive endpoint and the ledger address come from `AGENTIHOOKS_HIVE_LAN_URL` and `AGENTIHOOKS_HIVE_LAN_LEDGER_URL` instead of `--like`; `--url` and `--swarm-url` still win |
| `--bus-url` | from `--like`, else the hub signer record when `AGENTIHOOKS_NATS_SIGNER` is set | the NATS address the new hive reaches |
| `--swarm` | every swarm | a swarm the member's bus credential reaches; repeat for several. Applies only when the signer record already holds its member swarm listing (below) |

With `AGENTIHOOKS_NATS_SIGNER` set and that signer record already holding its member swarm listing (`agentihooks hive
scope` writes it), the new member is listed there with its swarms, the credential carries `AGENTIHOOKS_BUS_SCOPED=1`,
and the invite force syncs the ExternalSecret `AGENTIHOOKS_NATS_SIGNER_SYNC` (namespace/name, default
`agentihooks-swarm/agentihooks-swarm-nats-signer`). The success line then ends `requested a sync of the signer record
<target>`, or `could not force the sync of <target> (<reason>), so hive join sees it at the next refresh`; a failed
sync never fails the invite. Without the listing the invite refuses before minting a member and names `agentihooks
hive scope`, which adds the listing on the hub.

Success prints `invited hive member <id> as <label>; OpenBao secret/<path>: wrote <keys> (<n> keys total)`, with key
names only. A rerun on the same record revokes the member the record held before and adds `revoked the previous member
<id>`. When the OpenBao write fails the new member is revoked and the command exits with the error. A `--like` record
that is empty or missing, or no hive URL from `--url` or `--like`, refuses before any member is minted. So does `--lan`
with an address neither set nor passed: `a LAN invite needs AGENTIHOOKS_HIVE_LAN_URL or --url`.

The pod reads the new credential only after its ExternalSecrets sync and the worker hive Deployment restarts:

```bash
kubectl -n <namespace> annotate externalsecret --all force-sync=$(date +%s) --overwrite
kubectl -n <namespace> rollout restart deployment -l app.kubernetes.io/component=worker-hive
```

## Give a hive made before the rule its code

```bash
agentihooks hive code-names --dry-run   # every change, nothing written
agentihooks hive code-names
```

Run it on the workstation. Each hive still named `swarm-hive-NNN` or `swarm-master` gets a code once, in its registry
record, its member record, the machine map and its saved herdr entry, which `herdr machine rename` changes in place. The
hive keeps its id, its login, its release, namespace, home folder and OpenBao record; those carry the old name, which
the record keeps as `made_as`. So `hive remove`, `hive invite`, `hive revoke`, `hive end-logins` and the rollout halt
alarm still find the hive, by its code or by its old name. A rerun finishes a run that stopped half way with the same
codes, and prints `every hive already has its code` when nothing is left.

On a joined machine that has herdr entries of its own, run the same command there after the workstation: it changes only
that machine's herdr entries, to the codes the registry already holds.

The fresh session check `hive-code-names` and `python -m scripts.hive.code_names` fail while any live hive, any row of
the page or any saved herdr entry carries an old name, or a saved herdr entry carries a code no hive has. Such an entry
had a counted name no record knew: `herdr machine rename <id> --label <code>` gives it the name its hive has on the page.

## Join a machine under the one hive rule

`hive add` holds the [one hive rule](reproducible-hive.md#one-machine-one-hive) for machines it joins: it names a host
from the machine map, reusing the name it gave that host before, and refuses a second label on a host herdr already
saves ([Hives](../pillars/hives.md)).

## Time a run from namespace to a healthy engineer

`scripts/packaging/hive-reproduce.sh` runs the invite path against a namespace ArgoCD already synced and records the
wall time of every step up to the first healthy engineer: an engineer working on the new hive whose join report grades
`complete` or `partial`. Run it on the workstation from an agentihooks checkout, with the same settings as `hive
invite` and `kubectl` reaching the cluster:

```bash
scripts/packaging/hive-reproduce.sh <label> [<namespace>]
```

`<namespace>` defaults to `agentihooks-hive-<label>`; pass the hive name for a hive `hive create` made, whose namespace
is its name. It refuses at once unless a swarm has `hive-placement=on`, and fails if the namespace does not exist.

| Step | Done when |
|---|---|
| `namespace` | the namespace lists at least `HIVE_EXTERNAL_SECRETS` ExternalSecrets |
| `invite` | `hive invite <label> --path <record> --like <like record>` printed a member id |
| `secrets synced` | after a forced sync, every ExternalSecret in the namespace is Ready |
| `pod ready` | after a rollout restart, the worker hive pod is Ready |
| `heartbeat` | the member's hive registry record is live |
| `engineer working` | an agent that is not a master works on the member's hive |
| `join report` | a join report on the hive grades `complete` or `partial` |

Each step prints `hive-reproduce: <step> after <seconds>s: <detail>`. At the end it prints a table of every step with
its UTC time, the seconds it took and the seconds since the start. A step past its limit prints `hive-reproduce:
<step> after <seconds>s: timed out: <reason>` and the table so far, and exits 1. The outcome line, `healthy engineer
after <seconds>s` or `failed at <step>`, is written only to `HIVE_TIMING_FILE`.

A failure outside a timed wait exits at once with no table: a missing namespace (the `kubectl get namespace` error),
an invite that refuses or prints no member id (`hive-reproduce: hive invite printed no member: <output>`), and a
failed forced sync or rollout restart (the `kubectl` error).

| Setting | Default | Meaning |
|---|---|---|
| `HIVE_RECORD` | `k8s/agentihooks-hive-<label>` | the OpenBao record the invite writes |
| `HIVE_LIKE` | `k8s/agentihooks-swarm-workstation-hive` | the record the invite copies |
| `HIVE_EXTERNAL_SECRETS` | `4` | the ExternalSecrets the namespace must hold and sync |
| `HIVE_STEP_TIMEOUT_S` | `900` | the limit of every step but `engineer working` |
| `HIVE_ENGINEER_TIMEOUT_S` | `1800` | the limit of `engineer working` |
| `HIVE_TIMING_FILE` | none | a file each run appends to: one line with the UTC time, the label and the outcome, then the step table |
| `HIVE_PYTHON` | `python3` | the interpreter that reads the swarm's keys; it must import agentihooks |
| `HIVE_KEEP` | `no` | `yes` keeps the invited member when the script exits |
| `HIVE_REMOVE_WAIT_S` | `300` | the `--wait` passed to `hive remove` |

When the script exits after its invite, on success or failure, it runs `hive remove <member> --label <label> --path
<record> --wait <HIVE_REMOVE_WAIT_S>` on the member it invited, unless `HIVE_KEEP=yes`. That is the full
[remove](reproducible-hive.md#remove-a-hive): it drains the hive's agents, then deletes the member, the herdr entry and its `known_hosts`
line, the registry records and the OpenBao record, and opens a pull request into the GitOps repository's `dev` deleting the hive's manifests. Where
the repository refuses auto merge, the remove also waits for that pull request's checks and merge, each up to 1800
seconds, so the exit can take longer than `HIVE_REMOVE_WAIT_S`. A failed remove prints
`hive-reproduce: hive remove <member> failed; run agentihooks hive remove <member> --label <label>`; add `--path
<record>` when `HIVE_RECORD` is not the default. Set `HIVE_KEEP=yes` to keep the hive after a timing run:

```bash
HIVE_KEEP=yes HIVE_TIMING_FILE=~/hive-timing.log scripts/packaging/hive-reproduce.sh swarm-hive-002 swarm-hive-002
```

Record the `healthy engineer after <seconds>s` line and the step table from the timing file as the wall time of the
run. The timer starts when the script starts, with the namespace already created by ArgoCD from the hive's GitOps
values.

## Check by hand

```bash
agentihooks hive list                  # every hive, its state and agents
agentihooks hive show <id>             # repos, slots and heartbeat
kubectl -n <name> describe pod
kubectl -n <name> describe externalsecret
kubectl -n <name> logs deploy/<name>-agentihooks-swarm-worker-hive | grep worker-hive:
```

