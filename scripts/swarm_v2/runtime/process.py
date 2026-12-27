"""Process identity a local runtime may act on: a PID names a process only inside the PID namespace that recorded it
and only while that process keeps the start time recorded with it."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.proc import Process

if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2.runtime.base import Unqualified

BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
PID_NAMESPACE = Path("/proc/self/ns/pid")
PROC = Path("/proc")
IDENTITY = ("process_namespace", "pid", "pid_start")
LAUNCH_LABELS = {"process_namespace": "process namespace", "pid": "process number", "pid_start": "start time"}


def local_namespace(boot_id: Path = BOOT_ID, pid_namespace: Path = PID_NAMESPACE) -> str:
    try:
        return f"{boot_id.read_text().strip()}/{pid_namespace.readlink()}"
    except OSError:
        return ""


def previous_boot(recorded: str, current: str) -> bool:
    recorded_boot, _, recorded_pid = recorded.partition("/")
    current_boot, _, current_pid = current.partition("/")
    return bool(recorded_boot and recorded_pid and current_boot and current_pid and recorded_boot != current_boot)


def started_ms(proc: Path = PROC) -> int:
    """When process 1 of this PID namespace started, which in a pod is when the pod started; 0 when unreadable."""
    try:
        boot = next(
            int(line.split()[1]) for line in (proc / "stat").read_text().splitlines() if line.startswith("btime ")
        )
        ticks = int((proc / "1" / "stat").read_text().rpartition(")")[2].split()[19])
    except (OSError, ValueError, IndexError, StopIteration):
        return 0
    return boot * 1000 + ticks * 1000 // os.sysconf("SC_CLK_TCK")


def reopened_process(agent: AgentRecord) -> Process | None:
    if not agent.conversation_id:
        return None
    from scripts.terminate_agent import sessions

    for session in sessions():
        if (
            session.name == agent.name
            and session.session_id == agent.conversation_id
            and session.target == agent.harness
            and session.status == "alive"
        ):
            return session.process
    return None


def launch_target(pid: object, namespace: str, table: Mapping[int, Process]) -> dict:
    number = max(pid, 0) if type(pid) is int else 0
    found = table.get(number)
    target = {"process_namespace": namespace, "pid": number, "pid_start": found.start_time if found else 0}
    missing = [LAUNCH_LABELS[field] for field in IDENTITY if not target[field]]
    if missing:
        from scripts.swarm.store import SwarmError

        named = f"{', '.join(missing[:-1])} and {missing[-1]}" if len(missing) > 1 else missing[0]
        raise SwarmError(f"local launch refused: its {named} could not be read")
    return target


def record_launch(agent: AgentRecord, pid: object, namespace: str, table: Mapping[int, Process]) -> AgentRecord:
    previous = cast(dict[str, Any], agent.runtime_target)
    target = cast(dict[str, Any], launch_target(pid, namespace, table))
    return replace(agent, runtime_target={**previous, **target})


def resolve(agent: AgentRecord, namespace: str, table: Mapping[int, Process]) -> Unqualified | int | None:
    """The recorded PID when its process still runs here with its recorded start time, None when it is gone or the
    PID was reused, or why the record cannot name a local process."""
    from scripts.swarm_v2.runtime.base import Unqualified

    if not agent.execution_id:
        return Unqualified.NO_EXECUTION
    target = agent.runtime_target
    if not all(target.get(field) for field in IDENTITY):
        return Unqualified.NO_PROCESS
    if not namespace:
        return Unqualified.NO_NAMESPACE
    if target["process_namespace"] != namespace:
        return Unqualified.FOREIGN_NAMESPACE
    found = table.get(target["pid"])
    if found is None or found.start_time != target["pid_start"]:
        return None
    return found.pid
