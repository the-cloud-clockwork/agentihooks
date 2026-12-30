---
title: CI box settings
parent: Reference
nav_order: 102
---

# CI box settings

The chart `ci-box-settings` keeps the throwaway files of CI jobs in memory while memory is free, so a CI machine
writes less to its drive, and lets the machine heal itself after a power cut. It is one part of the
[CI platform](../getting-started/ci-platform.md). A box is one machine of the cluster that runs CI jobs and nothing
else.

## What is proven

- Six machines run with these settings. In 24 hours they wrote 45.4 TB before, and 10.2 TB in the first whole day with
  everything below turned on, from 09:48 UTC on 28 December 2026. The busiest machine wrote 1.9 TB of it.
- That day held more work, 2225 processor hours against 1884, in fewer jobs, 23 thousand job pods against 40 thousand.
  For each processor hour the machines wrote 4.6 GB instead of 24.
- Over 46 kinds of job the job times were 101% of those before.
- Docker inside their jobs already kept its layers in memory too, which this chart does not do and the
  [Docker sidecar](ci-docker.md) does. Without it,
  removing a container of a job's own Docker, kind or BuildKit still writes all unsaved files of the disk it is on.
- Five machines came back from an unclean stop by themselves. One was timed: back after 40 seconds, and all its pods
  were ready after four and a half minutes.

## Why

When a container ends, the kernel removes its overlay mount and first writes every unsaved file of that file system to
the drive. On a CI machine this file system is usually `/`, so each finished container forces out the files of all
running jobs, most of which are deleted minutes later. On six busy CI machines this caused 47% of all written bytes.
Another 6% came from the flush when a rewritten file is closed and 5% from the 30 second timer for unsaved files. Only
about 3% of what was written was ever read back.

## What a machine needs

- k3s with containerd 2 as an agent node. The script names `k3s-agent.service` and the k3s folders.
- systemd, and Debian or Ubuntu for the package hook.
- `/` on ext4, which also holds the k3s folders.
- Free memory beyond what the jobs request. The machines above held 2 to 7 GB of live job files and always had 28 GB
  free.
- Nothing on it but CI. After a power cut up to an hour of unsaved files is gone, also those of other pods.

The pod is privileged and changes files of the host. Read `files/apply.sh` in the chart before you install it.

## What a machine gets

| Setting | Before | With the chart |
|---|---|---|
| containerd container mounts (`50-volatile.toml`) | plain | `volatile`, no sync when a container ends |
| `vm.dirty_background_ratio` | 10 | 40 |
| `vm.dirty_ratio` | 20 | 60 |
| `vm.dirty_expire_centisecs` | 3000 | 360000 (one hour) |
| `vm.dirty_writeback_centisecs` | 500 | 90000 (15 minutes) |
| `vm.watermark_boost_factor` | 15000 | 0 |
| options of `/` | `relatime` | `noauto_da_alloc,commit=60,noatime` |
| unit `ci-box-boot.service` | none | drops CI state at the first boot after an unclean stop |
| package hook `96-ci-box-sync` | none | one `sync` after each package run |
| `/var/lib/kubelet/pods`, only with `podDisk` | a folder on `/` | an ext4 disk without a journal, new at every boot |
| cache of files already on the drive, only with `keepFree` | dropped by the kernel when memory runs out | dropped when less than `keepFree` is free |
| `/`, only with `saveRootEvery` | saved by the timers above | saved every so many seconds, whatever the timers say |

A file waits at most 75 minutes in memory: the expiry plus one turn of the 15 minute timer.

One pod per machine applies this and turns Ready only after it has read every value back. It looks again every ten
minutes and starts over when something differs. `/etc/fstab` is never touched: the pod remounts `/` after each boot.

- `k3s-agent` restarts once, and only when the containerd file changed. The file is first checked alone, then together
  with the machine's own containerd config. When the agent does not come back within three minutes, the pod takes the
  file back, restarts the agent once more and stays not Ready with `FAILED` in its log. It tries again only after a
  reboot, or after the machine was turned off and on in the list.
- Before the one hour timer starts, the pod runs one full `sync`. Every ten minutes it also syncs new files in `/etc`,
  `/usr/local` and the k3s programs, which other pods and updates write.
- After a drive write error the kernel refuses new `volatile` mounts, so no pod starts. The pod clears that with one
  `sync -f /` and logs `DRIVE WRITE ERROR`. Check the drive when you see it.

## After a power cut

containerd can record an image as complete while its files are still only in memory. So `ci-box-boot.service` runs
before `k3s-agent`. When the last stop was not a clean one, it sets the throwaway folders aside, and an idle job deletes
them later: the image store, the pod folders, the pod address files and what `extraThrowaway` names. Every image is then
pulled again.

It keeps everything else, among it `/etc/rancher`, the keys of the agent and `/var/lib/rancher/k3s/storage`. A folder
that holds a mount point is left alone.

## Three options for a machine

**`keepFree: 12G`** drops the cache of files that are on the drive already whenever less than 12 GB is free, or less
than 256 MB of the free memory is in blocks of 1 MB or more. Cache fills a CI machine within minutes. The kernel then
looks for old cache to give up, finds files no job has saved yet, and saves those of every pod at once. In one traced
minute on five busy machines this wrote 5.5 of 7.8 GB. Dropping the clean cache first gives the kernel no reason to
look; unsaved files stay in memory. The pod looks every two seconds and logs every ten minutes how often it dropped.
12G worked on machines with 64 GB. Kernel 7.0 also asks for blocks of 1 to 2 MB for large ext4 writes, which is what
the 256 MB are for.

**`podDisk: 300G`** keeps the pod folder on a disk of its own, made new at every boot: the file
`/var/lib/ci-box/pods.img` on `/`, ext4 without a journal. A job that forces its files to the drive then writes only
the file and its entry. Two servers of one job that forced 520 saves a second had caused 3052 MB of journal in 50
seconds.

- Every `emptyDir` on the machine is empty after a restart, also after a clean one.
- The kubelet watches `/` only, so it neither sees this disk fill nor evicts a pod for it. The settings pod logs its use
  every ten minutes.
- The file takes its whole size at once, and a new size counts from the next boot. Never run `fstrim` on this disk.
- When a step of making it fails or takes over two minutes, the machine starts with the plain folder and
  `journalctl -b -u ci-box-boot` says `POD DISK FAILED`.
- To turn it on, add it to the entry, wait until the settings pod says `pod folder: plain, its disk of 300G ...`, then
  restart the empty machine. Afterwards the pod says `own disk` and `direct I/O 1`. To take it back, remove it and
  restart.

**`saveRootEvery: 30`** runs `sync -f /` every 30 seconds. Use it, with `rootMount: noatime`, on a machine that also
holds data nobody else saves. A file on `/` is then on the drive within about 30 seconds, while job files on the pod disk
still wait. When the settings pod ends for any reason, it sets the short timers back first. Such a machine writes more:
one of the six did, and it wrote a third of all bytes.

## Values

| Value | Default | Meaning |
|---|---|---|
| `nodes` | none | One entry per machine: `enabled`, and optionally `sysctls`, `rootMount`, `podDisk`, `keepFree` (1G to 16G) and `saveRootEvery` (10 to 99 seconds) for that machine alone |
| `refusedNodes` | none | Machines that must never be listed; the render fails when one is |
| `nodeSelector` | none | Labels a machine must carry besides its name |
| `tolerations` | none | Tolerations of the pods, for tainted CI machines |
| `sysctls`, `sysctlDefaults` | the table above | Kernel values of a machine that is on, and of one that is off |
| `rootMount` | the table above | Options of `/`: `(no)auto_da_alloc`, `commit=<seconds>`, `noatime`, `relatime` |
| `extraThrowaway` | none | More folders to drop after a power cut, such as CI caches |
| `extraKeep` | none | Folders to protect; the render fails when a throwaway folder would remove from one |

A tested file to start from is `deploy/helm/agentihooks-ci-box-settings/examples/ci-pool.yaml`.

## The rule for the list

1. List a machine as `enabled: false` first. Its pod must turn Ready, which proves that it changed nothing on an
   untouched machine: its log has no line but `settings in place, enabled=false`, the count of mounts and the pod folder.
2. Then flip it to `true` in a change of its own. Reverting that change puts the machine back.
3. Put a machine back with `false`. Remove an entry only after its pod with `false` turned Ready. Removing the entry of
   a machine that is on leaves the settings there with nobody watching them.

Put control plane nodes, and machines that hold data, in `refusedNodes`.

## One machine, step by step

One machine after the other.

1. The machine is listed as `false` and its pod is Ready. Note its numbers from [better or worse](#better-or-worse) for
   the last 24 hours.
2. Cordon it with `kubectl cordon <machine>`. Wait until no runner pod is left. Do not drain it: an eviction ends the
   job.
3. Set `true`. Wait until the pod `ci-box-settings-<machine>-...` is Ready and read its log: files written, one agent
   restart, `/` remounted.
4. Delete that pod once. Its DaemonSet starts a new one, also on a cordoned machine. The new container must count
   itself: `container mounts: volatile N` with N of 1 or more in its log.
5. Rehearse a power cut while the machine is still empty: switch its power off and on. Do this only when it has been up
   for 30 minutes and joined the cluster more than two hours ago, because newer files may not be on the drive yet.
6. After the boot:
   - `journalctl -b -u ci-box-boot` says `unclean shutdown, CI state set aside`.
   - Once the sweep ended, no folder ending in `.old-<number>` is left beside the dropped ones.
   - The settings pod turned Ready after the boot, and `grep ' / ' /proc/mounts` shows the three options.
   - Every container mount says `volatile`: the log of the pod says `plain 0`.

   When the boot unit did not do its work, stop: set `false` and keep the machine cordoned.
7. On the first machine also run `systemctl reboot` once while it is cordoned. After the boot,
   `journalctl -b -u ci-box-boot` must say `clean shutdown, images kept`.
8. Run `kubectl uncordon <machine>` and watch its numbers for some hours before you start with the next machine.

## Better or worse

Compare a machine with its own day before and, over the same hours, with machines that are off. Equal machines can
differ a lot in bytes per job. In the first hour part of the files is not written yet.

| Number | Better |
|---|---|
| Drive bytes per runner pod and per day | falls |
| Journal commits a second | falls |
| Unsaved data in memory | rises, and does not drop to near zero again and again |

Put the machine back when its memory kills exceed twice those of the machines that are off over several hours, or when
its jobs get more than 10% slower.

With the Prometheus node exporter, per machine:

```promql
# TB written in a day; name the drive once, because a volume on it counts the same bytes again
sum by (instance) (increase(node_disk_written_bytes_total{device="nvme0n1"}[1d])) / 1e12
# median unsaved GB
quantile_over_time(0.5, node_memory_Dirty_bytes[1h]) / 1e9
# memory kills
sum by (instance) (increase(node_vmstat_oom_kill[6h]))
```

Journal commits, on the machine, where `<drive>` is the folder of `/` under `/proc/fs/jbd2`:

```bash
sudo awk '/transactions/ { print $1 }' /proc/fs/jbd2/<drive>/info; sleep 60
sudo awk '/transactions/ { print $1 }' /proc/fs/jbd2/<drive>/info   # the difference, divided by 60
```

| Other failure | Sign |
|---|---|
| Something still saves the whole machine: `keepFree` is off or too low, a pod runs into its own memory limit, or a job runs `sync` | `node_memory_Dirty_bytes` drops to near zero again and again |
| One long stall when something syncs | `node_pressure_io_stalled_seconds_total`, `node_memory_Writeback_bytes` |
| Slow memory allocation | `node_pressure_memory_stalled_seconds_total`, `node_vmstat_allocstall_*` |
| A drive write error | `DRIVE WRITE ERROR` in the log of the settings pod |

## Why the scripts do it this way

The scripts carry no comments, so the reasons stand here.

| Step | Reason |
|---|---|
| `make_durable` syncs every written file and its folder | with a one hour timer an unsaved unit file or link would be lost in a power cut |
| `in_full` spells out every mount option, and `atime` with `relatime` | the kernel lists only options that differ from its defaults, and `relatime` alone does not clear `noatime` when `/` has no line in `/etc/fstab` |
| the agent restart ends after 180 seconds | the unit has no start limit of its own |
| one full `sync` before the timers change | what was written before must not start to wait an hour |
| turning off removes the boot unit last | until everything is saved a power cut could leave empty images behind |
| `sync -f /` after a refused mount is allowed to fail | it reads the write error and reports it, which is what clears it |
| the settings pod sets the short timers back when it ends, with `saveRootEvery` | nobody saves `/` while the pod is gone |
| the boot script reads the table of mounts before it moves a folder | a bind mount of the same disk does not stop `find -xdev` |
| the pod disk is made new at every boot, and its file is kept | without a journal nobody could trust it after a power cut, and the space stays reserved |
| the pod disk has small block groups | without a journal a new file searches past every inode deleted in the last minutes in its group |
| `lost+found` is removed from the pod disk | the kubelet takes every folder in there for a pod |

## Try or change a value

Try a new value on one machine first. Its entry overrides the shared kernel values and mount options:

```yaml
nodes:
  ci-node-1:
    enabled: true
    sysctls:
      vm.dirty_ratio: 50
    rootMount: noauto_da_alloc,commit=30,noatime
```

A change of a shared value goes live on all listed machines at once. A new chart version whose `files/` changed restarts
the pods on all of them, and a new `50-volatile.toml` restarts `k3s-agent` on every machine that is on: empty them
first.

## Put a machine back

Set `enabled: false`. The pod restores the column "Before", restarts `k3s-agent` once, and removes the units and the
hook. Containers that were running keep their mount until they end. Uninstalling the chart or removing an entry does not
put a machine back.

## Versions

The chart is published as `oci://ghcr.io/the-cloud-clockwork/charts/ci-box-settings` on two channels.

| Channel | Version | Published |
|---|---|---|
| Release | the AgentiHooks release number, such as `2.18.3` | with every release, by the job that publishes the hive chart |
| Development | `0.1.0-dev.<UTC time>` | when a push to `dev` changes the chart, from the newest commit that holds it and passed the short checks |

Pin one exact version and raise it by hand. Each published chart names its commit in the annotation
`agentihooks/commit`. Before a raise, render the old and the new version with your values and compare them:

```bash
helm template ci-box-settings oci://ghcr.io/the-cloud-clockwork/charts/ci-box-settings \
  --version <version> --namespace kube-system -f values.yaml
```
