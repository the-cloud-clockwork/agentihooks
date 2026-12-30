---
title: Docker sidecar for CI runners
parent: Reference
nav_order: 105
---

# Docker sidecar for CI runners

The image `ghcr.io/the-cloud-clockwork/agentihooks-ci-docker` runs Docker beside a CI runner and keeps what Docker
writes in memory: a job's images, layers and containers never need to reach the drive, because they are gone when the
pod ends. It is Docker's own `dind` image with three additions. It is one part of the
[CI platform](../getting-started/ci-platform.md).

## Why

Docker inside a job mounts its own layers. Each time one of them is unmounted, the kernel first saves every unsaved file
of the file system it lies on. In a pod that is the drive of the machine, with the files of all other jobs. The
[box settings](ci-box-settings.md) cannot change that, because the mounts belong to the job's Docker.

## What it adds

| Addition | Switch | What it does |
|---|---|---|
| a disk of its own | `DOCKER_OWN_DISK=1`, or the machine's name in `DOCKER_OWN_DISK_NODES` | puts Docker's data on an ext4 disk without a journal, a sparse file in the data root, so an unmount saves that disk only |
| volatile layers | `DOCKER_OVERLAY_VOLATILE=1` | starts a second `dockerd` of the same release, with a small patch that mounts layers `volatile`, so an unmount saves nothing |
| a dropped disk | on with the disk; `DOCKER_DISK_DROP=0` turns it off | on `SIGTERM` shuts the disk's file system down before Docker ends, so the end of a pod saves nothing |

Without any switch the image starts Docker as Docker's image does.

It also holds the runner's own Node in `/home/runner/externals`, because Docker mounts that folder into every job that
names a `container:` and reads it from its own file system.

## Use it

Start from the tested example
[docker.yaml](https://github.com/the-cloud-clockwork/agentihooks/blob/dev/deploy/helm/agentihooks-ci-runners/examples/docker.yaml)
of the chart [`ci-runners`](ci-runners.md).

- The sidecar is privileged. Only jobs you trust may run beside it.
- Volatile layers need the classic image store, `--feature=containerd-snapshotter=false`, and the disk of its own.
- Give the sidecar enough memory: unsaved layers count against it. An image pull of about 1 GB needs 5 GiB, builds of
  several GB need 8 GiB.
- With the classic store Docker's built-in builder refuses builds for several platforms, provenance, and cache exports
  other than `inline`. A job that needs one sets up a builder of its own.
- A runtime inside a job's container, such as kind, k3s or a buildx builder, mounts its own layers and still saves the
  sidecar's disk. That disk belongs to one pod, so other jobs do not notice.

| Setting in `env` | Default | Meaning |
|---|---|---|
| `DOCKER_OWN_DISK` | off | `1` turns the disk on |
| `DOCKER_OWN_DISK_NODES`, `NODE_NAME` | none | a list of machine names separated by spaces, and the name of this one; the disk is on when it is listed |
| `DOCKER_OVERLAY_VOLATILE` | off | `1` mounts layers volatile, on the disk only |
| `DOCKER_DISK_SIZE` | `100G` | size of the sparse file, which bounds what a job can store |
| `DOCKER_DISK_MOUNT_OPTIONS` | `noatime,nobarrier,noauto_da_alloc,noinit_itable,discard` | mount options of the disk |
| `DOCKER_DISK_DROP` | `1` | `0` lets Docker end by itself and saves the disk |

## What proves it

A change of `docker/ci-docker` on `dev` builds the image, runs the scripts in `docker/ci-docker/prove` against it and
publishes it only when all pass: containers that restart and take files, builds, a kind cluster, a database that keeps
its rows over a kill, large images in sidecars of two sizes, and counters that show that nothing forced a write to the
machine and that the end of a pod writes nothing.

Measured on the pods of one runner set, 43 with volatile layers against 202 without: the median pod sent 420 MB to the
drive instead of 585. A job that only pulls and runs an image fell from 572 MB to 2 MB; a job that starts k3s did not
change.

## Versions

The tag names the Docker release, the runner release and the start of the SHA-256 of the Dockerfile, so an image never
changes under its tag:

```bash
bash docker/ci-docker/tag.sh   # 29.9.0-2.338.2-16c6232a33b4
```

Use the image whose runner release is the one of your runner image, because a job container starts the Node of the
sidecar.

To raise the Docker release, change it in all four places of the Dockerfile. The build stops when the patch no longer
applies or when the two daemons do not have the same version. Then change the tag in
`deploy/helm/agentihooks-ci-runners/examples/docker.yaml`; a test compares them.
