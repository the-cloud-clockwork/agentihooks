"""Each hive's measured headroom, published every heartbeat for the workstation tick to admit launches by; numbers
older than two heartbeats count as missing telemetry. A pod worker hive adds its own CPU request from the chart's
downward API env, so admission can floor the node CPU line at what that reservation still holds."""

import json
import math
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.context import account_sessions
from scripts.hive import parts, pod_identity, registry
from scripts.hive.process_table import TABLE
from scripts.swarm import host_budget

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

# Two heartbeats of the hive daemon; kept here so readers skip the daemon's imports.
STALE_MS = 30_000
LOAD5_MS = 300_000
MISSING = "headroom=missing"
# cgroup v2 mounts the pod's own limits here; on a bare host the root cgroup carries no memory.max or cpu.max.
CGROUP = Path("/sys/fs/cgroup")
MIB = 1024 * 1024
CPU_REQUEST_ENV = "HIVE_CPU_REQUEST_MILLICPU"
POD_FIGURES = ("pod_total_mb", "pod_available_mb", "pod_cpus", "pod_load", "pod_cpu_request")


def key(hive: str) -> str:
    return f"{registry.key(hive)}:headroom"


def measure(now_ms: int, proc: Path = Path("/proc"), previous: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """What the machine has free now; pending stays 0 because the hive list of an older install stops without it."""
    try:
        load1, load5 = (float(load) for load in (proc / "loadavg").read_text().split()[:2])
        available_mb, swap_used_mb, swap_total_mb = host_budget._memory_mb(proc)
        total_mb = _total_mb(proc)
        pod = {**_pod(CGROUP, now_ms, previous), **_reservation()}
        disk_free_gb = _free_gb(Path(os.environ.get("WORKTREE_ROOT") or Path.home() / "dev" / "worktrees"))
        disk_floor_gb = int(os.environ.get("WT_MIN_FREE_GB") or "50")
    except (OSError, ValueError, IndexError, KeyError, StopIteration):
        return None
    cpus = os.cpu_count() or 1
    usage = _usage(proc, cpus, previous)
    processes = TABLE.read()
    return {
        "cpus": cpus,
        "load1": load1,
        "load5": load5,
        **usage,
        **_smoothed(usage, now_ms, previous, min(load5, cpus)),
        "available_mb": available_mb,
        "total_mb": total_mb,
        "swap_used_mb": swap_used_mb,
        "swap_total_mb": swap_total_mb,
        **pod,
        "disk_free_gb": disk_free_gb,
        "disk_floor_gb": disk_floor_gb,
        "agents": {harness: len(pids) for harness, pids in processes.items()},
        "sessions": _sessions(processes, proc),
        **_addresses(processes, proc),
        "pending": 0,
        "measured_at": now_ms,
    }


def _sessions(processes: dict[str, dict[int, str]], proc: Path) -> dict[str, list[str]]:
    """The agent name of every open Claude and Codex session by harness, empty for a session that carries none."""
    from scripts.terminate_agent import agent_environ

    return {
        harness: sorted(agent_environ(pid, ("AGENTIHOOKS_AGENT_NAME",), proc)[0] for pid in pids)
        for harness, pids in account_sessions.open_processes(processes, proc).items()
    }


def _addresses(processes: dict[str, dict[int, str]], proc: Path) -> dict[str, list[str]]:
    """The ids and registered names the open sessions without an agent name send mail under, and nothing else of them."""
    from hooks.context import broadcast
    from scripts.swarm_v2.runtime.process import local_namespace
    from scripts.terminate_agent import agent_environ

    opened = {pid for pids in account_sessions.open_processes(processes, proc).values() for pid in pids}
    unnamed = {pid for pid in opened if not agent_environ(pid, ("AGENTIHOOKS_AGENT_NAME",), proc)[0]}
    here = local_namespace()
    found = {
        address
        for sid, row in broadcast.get_active_sessions().items()
        if row.get("pid") in unnamed and not broadcast.foreign_session(row, here)
        for address in (sid, row.get("name", ""))
        if address
    }
    return {"addresses": sorted(found)} if found else {}


def _total_mb(proc: Path) -> int:
    line = next(line for line in (proc / "meminfo").read_text().splitlines() if line.startswith("MemTotal:"))
    return int(line.split()[1]) // 1024


def _usage(proc: Path, cpus: int, previous: dict[str, Any] | None) -> dict[str, Any]:
    """The node's busy and total CPU ticks from /proc/stat, and the CPUs used since the previous reading."""
    try:
        ticks = [int(field) for field in (proc / "stat").read_text().splitlines()[0].split()[1:]]
    except (OSError, ValueError, IndexError):
        return {}
    total = sum(ticks[:8])
    idle = sum(ticks[3:5])
    usage: dict[str, Any] = {"cpu_ticks": [total - idle, total]}
    if previous is None or "cpu_ticks" not in previous:
        return usage
    used = used_since(previous["cpu_ticks"], usage["cpu_ticks"], cpus)
    return usage if used is None else {**usage, "used_cpus": used}


def used_since(prior: list[int], ticks: list[int], cpus: int) -> float | None:
    """The CPUs used between two readings of the node's busy and total ticks; None when the counter went back or stood
    still."""
    busy, elapsed = ticks[0] - prior[0], ticks[1] - prior[1]
    return cpus * busy / elapsed if busy >= 0 and elapsed > 0 else None


def _smoothed(usage: dict[str, Any], now_ms: int, previous: dict[str, Any] | None, load: float) -> dict[str, float]:
    """CPU used averaged with the five minute load average's time constant over the readings chained before it, so
    one quiet reading moves it as little as it moves the load; the first reading with CPU used seeds it with the
    higher of that CPU used and the five minute load capped at the CPUs, so a restarted chain opens no room the load
    still holds shut."""
    if "used_cpus" not in usage or previous is None:
        return {}
    used: float = usage["used_cpus"]
    prior = previous.get("used_cpus5")
    if prior is None:
        return {"used_cpus5": max(used, load)}
    decay = math.exp(-max(0, now_ms - previous["measured_at"]) / LOAD5_MS)
    return {"used_cpus5": prior * decay + used * (1 - decay)}


# The same folders wt.sh new measures before it refuses a worktree below WT_MIN_FREE_GB.
def _free_gb(root: Path) -> int:
    while not root.is_dir():
        root = root.parent
    return shutil.disk_usage(root).free // 2**30


def _reservation() -> dict[str, float]:
    """This pod's own CPU request in CPUs, from CPU_REQUEST_ENV; empty when unset, not a number or not positive, so
    a bare host and an older chart's pod publish none."""
    try:
        millicpu = float(os.environ[CPU_REQUEST_ENV])
    except (KeyError, ValueError):
        return {}
    return {"pod_cpu_request": millicpu / 1000} if millicpu > 0 else {}


def _pod(cgroup: Path, now_ms: int, previous: dict | None) -> dict:
    pod = {}
    memory = _limit(cgroup / "memory.max")
    if memory is not None:
        total = int(memory[0])
        used = int((cgroup / "memory.current").read_text()) - _stat(cgroup / "memory.stat")["inactive_file"]
        pod["pod_total_mb"] = total // MIB
        pod["pod_available_mb"] = (total - used) // MIB
    cpu = _limit(cgroup / "cpu.max")
    if cpu is not None:
        pod["pod_cpus"] = int(cpu[0]) / int(cpu[1])
        pod["pod_cpu_usec"] = _stat(cgroup / "cpu.stat")["usage_usec"]
        pod.update(_load(pod["pod_cpu_usec"], now_ms, previous))
    return pod


def _load(usage: int, now_ms: int, previous: dict | None) -> dict:
    if previous is None or "pod_cpu_usec" not in previous:
        return {}
    used, elapsed_ms = usage - previous["pod_cpu_usec"], now_ms - previous["measured_at"]
    return {"pod_load": used / (1000 * elapsed_ms)} if used >= 0 and elapsed_ms > 0 else {}


def _stat(path: Path) -> dict[str, int]:
    return {name: int(value) for name, value in (line.split() for line in path.read_text().splitlines())}


def _limit(path: Path) -> list[str] | None:
    if not path.exists():
        return None
    fields = path.read_text().split()
    return None if fields[0] == "max" else fields


def publish(redis: "StoreClient", hive: str, now_ms: int, proc: Path = Path("/proc")) -> None:
    measured = measure(now_ms, proc, earlier(redis, hive, now_ms))
    if measured is not None:
        redis.set(key(hive), json.dumps(shared(redis, hive, measured, now_ms, keep=True)), px=STALE_MS)


def shared(redis: "StoreClient", hive: str, measured: parts.Part, now_ms: int, keep: bool = False) -> parts.Part:
    """This pod's reading with those of the hive's other live pods added; with ``keep`` it becomes this pod's part."""

    def join(found: Mapping[str, parts.Part | None]) -> parts.Part:
        return joined([part for part in found.values() if part and _fresh(part, now_ms)] or [measured])

    if keep:
        return parts.joined(redis, hive, key(hive), measured, join)
    pod = _pod_name(redis, hive)
    return join({pod: measured, **parts.others(redis, hive, key(hive))}) if pod else measured


def joined(readings: list[parts.Part]) -> parts.Part:
    """One hive's reading from those of its pods on one node: the figures of the node are taken from one pod, the one
    with the longest CPU record, and those of the pods add up. A pod figure one of them has not read is left out."""
    node = max(readings, key=lambda part: ("used_cpus5" in part, part["measured_at"]))
    whole = {field: figure for field, figure in node.items() if field not in (*POD_FIGURES, "pod_cpu_usec")}
    for field in POD_FIGURES:
        if all(field in part for part in readings):
            whole[field] = sum(part[field] for part in readings)
    agents: list[dict[str, int]] = [part.get("agents", {}) for part in readings]
    harnesses = sorted({harness for counts in agents for harness in counts})
    whole["agents"] = {harness: sum(counts.get(harness, 0) for counts in agents) for harness in harnesses}
    named: list[dict[str, list[str]]] = [part.get("sessions", {}) for part in readings]
    whole["sessions"] = {
        harness: sorted(name for names in named for name in names.get(harness, []))
        for harness in sorted({harness for names in named for harness in names})
    }
    if addresses := {address for part in readings for address in part.get("addresses", ())}:
        whole["addresses"] = sorted(addresses)
    whole["measured_at"] = max(part["measured_at"] for part in readings)
    return whole


def _fresh(measured: parts.Part, now_ms: int) -> bool:
    return now_ms - measured["measured_at"] <= STALE_MS


def earlier(redis: "StoreClient", hive: str, now_ms: int) -> dict[str, Any] | None:
    """The reading the next one is measured against: this pod's own, since its sibling counts other CPU time, and the
    hive's for a process that is none of its pods."""
    pod = _pod_name(redis, hive)
    return of_pod(redis, hive, pod, now_ms) if pod else read(redis, hive, now_ms)


def _pod_name(redis: "StoreClient", hive: str) -> str:
    """This process's pod while the hive lists it; empty for the controller and while the switch is off."""
    pod = pod_identity.name()
    return pod if pod and pod in (registry.show(redis, hive) or {}).get("members", {}) else ""


def of_pod(redis: "StoreClient", hive: str, pod: str, now_ms: int) -> dict[str, Any] | None:
    measured = parts.read(redis, key(hive), pod)
    return measured if measured and _fresh(measured, now_ms) else None


def read(redis: "StoreClient", hive: str, now_ms: int) -> dict | None:
    raw = redis.get(key(hive))
    if raw is None:
        return None
    measured = json.loads(raw)
    return measured if _fresh(measured, now_ms) else None


def summary(measured: dict | None) -> str:
    if measured is None:
        return MISSING
    available, pod = measured["available_mb"], ""
    if "pod_available_mb" in measured and "pod_total_mb" in measured:
        available = min(available, measured["pod_available_mb"])
        pod = f"\tpod-limit-mb={measured['pod_total_mb']}"
    return f"cpus={measured['cpus']}\tload5={measured['load5']:.2f}\tavailable-mb={available}{pod}"
