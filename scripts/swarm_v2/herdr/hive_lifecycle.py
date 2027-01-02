"""Disable a hive machine unreachable for fifteen minutes while its hive is not live and enable it once the hive is live
again, drop one after an hour without an answer and bring it back when it answers, remove the machines an explicit
hive remove retired, and add a live hive's machine back from the target and host keys saved while herdr held it."""

import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.hive import auth, machine, names, registry
from scripts.hive.auth import HiveError
from scripts.swarm_v2.herdr import hive_entries
from scripts.swarm_v2.herdr.capabilities import STATUS_SERVER
from scripts.swarm_v2.herdr.hive_entries import Dropped, Kept, Memory, drop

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
    host = machine.known_host(machine.addressed_target(target, known_hosts.with_name("config")))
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
        before, target = saved.get(label), targets[label]
        failed_at = before.failed_at if before and before.target == target else None
        saved[label] = SavedMachine(target, host_keys(known_hosts, target), failed_at)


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


def restore(
    live: dict[str, dict[str, Any]],
    targets: dict[str, str],
    retired: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    config = known_hosts.with_name("config")
    held = {machine.endpoint(machine.addressed_target(target, config)) for target in targets.values()}
    lines: list[str] = []
    for label in sorted((live.keys() & saved.keys()) - targets.keys() - retired.keys()):
        if machine.pod_hive(label) and names.valid(machine.pod_hive(label) or ""):
            continue
        entry = saved[label]
        endpoint = machine.endpoint(machine.addressed_target(entry.target, config))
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
        saved[label] = replace(entry, failed_at=None)
        lines.append(f"restored herdr machine {label} from {entry.target}")
    return lines


def renew(
    listed: dict[str, dict[str, Any]],
    labels: set[str],
    targets: dict[str, str],
    saved: dict[str, SavedMachine],
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> list[str]:
    """Saves the labelled machines that hold an address again under the name the ssh settings give it."""
    lines: list[str] = []
    for label in sorted(labels):
        if waiting(saved[label], now_ms):
            continue
        try:
            named = machine.renew(listed[label], known_hosts.with_name("config"), run)
        except HiveError as failed:
            saved[label] = replace(saved[label], failed_at=now_ms)
            lines.append(f"could not renew herdr machine {label}: {failed}")
            continue
        if named:
            targets[label] = named
            saved[label] = replace(saved[label], target=named, failed_at=None)
            lines.append(f"renewed herdr machine {label} as {named}")
    return lines


@dataclass
class Look:
    """One pass over the herdr list: what it read and what it remembers."""

    redis: "StoreClient"
    known_hosts: Path
    run: Callable[..., subprocess.CompletedProcess[str]]
    now_ms: int
    outages: dict[str, Outage]
    saved: dict[str, SavedMachine]
    memory: Memory
    listed: dict[str, dict[str, Any]]
    targets: dict[str, str]
    hives: dict[str, dict[str, Any]]
    live: dict[str, dict[str, Any]]
    retired: dict[str, str]

    @property
    def config(self) -> Path:
        return self.known_hosts.with_name("config")

    def asks(self, label: str) -> tuple[bool, list[str]]:
        """Whether an entry answered, after turning it on or off where that is due."""
        entry, switched = self.listed[label], self.memory.by_sync(self.turned_off())
        if entry.get("enabled") is False:
            answered = label in self.saved and machine.answers(self.targets[label], self.config, self.run)
            if not (answered and label in self.live and label in switched):
                return answered, []
            switched.discard(label)
            return True, machine.switch(entry, True, self.run, "hive live again")
        switched.discard(label)
        registered = label in self.hives or bool(machine.named_member(self.redis, label) or machine.pod_hive(label))
        why = reason(label, self.targets[label], registered, self.now_ms, self.run, self.outages)
        answered = label not in self.outages
        if not why or label in self.live:
            return answered, []
        lines = machine.switch(entry, False, self.run, why)
        self.outages.pop(label, None)
        switched.add(label)
        return False, lines

    def turned_off(self) -> set[str]:
        return {label for label, entry in self.listed.items() if entry.get("enabled") is False and label in self.saved}

    def silent(self, label: str) -> str:
        """Why a silent entry is dropped now, or nothing while it stays."""
        lost = self.memory.lost_pod(label, self.hives.get(label), self.now_ms)
        counted = self.memory.count(label, self.targets[label], self.now_ms)
        if counted < (1 if lost else hive_entries.SILENT_MS):
            return ""
        if self.listed[label].get("enabled") is not False and machine.answers(
            self.targets[label], self.config, self.run
        ):
            self.memory.silent.pop(label, None)
            return ""
        return "its hive runs as one pod now" if lost else f"no answer for {hive_entries.SILENT_MS // 60_000} minutes"

    def inspect(self, label: str) -> list[str]:
        if label in self.retired:
            self.outages.pop(label, None)
            self.memory.forget(label)
            return machine.forget(label, self.known_hosts, self.run, False, self.retired[label])
        answered, lines = self.asks(label)
        if label not in self.saved:
            return lines
        if answered:
            self.memory.lost_pod(label, self.hives.get(label), self.now_ms)
            self.memory.silent.pop(label, None)
            return lines
        why = self.silent(label)
        if why:
            by_hand = label in self.turned_off() - self.memory.by_sync(self.turned_off())
            keys = self.saved[label].host_keys
            lines.append(drop(self.listed[label], keys, by_hand, self.memory.kept, self.run, self.now_ms, why))
            del self.listed[label], self.targets[label], self.saved[label]
            self.outages.pop(label, None)
            self.memory.forget(label)
        return lines

    def forget_key(self, target: str) -> None:
        """Takes the host key of a pod address nothing holds any more; a machine at the plain port may be his own."""
        endpoint = machine.endpoint(machine.addressed_target(target, self.config))
        others = [*self.targets.values(), *(entry.target for entry in self.saved.values())]
        others += [entry.target for entry in self.memory.kept.read().values()]
        held = {machine.endpoint(machine.addressed_target(other, self.config)) for other in others}
        if not endpoint or ":" not in endpoint or endpoint in held or not host_keys(self.known_hosts, target):
            return
        host = machine.known_host(machine.addressed_target(target, self.config))
        command = ["ssh-keygen", "-R", host, "-f", str(self.known_hosts)]
        machine.run_checked(self.run, command, None, machine.SSH_TIMEOUT_S)

    def bring_back(self) -> list[str]:
        lines: list[str] = []
        for label, entry in sorted(self.memory.kept.read().items()):
            over = label in self.retired or self.now_ms - entry.at_ms >= hive_entries.KEPT_MS
            if over or (label in self.listed and entry.settled(self.now_ms)):
                self.memory.kept.put(label, None)
                self.forget_key(entry.target)
            elif label not in self.listed and not entry.rests(self.now_ms) and self.room(label, entry):
                lines.append(self.add_again(label, entry))
        return lines

    def room(self, label: str, entry: Dropped) -> bool:
        """Whether a pod stands behind a dropped entry and no other entry shows it."""
        hive = self.live.get(label)
        if hive is None or hive.get("draining") == "yes" or not hive_entries.stands(label, hive, self.now_ms):
            return False
        pod_of = machine.pod_hive(label)
        shown = pod_of in self.targets if pod_of else replaced(label, self.targets, self.live)
        held = {machine.endpoint(machine.addressed_target(target, self.config)) for target in self.targets.values()}
        return not shown and machine.endpoint(machine.addressed_target(entry.target, self.config)) not in held

    def add_again(self, label: str, entry: Dropped) -> str:
        add = ["herdr", "machine", "add", "--label", label, "--remote-session", entry.session, entry.target]
        try:
            trust(self.known_hosts, entry.host_keys)
            machine.run_checked(self.run, add, None, machine.HERDR_TIMEOUT_S)
        except HiveError as failed:
            self.memory.kept.put(label, replace(entry, tried_ms=self.now_ms))
            return f"could not bring back herdr entry {label}: {failed}"
        self.targets[label] = entry.target
        self.memory.kept.put(label, None)
        if entry.off:
            machine.switch(machine.saved_machines(self.run)[label], False, self.run, "turned off by hand before")
        return f"brought back herdr entry {label} at {entry.target}"

    def discover(self) -> None:
        """Saves the address a pod of a live hive reports, where no entry, saved address or dropped entry is of that
        hive and the host key is trusted; the restore then adds it under the hive code."""
        labels = self.targets.keys() | self.saved.keys() | self.memory.kept.read().keys()
        shown = {self.hives[label]["name"] for label in labels if label in self.hives}
        for name in sorted({str(hive["name"]) for hive in self.live.values()} - shown - self.retired.keys()):
            members: dict[str, dict[str, Any]] = self.live[name].get("members", {}) if names.valid(name) else {}
            for member in registry.live_members({"members": members}, self.now_ms):
                target = machine.terminal_target(members[member].get("terminal_target"))
                if target and (keys := host_keys(self.known_hosts, target)):
                    self.saved[name] = SavedMachine(target, keys, None)
                    break

    def prune(self) -> None:
        """Forgets a saved address no list has held for an hour."""
        for label in sorted(self.saved.keys() - self.targets.keys()):
            if self.memory.count(label, "", self.now_ms) >= hive_entries.SILENT_MS:
                target = self.saved.pop(label).target
                self.memory.forget(label)
                self.forget_key(target)
        for label in self.memory.labels() - self.targets.keys() - self.saved.keys():
            self.memory.forget(label)


def reconcile(
    redis: "StoreClient",
    known_hosts: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
    outages: dict[str, Outage],
    saved: dict[str, SavedMachine],
    memory: Memory,
) -> list[str]:
    listed = machine.saved_machines(run)
    targets = {label: entry["target"] for label, entry in listed.items()}
    dropped = memory.kept.read().keys()
    for label in dropped - targets.keys():
        saved.pop(label, None)
    records, labels = registry.hives(redis), targets.keys() | saved.keys() | dropped
    retired = retirements(redis, records, labels)
    hives = by_label(redis, records, labels)
    live = {label: hive for label, hive in hives.items() if registry.live(hive, now_ms)}
    record(saved, targets, set(hives), retired, known_hosts)
    for label in set(outages) - targets.keys():
        del outages[label]
    look = Look(redis, known_hosts, run, now_ms, outages, saved, memory, listed, targets, hives, live, retired)
    lines: list[str] = []
    for label in sorted(listed):
        lines.extend(look.inspect(label))
    renewable = (live.keys() & listed.keys()) - retired.keys()
    lines.extend(renew(listed, renewable, targets, saved, known_hosts, run, now_ms))
    lines.extend(look.bring_back())
    look.discover()
    lines.extend(restore(live, targets, retired, saved, known_hosts, run, now_ms))
    look.prune()
    return lines


def drop_named(
    label: str,
    state: Mapping[str, Any],
    home: Path,
    kept: Kept,
    run: Callable[..., subprocess.CompletedProcess[str]],
    now_ms: int,
) -> str:
    """Drops one entry by its label, refused for anything the sync's saved state does not hold as a hive's."""
    entry = machine.saved_machines(run).get(label)
    if label not in state.get("hive_machines", {}) or entry is None:
        raise HiveError(f"{label} is no hive entry in the herdr list of this machine")
    keys = host_keys(home / ".ssh" / "known_hosts", entry["target"])
    off = entry.get("enabled") is False
    memory = Memory(kept.path.parent)
    memory.resume(state.get("hive_entries"))
    by_hand = off and label not in memory.by_sync({label})
    return drop(entry, keys, by_hand, kept, run, now_ms, "asked for by name")
