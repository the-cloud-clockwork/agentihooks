"""Disable a hive machine unreachable for fifteen minutes while its hive is not live and enable it once the hive is live
again, remove only the machines an explicit hive remove retired, and add a live hive's machine back from the target
and host keys saved while herdr held it."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from scripts.hive import machine, names, registry
from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr.capabilities import STATUS_SERVER

if TYPE_CHECKING:
    from redis import Redis

UNREACHABLE_MS = 15 * 60 * 1000
RESTORE_RETRY_MS = 5 * 60 * 1000


@dataclass(frozen=True)
class Outage:
    target: str
    since_ms: int


@dataclass(frozen=True)
class SavedMachine:
    target: str
    host_keys: tuple[str, ...]
    failed_at: int | None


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
    now_ms: int,
    run: Callable[..., subprocess.CompletedProcess[str]],
    outages: dict[str, Outage],
) -> str:
    if not (registered or names.valid(label) or names.COUNTED.fullmatch(label)) or reachable(label, run):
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


def record(
    saved: dict[str, SavedMachine],
    targets: dict[str, str],
    known: set[str],
    retired: dict[str, str],
    known_hosts: Path,
) -> None:
    for label in saved.keys() & retired.keys():
        del saved[label]
    for label in (known & targets.keys()) - retired.keys():
        saved[label] = SavedMachine(targets[label], host_keys(known_hosts, targets[label]), None)


def trust(known_hosts: Path, keys: tuple[str, ...]) -> None:
    present = _lines(known_hosts)
    missing = [key for key in keys if key not in present]
    if missing:
        with known_hosts.open("a") as trusted:
            trusted.writelines(f"{key}\n" for key in missing)


def _host(target: str) -> str | None:
    return urlsplit(target if "://" in target else f"ssh://{target}").hostname


def waiting(entry: SavedMachine, now_ms: int) -> bool:
    return entry.failed_at is not None and now_ms - entry.failed_at < RESTORE_RETRY_MS


def by_label(redis: "Redis", records: list[dict[str, Any]], labels: set[str]) -> dict[str, dict[str, Any]]:
    ids = {hive["id"]: hive for hive in records}
    named = {hive["name"]: hive for hive in records}
    members = {
        label: ids[member]
        for label in labels - named.keys()
        if (member := machine.named_member(redis, label)) is not None and member in ids
    }
    return {**named, **members}


def restore(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    retired: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    held = {_host(target) for target in targets.values()}
    lines: list[str] = []
    for label in sorted((live.keys() & saved.keys()) - targets.keys() - retired.keys()):
        entry = saved[label]
        if live[label].get("draining") == "yes" or _host(entry.target) in held or waiting(entry, now_ms):
            continue
        held.add(_host(entry.target))
        add = ["herdr", "machine", "add", "--label", label, "--remote-session", machine.REMOTE_SESSION, entry.target]
        try:
            trust(known_hosts, entry.host_keys)
            machine.run_checked(run, add, None, machine.HERDR_TIMEOUT_S)
        except HiveError as failed:
            saved[label] = replace(entry, failed_at=now_ms)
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
    retired = machine.removed(redis)
    listed = machine.saved_machines(run)
    targets = {label: entry["target"] for label, entry in listed.items()}
    hives = by_label(redis, registry.hives(redis), targets.keys() | saved.keys())
    live = {label: hive for label, hive in hives.items() if registry.live(hive, now_ms)}
    record(saved, targets, set(hives), retired, known_hosts)
    for label in set(outages) - targets.keys():
        del outages[label]
    lines: list[str] = []
    for label in sorted(listed):
        entry = listed[label]
        if label in retired:
            lines.extend(machine.forget(label, known_hosts, run, False, retired[label]))
            outages.pop(label, None)
        elif entry.get("enabled") is False:
            if label in live:
                lines.extend(machine.switch(entry, True, run, "hive live again"))
        else:
            registered = label in hives or machine.named_member(redis, label) is not None
            why = reason(label, targets[label], registered, now_ms, run, outages)
            if why and label not in live:
                lines.extend(machine.switch(entry, False, run, why))
                outages.pop(label, None)
    return [*lines, *restore(live, targets, retired, saved, known_hosts, run, now_ms)]
