---
title: CI lab node cache
parent: Reference
nav_order: 91
---

# CI lab node cache

The lab chart runs `ci-lab-node-cache`, a DaemonSet that keeps a bare agentihooks mirror
and a uv dependency cache on each eligible CI node. Its `prepare` init container pulls the
worker image and creates the cache directories; the `warm` container refreshes them. The
host directory survives pod replacement on that node. A new or replaced node starts with
its own cache; this is neither a shared volume nor a backup.

This delivery prepares the caches and records the last successful fetch. The
[worker Deployment](ci-lab.md#worker-deployment) mounts `git` and `uv` read only, and its pod
store borrows the node mirror's objects, so a worker reports a git hit for a head the node mirror
holds without fetching it. The scheduler sets `ci_lab_mirror_age_seconds` from the `fetched-at`
stamp this DaemonSet writes when the scheduler's `CI_LAB_GIT_MIRROR` is this mirror, and a worker
with `CI_LAB_NODE_NAME` sets `ci_lab_node_mirror_age_seconds{node}` from the same stamp on its node,
as the [metric contract](ci-lab.md#metrics) lists; the DaemonSet itself exposes no metrics endpoint.

## Placement and security

The chart's `nodeCache.nodeSelector` selects the home lab CI pool through its `node-pool`
and `workload=ci` labels, under the deployment's label domain. Both must match. It tolerates
the deployment's `remote=oci` and `workload=ci` taints with `operator: Equal`, and `lab-seat`
with `operator: Exists`, all with `effect: NoSchedule`. The selectors are Helm values;
the tolerations are template settings. Inspect their exact keys and values in the
rendered chart or running DaemonSet:

```bash
kubectl -n ci-lab get ds ci-lab-node-cache \
  -o jsonpath='{.spec.template.spec.nodeSelector}{"\n"}{.spec.template.spec.tolerations}{"\n"}'
```

The warmer runs as UID and GID 1001 by default, with `runAsNonRoot`, `RuntimeDefault`
seccomp, all capabilities dropped, no privilege escalation and a read only root
filesystem. Service account token mounting and service links are disabled. It writes only
to the cache mount and an `emptyDir` at `/tmp`; its `HOME` is `/tmp`.

The `prepare` init container overrides UID and GID to root and keeps only `CHOWN` so it can
create `/cache/git` and `/cache/uv` and hand those directories to the configured UID. It
also has a read only root filesystem and no privilege escalation. Both containers use the
same digest-pinned `worker.pinnedImage` with `imagePullPolicy: Always`, and both use the node cache resource
settings. Pulling the image during init prepares the node's image cache; it does not make
an independently scheduled worker wait for the image pull or for cache warming.

## Configuration

The deployment repository owns `k8s/charts/ci-lab`. Change its values through the deployment
pull request and CI process. The DaemonSet is included in the chart without a separate
enable flag.

| Helm value | Shipped setting | Effect |
|---|---|---|
| `mirror.intervalSeconds` | `60` | Sleep after each refresh attempt, including a failed attempt |
| `nodeCache.path` | Deployment host cache root in `values.yaml` | `DirectoryOrCreate` hostPath mounted at `/cache`; discover the actual path below |
| `nodeCache.uid` | `1001` | UID and GID of the warmer and owner assigned to `git` and `uv` by init |
| `nodeCache.nodeSelector` | Home lab CI pool, `workload=ci` | Both placement labels must match |
| `nodeCache.resources.requests.cpu` | `100m` | CPU request for each container |
| `nodeCache.resources.requests.memory` | `192Mi` | Memory request for each container |
| `nodeCache.resources.limits.cpu` | `"1"` | CPU limit for each container |
| `nodeCache.resources.limits.memory` | `1Gi` | Memory limit for each container |
| `worker.pinnedImage` | `ghcr.io/the-cloud-clockwork/agentihooks-ci-lab-worker@sha256:341e6db5b9f74fadb40d39e32acf7b0d2abeb3fa9ef1c7e882335d2532609d0a` | One pinned image used by workers, init and the warmer; the chart owns the current digest |
| `scheduler.repository` | `https://github.com/the-cloud-clockwork/agentihooks.git` | Git remote fetched by the warmer |

Read the deployed host path without dumping container environment values:

```bash
kubectl -n ci-lab get ds ci-lab-node-cache \
  -o jsonpath='{.spec.template.spec.volumes[?(@.name=="cache")].hostPath.path}{"\n"}'
```

For example, save this override as `ci-lab-cache.example.yaml` in your deployment checkout.
`/var/cache/ci-lab` is an example override, not the chart's default host path. Placement and
the worker image inherit the chart's home lab selector and current `worker.pinnedImage`:

```yaml
mirror:
  intervalSeconds: 90
nodeCache:
  path: /var/cache/ci-lab
  uid: 1001
  resources:
    requests:
      cpu: 100m
      memory: 192Mi
    limits:
      cpu: "1"
      memory: 1Gi
scheduler:
  repository: https://github.com/the-cloud-clockwork/agentihooks.git
```

Render only the cache objects for inspection:

```bash
helm template ci-lab k8s/charts/ci-lab --namespace ci-lab \
  -f ci-lab-cache.example.yaml --show-only templates/node-cache.yaml \
  > node-cache.rendered.yaml
```

The output contains the `ci-lab-node-cache` ConfigMap and DaemonSet. The ConfigMap carries
`warm-node-cache.sh` at the read only `/scripts` mount. A script checksum on the pod
template rolls pods when the script changes. Changing the host path selects a different
node directory; it does not migrate an existing cache. The ownership command changes the
two cache directories only, so changing `nodeCache.uid` does not recursively repair files
already owned by the previous UID.

## Refresh behavior

The warmer calls `warm-node-cache.sh /cache "$REPOSITORY" /tmp` immediately, then sleeps
for `INTERVAL_SECONDS`, supplied by `mirror.intervalSeconds`. The elapsed time between
refresh starts is the work duration plus this sleep. A failed script prints
`node cache refresh failed` and the loop tries again after the sleep.

| Container path | Contents |
|---|---|
| `/cache/git/agentihooks.git` | Bare repository; on the host, `git/agentihooks.git` under `nodeCache.path` |
| `/cache/git/agentihooks.git/fetched-at` | Epoch seconds of the last successful fetch |
| `/cache/git/.warm.lock` | Exclusive lock held during a refresh pass |
| `/cache/uv` | uv cache; the script sets `UV_CACHE_DIR` to this directory |
| `/cache/uv/warmed-lock` | Blob IDs of dev's requirements lock, excludes file and constraints file, in that order and separated by spaces, then the version of the uv that installed them, for the last uv installation that succeeded; `none` stands for an absent excludes or constraints file |
| `/cache/uv/heads/<digest>` | The uv cache of one refused head's lock, with its own `warmed-lock`; see [Loads for refused heads](#loads-for-refused-heads) |
| `/tmp/warm-uv` | Disposable venv and requirements used for warming; removed after a successful install |

Each pass first takes a nonblocking exclusive `flock` on `git/.warm.lock`. When another
pass holds it, the script prints `node cache refresh skipped: another run holds the cache lock`
and exits successfully. While holding the lock, it removes stale `*.lock` files inside the
mirror before fetching. The cache lock stays outside the mirror and is retained throughout
uv warming, so overlapping warmer runs cannot remove each other's active Git locks.

The pass initializes the bare mirror only when its `HEAD` file is absent, sets
`remote.origin.url` from `scheduler.repository`, then runs:

```bash
git -C /cache/git/agentihooks.git fetch --prune --quiet origin \
  '+refs/heads/*:refs/heads/*' '+refs/pull/*/head:refs/pull/*/head'
```

Both forced refspecs track branch updates and pull request heads, including rewritten
heads; `--prune` removes stale destination refs. After a successful fetch the script writes
`fetched-at.tmp` and renames it to `fetched-at`, then prints `mirror fetched`. A failed
fetch exits the script before uv warming and leaves the last successful stamp unchanged.
The timestamp measures git freshness, independently of whether uv warming succeeds.

The script reads the blob IDs of `.github/test-requirements.lock`, `.github/test-excludes.txt`
and `.github/test-constraints.txt` from `refs/heads/dev`; together with `uv --version` they are the warm key. The warmer runs the
uv of the image's `/opt/agentihooks-venv`, the one a worker reads the cache with: another uv version may keep its
cache in other folders, and a worker then finds no package in it.
When the lock exists and the key differs from `uv/warmed-lock`, it extracts the lock and dev's
`pyproject.toml`, creates a venv with `uv venv`, and runs `uv pip install` of the project's `dev`
and `all` extras constrained by the lock, the install a
[head venv build](ci-lab.md#head-venv-builds) repeats offline. If dev also contains `.github/test-excludes.txt`, it passes that extracted file
with `--excludes`. Only a successful install removes the scratch venv and writes the
key to `warmed-lock`.

| Condition | Result |
|---|---|
| Dev has no requirements lock | `uv cache skipped: dev has no .github/test-requirements.lock`; the pass succeeds after fetching git |
| Key matches `warmed-lock` | `uv cache current for lock <blob>`; no venv or install |
| Any of the three files changed and install succeeds | `uv cache warmed for lock <blob>`; subsequent passes skip the install |
| Venv creation or dependency installation fails | No new `warmed-lock`; the loop retries on the next pass while retaining the successful git fetch stamp |

A change of the lock, the excludes file or the constraints file on dev triggers another
install. The install itself reads the lock and the excludes; the constraints reach it through
the lock. A worker image with another uv version triggers one, any other image change does not. The worker image must
provide git, flock, uv and a Python version compatible with the dev lock; the script sets no
Python version option and does not validate every cached artifact on a marker hit.

## Loads for refused heads

After each refresh the warm loop runs `python -m scripts.ci_lab.head_cache /cache/uv`, which loads the packages of
heads the lab [refused](ci-lab.md#a-head-whose-packages-the-cache-lacks) because this cache lacks them. It needs
`CI_LAB_SCHEDULER_URL` and `CI_LAB_NODE_NAME`, and does nothing until `warmed-lock` exists.

| Call to the scheduler port | Meaning |
|---|---|
| `GET /loads?node=<node>` | `wanted`: each load this node has not answered, with its lock, excludes and dependency lists. `keep`: the digest of every lock whose folder stays |
| `POST /loads` with `node`, `load`, `digest` and `loaded` | This node loaded it (`true`) or could not (`false`); `404` when no such load is open |

Each load fills `/cache/uv/heads/<digest>`, where the digest is the sha256 of the lock followed by the excludes, the
key of the [head's venv](ci-lab.md#head-venv-builds). The folder starts as hard links to dev's cache, so it takes only
the space of what the head adds, and ends with a `warmed-lock` of its own. Dev's files, its `warmed-lock` and the
readiness probe do not change. A folder no load keeps is removed on the next pass.

The cache is shared by every worker of the node, so a load takes nothing from a branch but text:

- Only heads of the repository are asked for, never a fork's; the scheduler decides that.
- The lock may hold only `name==version` lines with a marker, the excludes only names, and a dependency may name no URL
  or path. Any other line fails the load before uv starts.
- uv runs with `--no-config`, `--no-sources` and `--only-binary :all:` on a `pyproject.toml` written from the dependency
  lists alone, so no table, index or build hook of the branch is read and nothing is built.

A load that fails prints `load <head>-<try> failed: <reason>` and leaves no folder. One that ends prints
`load <head>-<try> done: uv/heads/<digest>`. A package that has no wheel for the worker's Python cannot be loaded, so
the head stays refused until dev carries it.

## Semgrep rule packs

`python -m scripts.ci_lab.rule_packs /cache/git` keeps the registry packs the
[baseline scan](grader-gate-steps.md) names, `p/ci`, `p/secrets` and `p/python`, in `/cache/git/semgrep`. Every worker
mounts `/cache/git` read only, so a scan reads them with no network. The packs' licence, the Semgrep Rules License,
allows no distribution, so they go in no image.

| Path under `/cache/git/semgrep` | Contents |
|---|---|
| `ci`, `secrets`, `python` | The sha256 of that pack's current file |
| `<sha256>.yml` | One pack, whole |

A pack is fetched again an hour after its last fetch. An answer without rules, or no answer, prints
`rule pack <name> was not renewed: <reason>`, keeps the current pack and is tried again on the next pass. A replaced
pack stays a day for the scans that still read it.

A static step of the lab gets the folder as `CI_LAB_RULE_PACKS`. `.github/scripts/semgrep-parallel.sh` then reads each
`p/` name of `CONFIGS` from it and prints its sha256. It fails with
`The node cache holds no whole Semgrep rule pack p/<name>` when the pack is missing or has another sum. On GitHub the
variable is unset and the scan reads the registry, so a verdict of the lab can trail a registry change by an hour.

## Verify every node

After CI deploys the chart, compare the eligible node count with the DaemonSet and check
pod placement:

```bash
selector=$(kubectl -n ci-lab get ds ci-lab-node-cache -o json \
  | jq -r '.spec.template.spec.nodeSelector | to_entries | map(.key + "=" + .value) | join(",")')
kubectl get nodes -l "$selector" -o name | wc -l
kubectl -n ci-lab get ds ci-lab-node-cache
kubectl -n ci-lab get pods -l app.kubernetes.io/component=node-cache -o wide
```

`DESIRED` must match the eligible CI node count. `CURRENT`, `READY`, `UP-TO-DATE` and
`AVAILABLE` must reach that count for a completed rollout. The readiness probe compares
`uv/warmed-lock` with dev's three files in the mirror, so a pod is Ready once dev's packages are warm; it
says nothing of a later failed fetch or of the loads of refused heads.

Select a cache pod on each eligible node and run these read only checks, replacing the
example pod name with that pod's name:

```bash
cache_pod=ci-lab-node-cache-example
kubectl -n ci-lab logs "$cache_pod" -c prepare
kubectl -n ci-lab logs "$cache_pod" -c warm --tail=80
kubectl -n ci-lab exec "$cache_pod" -c warm -- sh -ec '
  test -f /cache/git/agentihooks.git/HEAD
  git -C /cache/git/agentihooks.git rev-parse --is-bare-repository
  cat /cache/git/agentihooks.git/fetched-at
  for path in test-requirements.lock test-excludes.txt test-constraints.txt; do
    git -C /cache/git/agentihooks.git rev-parse --verify --quiet "refs/heads/dev:.github/$path" || echo none
  done
  cat /cache/uv/warmed-lock
'
```

Expect `true`, a recent epoch fetch stamp, three lines and then one line with the same three
values and the uv version. A missing `warmed-lock` fails the command; a different value means the current dev files
have not finished warming. If dev intentionally has no lockfile, verify the explicit skip log instead.
Keep the node counts and per-node checks as delivery evidence. These checks establish
cache preparation, not a worker cache hit or a scheduler metric sample.

The platform's `tests/unit/ci_lab/test_node_cache.py` checks the rendered hostPath,
placement, security, resources, worker image init and interval override. Its fake git and
uv cases cover one-time mirror initialization, both refspecs, fetch stamp preservation
on failure, warming once per change of the three files, optional excludes and missing locks. Run these through
the deployment repository's CI; a green fake-tool run does not establish live cache warmth.

## Troubleshooting

| Symptom | Check and action |
|---|---|
| Fewer desired pods than CI nodes | Compare both `nodeCache.nodeSelector` keys and values with node labels; inspect the rendered chart for the exact label domain |
| Pending or init failing | Read pod events, node taints, requests and limits, worker image pull status and hostPath permissions; `prepare` needs its restricted root/CHOWN operation to succeed |
| `node cache refresh failed` and old or absent fetch stamp | Read the preceding git error; check repository access, DNS, egress and mirror ownership. Repair deployment configuration through its pull request process |
| `mirror fetched` but no current `warmed-lock` | Read the uv error. For example, Python 3.12 cannot install a lock dependency requiring Python 3.13. Fix the worker image or dev lock through its owning repository and deploy it |
| Pod is not Ready | Its `warmed-lock` is not dev's current key. Read the warm container's log for the uv error |
| `the loads of refused heads were not read` | The scheduler port gave no answer. Check the scheduler pod and that its network policy admits the node cache pods to port 8800; heads stay refused meanwhile |
| `load <head>-<try> failed` | Read the reason after it: a lock line that is no pinned package, a package with no wheel, or a network error, which the second try may pass |
| Warmer reports current after an excludes-only change | Compare the second value of `warmed-lock` with dev's excludes blob in the node mirror; an old fetch stamp means the change has not reached the mirror |
| Errors after changing the UID or cache path | Existing nested files keep their old ownership, and another host path starts another cache; plan the deployment change accordingly |
| Worker still misses git or no mirror age sample appears | This DaemonSet neither mounts worker volumes nor exports the scheduler series. Check the worker's read only mounts and git hit counter in [Worker Deployment](ci-lab.md#worker-deployment); the scheduler sets the mirror age series only from a whole number `fetched-at` stamp under its own `CI_LAB_GIT_MIRROR`, and a worker sets the node series only with `CI_LAB_NODE_NAME` and the same kind of stamp under its mounted mirror |
