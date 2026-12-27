---
title: Ledger heap read
parent: Reference
nav_order: 103
---

# Ledger heap read

The ledger server can name the code places that hold its memory. The read exists
for a memory climb nobody can explain from the outside, such as a pod killed at
its limit. It is off by default: with the setting unset the server traces nothing
and the read only says so.

Delivered for [issue 17275](https://github.com/the-cloud-clockwork/agentihooks/issues/17275).

## Switch it on

`LEDGER_HEAP_TRACE` is read once, when `ledger serve --serve` starts and before
the server takes work.

| Value | Effect |
|-------|--------|
| unset, empty, `0` or anything not listed below | Tracing is off |
| `1` | Traces every allocation with the line that made it |
| `2` to `10` | Keeps that many frames, so a place also names its callers |

One frame often ends in a library line, such as the JSON decoder. Use `5` or more
to see which ledger code called it.

In the Helm chart the setting goes into `ledger.env`; the pods restart with it:

```yaml
ledger:
  env:
    LEDGER_HEAP_TRACE: "5"
```

Remove it once the snapshot is taken.

## Read it

Send the read over HTTP to the hosted ledger with the credentials of an agent or
a master, as for any other ledger read. Behind Cloudflare Access add the headers
shown in [Hosted ledger auth](hosted-ledger-auth.md):

```bash
curl -sS https://swarm.example.com/api/v1/ledgers/my-ledger/heap \
  -H "X-Ledger-Agent: engineer@abc123-0001" \
  -H "X-Ledger-Token: $AGENT_TOKEN"
```

```json
{
  "data": {
    "at": 1798392288592,
    "process": {"host": "agentihooks-swarm-ledger-0", "pid": 1, "rss_bytes": 1207959552},
    "setting": "LEDGER_HEAP_TRACE",
    "tracing": true,
    "places": [
      {"frames": ["scripts/swarm_ledger/ledger_core.py:210"], "size_bytes": 268435456, "count": 41200}
    ]
  },
  "revision": "..."
}
```

- `places` holds the 25 largest places, largest first. `size_bytes` and `count` cover the blocks still
  held, and the allocating line is the last frame.
- Memory taken before tracing started, and memory a C library takes for itself, is in `rss_bytes` only.
- The answer holds file names, line numbers, sizes and counts. It never holds a value of a record or a
  credential.
- With several replicas, `process.host` names the pod that answered.
- `agentihooks api get heap` runs the route code in its own process, so it reports that process and not the
  hosted server.

| Answer | Meaning |
|--------|---------|
| 200 with `"tracing": false` | The setting is off in the process that answered |
| 403 `forbidden` | No valid sign in |
| 503 `heap_busy` | Another heap read is running in this server |

## What it costs

Measured once on 27 December 2026 with Python 3.12, holding 500,000 small
dictionaries (two million blocks) in a process of its own: resident memory was
152 MB untraced and 336 MB traced, and it peaked near 690 MB while a read ran.
Allocating took about ten times as long. A read copies the record of every live
block, so on a server already near its memory limit the read itself can reach
the limit. Raise the limit of the ledger pod while tracing is on, and take the
read while memory climbs, not at its peak.
