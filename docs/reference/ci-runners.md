---
title: CI runner sets
parent: Reference
nav_order: 104
---

# CI runner sets

The chart `ci-runners` installs one set of throwaway GitHub Actions runners on Kubernetes. It passes its values to
GitHub's own chart `gha-runner-scale-set` and adds a network rule, a refusal of jobs from outside the repository and a
quota. It is one part of the [CI platform](../getting-started/ci-platform.md).

## What it adds

| Object | When | What it does |
|---|---|---|
| NetworkPolicy `<set>-egress` | `egress.enabled`, on by default | a job reaches the cluster DNS and ports 80 and 443 of the public internet; private ranges, the cloud metadata address and the cluster are denied, and nothing reaches the pod |
| ConfigMap `refuse-outside` | `refuseOutside.create` | holds the hook that refuses jobs from outside |
| ResourceQuota | `resourceQuota.create` | bounds what all pods of the namespace may request |

The network rule works only with a network plugin that enforces NetworkPolicy. k3s does.

## The refusal of outside jobs

A runner calls the script named in `ACTIONS_RUNNER_HOOK_JOB_STARTED` before the first step of each job. The script reads
the event of the job:

| Event | Answer |
|---|---|
| a pull request, or a workflow run, whose code is in the repository | the job runs |
| one from a fork, or from a deleted fork | refused |
| a comment on a pull request of a public repository | asks the GitHub API where the code comes from |
| a comment on a pull request of a private repository | runs when the repository has no forks |
| a push, a schedule, a dispatch or a merge group | the job runs |
| an event it cannot read | refused |

A refused job shows an error titled `Refused by these runners`. The script ends the runner itself, so no later step runs.
It is the last line of defence: a workflow should send outside pull requests to GitHub's own machines, or the refused
job never ends green.

`examples/docker.yaml` is a set for jobs that use Docker, with the [Docker sidecar](ci-docker.md).

The runner image needs `bash`, `curl` and `jq`. GitHub's own image has them. The set mounts the ConfigMap and names the
script, as `examples/small.yaml` does; `refuseOutside.create` alone changes nothing for a job.

## Several sets in one namespace

Give each set a release of its own. One of them sets `refuseOutside.create` and `resourceQuota.create`; the others mount
the same ConfigMap. Add up every set at its `maxRunners` for the quota. When a pod does not fit the quota, its runner is
not created until another one ends.

## Values

| Value | Default | Meaning |
|---|---|---|
| `gha-runner-scale-set` | none | The values of GitHub's chart: the address, the Secret of the GitHub App, `runnerScaleSetName`, the ceilings and the pod |
| `egress.enabled` | `true` | Whether the network rule exists |
| `egress.deny` | private, shared, loopback, link local and multicast ranges | Ranges a job cannot reach. Add the public addresses of your own machines |
| `egress.ports` | 80, 443 | TCP ports a job reaches outside those ranges. An empty list fails the render |
| `egress.annotations` | none | Annotations of the network rule |
| `refuseOutside.create` | `false` | Whether this release creates the ConfigMap |
| `resourceQuota.create`, `.name`, `.hard` | `false`, `ci-runners`, none | The quota of the namespace |

A list in your values replaces the whole list of GitHub's chart, so write the runner container in full.

## Versions

The chart is published as `oci://ghcr.io/the-cloud-clockwork/charts/ci-runners` on the two channels of the
[box settings](ci-box-settings.md#versions). Pin one exact version.

Raise a version without losing jobs: render the old and the new version with your values and compare them. A changed pod
template makes the controller replace the set's idle runners; running jobs end on the old pod.

```bash
helm template ci-small oci://ghcr.io/the-cloud-clockwork/charts/ci-runners \
  --version <version> --namespace ci-runners -f values.yaml
```

Uninstalling a release deletes the set and its runners. Move a set to another chart or tool by keeping the release name,
the namespace and the values: the objects then stay the same objects.
