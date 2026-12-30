"""Disable a hive machine unreachable for fifteen minutes while its hive is not live and enable it once the hive is live
again, remove only the machines an explicit hive remove retired, and add a live hive's machine back from the target
and host keys saved while herdr held it."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.hive import auth, machine, names, registry
from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr.capabilities import STATUS_SERVER

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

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


def waiting(entry: SavedMachine, now_ms: int) -> bool:
    return entry.failed_at is not None and now_ms - entry.failed_at < RESTORE_RETRY_MS


def by_label(redis: "StoreClient", records: list[dict[str, Any]], labels: set[str]) -> dict[str, dict[str, Any]]:
    ids = {hive["id"]: hive for hive in records}
    named = {hive["name"]: hive for hive in records}
    found = dict(named)
    for label in labels - named.keys():
        member = machine.label_member(redis, label)
        hive = ids.get(member or "") or named.get(machine.pod_hive(label) or "")
        if hive is not None:
            found[label] = hive
    return found


def retirements(redis: "StoreClient", records: list[dict[str, Any]], labels: set[str]) -> dict[str, str]:
    """The removal reason of each label: its own, else that of the hive it is a terminal of. The member records, which
    a joined host may not read, are read only when a pod of a removed hive is named."""
    removed = machine.removed(redis)
    pods = {label for label in labels - removed.keys() if machine.pod_hive(label) in removed}
    own = machine.carried([*records, *auth.members(redis).values()]) if pods else set[str]()
    retired = {label: removed[hive] for label in pods if (hive := machine.terminal_hive(label, own)) in removed}
    return {**removed, **retired}


def replaced(label: str, targets: dict[str, str], live: dict[str, dict[str, Any]]) -> bool:
    pods = {held: hive for held in targets if (hive := machine.pod_hive(held))}
    identity = live.get(label, {}).get("id")
    return any(
        hive == label
        or (
            held in live
            and (label in machine.carried([live[held]]) or bool(identity) and live[held].get("id") == identity)
        )
        for held, hive in pods.items()
    )


def pod_targets(hive: dict[str, Any], now_ms: int) -> dict[str, str]:
    members = hive.get("members", {})
    return {
        f"{hive['name']}-{ordinal}": target
        for member in registry.live_members(hive, now_ms)
        if (ordinal := machine.pod_ordinal(member))
        and (target := machine.terminal_target(members[member].get("terminal_target")))
    }


def discover(
    live: dict[str, dict[str, Any]],
    retired: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    now_ms: int,
) -> None:
    for hive in list(live.values()):
        if hive["name"] in retired or hive.get("draining") == "yes":
            continue
        keys = {
            " ".join(line.split()[1:3])
            for label, entry in saved.items()
            if live.get(label, {}).get("id") == hive["id"] and label not in retired
            for line in entry.host_keys
            if len(line.split()) >= 3 and not line.startswith("@")
        }
        if not keys:
            continue
        for label, target in pod_targets(hive, now_ms).items():
            if label in retired or label in live and live[label]["id"] != hive["id"]:
                continue
            existing = {" ".join(line.split()[1:3]) for line in host_keys(known_hosts, target)}
            if existing - keys:
                continue
            previous = saved.get(label)
            if previous is None or previous.target != target or not previous.host_keys:
                rebound = tuple(f"{machine.known_host(target)} {key}" for key in sorted(keys))
                saved[label] = SavedMachine(target, rebound, None)
            live[label] = hive


def retarget(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    lines: list[str] = []
    for label in sorted(targets.keys() & saved.keys() & live.keys()):
        entry = saved[label]
        if targets[label] == entry.target or pod_targets(live[label], now_ms).get(label) != entry.target:
            continue
        trust(known_hosts, entry.host_keys)
        try:
            machine.run_checked(
                run,
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    entry.target,
                    "herdr",
                    *STATUS_SERVER,
                ],
                None,
                machine.SSH_TIMEOUT_S,
            )
        except HiveError:
            continue
        listed = machine.saved_machines(run)
        machine.run_checked(run, ["herdr", "machine", "remove", listed[label]["id"]], None, machine.HERDR_TIMEOUT_S)
        del targets[label]
        lines.append(f"moved herdr machine {label} from its old address")
    return lines


def retire_legacy(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    saved: dict[str, SavedMachine],
    outages: dict[str, Outage],
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    lines: list[str] = []
    if not any(pod_targets(hive, now_ms) for hive in live.values()):
        return lines
    listed = machine.saved_machines(run)
    for label in sorted(listed):
        hive = live.get(label)
        if hive is None or machine.pod_hive(label) == hive["name"]:
            continue
        pods = pod_targets(hive, now_ms)
        if not any(
            targets.get(pod) == target and live.get(pod, {}).get("id") == hive["id"] and reachable(pod, run)
            for pod, target in pods.items()
        ):
            continue
        machine.run_checked(run, ["herdr", "machine", "remove", listed[label]["id"]], None, machine.HERDR_TIMEOUT_S)
        saved.pop(label, None)
        outages.pop(label, None)
        lines.append(f"removed herdr machine {label}: live pod terminal reachable")
    return lines


def restore(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    retired: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    held = {machine.endpoint(target) for target in targets.values()}
    lines: list[str] = []
    for label in sorted((live.keys() & saved.keys()) - targets.keys() - retired.keys()):
        entry = saved[label]
        endpoint = machine.endpoint(entry.target)
        if live[label].get("draining") == "yes" or endpoint in held or waiting(entry, now_ms):
            continue
        if machine.pod_hive(label) != live[label].get("name") and replaced(label, targets, live):
            continue
        held.add(endpoint)
        add = ["herdr", "machine", "add", "--label", label, "--remote-session", machine.REMOTE_SESSION, entry.target]
        try:
            trust(known_hosts, entry.host_keys)
            machine.run_checked(run, add, None, machine.HERDR_TIMEOUT_S)
        except HiveError as failed:
            saved[label] = replace(entry, failed_at=now_ms)
            lines.append(f"could not restore herdr machine {label}: {failed}")
            continue
        targets[label] = entry.target
        lines.append(f"restored herdr machine {label} from {entry.target}")
    return lines


def reconcile(
    redis: "StoreClient",
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
    outages: dict[str, Outage],
    saved: dict[str, SavedMachine],
) -> list[str]:
    listed = machine.saved_machines(run)
    targets = {label: entry["target"] for label, entry in listed.items()}
    records, labels = registry.hives(redis), targets.keys() | saved.keys()
    retired = retirements(redis, records, labels)
    hives = by_label(redis, records, labels)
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
            if label in live and reachable(label, run):
                lines.extend(machine.switch(entry, True, run, "hive live again"))
        else:
            registered = label in hives or bool(machine.named_member(redis, label) or machine.pod_hive(label))
            why = reason(label, targets[label], registered, now_ms, run, outages)
            if why and label not in live:
                lines.extend(machine.switch(entry, False, run, why))
                outages.pop(label, None)
    discover(live, retired, saved, known_hosts, now_ms)
    lines.extend(retarget(live, targets, saved, known_hosts, run, now_ms))
    lines.extend(restore(live, targets, retired, saved, known_hosts, run, now_ms))
    lines.extend(retire_legacy(live, targets, saved, outages, run, now_ms))
    return lines
