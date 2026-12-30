---
title: CI Platform
nav_order: 8
parent: Getting Started
permalink: /docs/getting-started/ci-platform/
---

# CI Platform

A swarm of agents pushes far more changes than a team of people, and each one asks for CI. This guide sets up GitHub
Actions runners on your own Kubernetes machines that keep up with it: throwaway runner pods, machines that hold nothing
but CI, and settings that keep job files out of the drive.

## What exists today

| Part | Where it comes from | State |
|---|---|---|
| Runner controller | GitHub's own Actions Runner Controller chart | ready, maintained by GitHub |
| [Runner sets](../reference/ci-runners.md) with a network rule and a refusal of outside jobs | the chart `ci-runners` from this repository, on GitHub's chart | published |
| [CI box settings](../reference/ci-box-settings.md) | the chart `ci-box-settings` from this repository | published; runs on six machines |
| Saving in drive writes | the box settings, and Docker layers kept in memory | from 45 TB a day to a rate of 8 TB on six machines, measured over an hour |
| [Docker inside jobs](../reference/ci-docker.md), kept in memory too | the image `agentihooks-ci-docker` from this repository | published; the same patch runs on the six machines |
| [CI lab](../reference/ci-lab.md) | this repository | its chart is not published |

## What you need

- A Kubernetes cluster with at least one machine that runs only CI. For the box settings: k3s with containerd 2,
  systemd, Debian or Ubuntu, and `/` on ext4. On other systems, leave out steps 5 and 6.
- Helm 3.8 or later and `kubectl` with administrator rights.
- An owner of the GitHub organisation or repository who can create a GitHub App.

## 1. Create the GitHub App

Create and install a GitHub App as GitHub's guide
[Authenticating ARC to the GitHub API](https://docs.github.com/en/actions/how-tos/manage-runners/use-actions-runner-controller/authenticate-to-the-api)
describes. Put its app id, installation id and key file in a Kubernetes Secret in the namespace `ci-runners`, with the
key names that guide gives.

## 2. Label and taint the CI machines

The label brings CI to the machines, the taint keeps everything else away:

```bash
kubectl label node <machine> example.com/node-pool=ci
kubectl taint node <machine> example.com/workload=ci:NoSchedule
```

Use your own domain in place of `example.com`, and the same names in every values file below.

## 3. Install the runner controller

```bash
helm upgrade --install arc oci://ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set-controller \
  --version <arc version> --namespace ci-controller --create-namespace
```

The controller and the runner sets must have the same version. The one of the runner sets stands in the `Chart.yaml` of
`ci-runners`.

## 4. Install a runner set

One release of the chart `ci-runners` is one set, and `runnerScaleSetName` is the name a job writes in `runs-on`. Start
from the tested example,
[small.yaml](https://github.com/the-cloud-clockwork/agentihooks/blob/dev/deploy/helm/agentihooks-ci-runners/examples/small.yaml),
as `runners.yaml`. Change the address of your organisation, the name of the Secret from step 1, the label and the taint
from step 2, and the sizes.

```bash
helm upgrade --install ci-small oci://ghcr.io/the-cloud-clockwork/charts/ci-runners \
  --version <version> --namespace ci-runners -f runners.yaml
```

Run one test job with `runs-on: ci-small`. Give a set a memory request that matches what its jobs use, because the box
settings need free memory. Make one set per size of job rather than one large set. For jobs that use Docker, add a
second set from
[docker.yaml](https://github.com/the-cloud-clockwork/agentihooks/blob/dev/deploy/helm/agentihooks-ci-runners/examples/docker.yaml).

Never let a pull request from outside your organisation run on these runners. The example ends such a job
[before its first step](../reference/ci-runners.md#the-refusal-of-outside-jobs). A public repository also needs a rule in
every workflow that sends such a job to GitHub's own machines.

The workflows of AgentiHooks itself name the runner sets of its maintainers and a list of trusted accounts. The jobs of
a fork run on GitHub's machines, and no setting changes that yet.

## 5. List one machine for the box settings

Write `box-settings.yaml` with the machine turned off:

```yaml
nodes:
  <machine>:
    enabled: false
refusedNodes:
- <control plane machine>
nodeSelector:
  example.com/node-pool: ci
tolerations:
- key: example.com/workload
  operator: Equal
  value: ci
  effect: NoSchedule
```

```bash
helm upgrade --install ci-box-settings oci://ghcr.io/the-cloud-clockwork/charts/ci-box-settings \
  --version <version> --namespace kube-system -f box-settings.yaml
```

Its pod turns Ready without a change on the machine. Which versions exist is under
[Versions](../reference/ci-box-settings.md#versions).

## 6. Turn it on, read the numbers, then the next machine

Follow [One machine, step by step](../reference/ci-box-settings.md#one-machine-step-by-step): empty the machine, set
`enabled: true`, rehearse a power cut, and compare its numbers with the day before. Add
[`keepFree` and `podDisk`](../reference/ci-box-settings.md#three-options-for-a-machine) once that works. Go on with the next machine only
when the first one is better and its jobs are no slower. `enabled: false` puts a machine back.

## Keep it in git

Keep one values file per chart in your own repository and let CI or a GitOps controller install them, so an upgrade is a
change of one version. Pin exact versions. Raise the box settings by hand and one version at a time, because a new
version can restart the k3s agent of every machine that is on.
