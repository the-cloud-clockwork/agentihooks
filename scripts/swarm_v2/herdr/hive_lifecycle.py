"""Remove retired hive machines after fifteen minutes for a hive restart, keep live hives' machines, and add a live
hive's machine back from the target and host keys saved while herdr held it."""

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.hive import machine, registry
from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr.capabilities import STATUS_SERVER

if TYPE_CHECKING:
    from redis import Redis

UNREACHABLE_MS = 15 * 60 * 1000
MANAGED = re.compile(r"swarm-hive-[0-9]+")


@dataclass(frozen=True)
class Outage:
    target: str
    since_ms: int


@dataclass(frozen=True)
class SavedMachine:
    target: str
    host_keys: tuple[str, ...]


def reachable(label: str, run: Callable[..., subprocess.CompletedProcess[str]]) -> bool:
    try:
        machine.run_checked(run, ["herdr", "--machine", label, *STATUS_SERVER], None, machine.HERDR_TIMEOUT_S)
    except HiveError:
        return False
    return True


def reason(
    label: str,
    target: str,
    registered: bool,
    retired: dict[str, str],
    now_ms: int,
    run: Callable[..., subprocess.CompletedProcess[str]],
    outages: dict[str, Outage],
) -> str:
    if label in retired:
        return retired[label]
    if not registered:
        outages.pop(label, None)
        return "hive removed" if MANAGED.fullmatch(label) else ""
    if reachable(label, run):
        outages.pop(label, None)
        return ""
    observed = outages.get(label)
    if observed is None or observed.target != target:
        outages[label] = Outage(target, now_ms)
        return ""
    if now_ms - observed.since_ms >= UNREACHABLE_MS:
        return f"hive unreachable for {UNREACHABLE_MS // 1000} seconds"
    return ""


def _lines(known_hosts: Path) -> list[str]:
    return known_hosts.read_text().splitlines() if known_hosts.is_file() else []


def _hosts(line: str) -> list[str]:
    fields = line.split()
    return fields[0].split(",") if fields else []


def host_keys(known_hosts: Path, target: str) -> tuple[str, ...]:
    host = machine.known_host(target)
    return tuple(line for line in _lines(known_hosts) if host in _hosts(line))


def record(saved: dict[str, SavedMachine], targets: dict[str, str], names: set[str], known_hosts: Path) -> None:
    for label in set(saved) - names:
        del saved[label]
    for label in names & targets.keys():
        saved[label] = SavedMachine(targets[label], host_keys(known_hosts, targets[label]))


def trust(known_hosts: Path, keys: tuple[str, ...]) -> None:
    present = _lines(known_hosts)
    missing = [key for key in keys if key not in present]
    if missing:
        with known_hosts.open("a") as trusted:
            trusted.writelines(f"{key}\n" for key in missing)


def restore(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    retired: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> list[str]:
    lines: list[str] = []
    for label in sorted(live.keys() - targets.keys() - retired.keys()):
        entry = saved.get(label)
        if entry is None or live[label].get("draining") == "yes" or entry.target in targets.values():
            continue
        add = ["herdr", "machine", "add", "--label", label, "--remote-session", machine.REMOTE_SESSION, entry.target]
        try:
            trust(known_hosts, entry.host_keys)
            machine.run_checked(run, add, None, machine.HERDR_TIMEOUT_S)
        except HiveError as failed:
            lines.append(f"could not restore herdr machine {label}: {failed}")
            continue
        lines.append(f"restored herdr machine {label} from {entry.target}")
    return lines


def reconcile(
    redis: "Redis",
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
    outages: dict[str, Outage],
    saved: dict[str, SavedMachine],
) -> list[str]:
    hives = registry.hives(redis)
    names = {hive["name"] for hive in hives}
    live = {hive["name"]: hive for hive in hives if registry.live(hive, now_ms)}
    retired = machine.removed(redis)
    targets = machine.targets(run)
    record(saved, targets, names, known_hosts)
    for label in set(outages) - targets.keys():
        del outages[label]
    lines: list[str] = []
    for label, target in sorted(targets.items()):
        registered = label in names or machine.named_member(redis, label) is not None
        why = reason(label, target, registered, retired, now_ms, run, outages)
        if why and (label in retired or label not in live):
            lines.extend(machine.forget(label, known_hosts, run, False, why))
            outages.pop(label, None)
    return [*lines, *restore(live, targets, retired, saved, known_hosts, run)]
