"""The herdr entries of hives that give no answer: one function takes an entry out of this machine's list and keeps
what its return needs, the silence of each entry is counted while the hub is reached, and a dropped entry comes back."""

import json
import os
import subprocess
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from hooks.compat import fcntl
from scripts.hive import machine, registry
from scripts.hive.auth import HiveError

SILENT_MS = 60 * 60 * 1000
GAP_MS = 5 * 60 * 1000
RETRY_MS = 5 * 60 * 1000
SETTLED_MS = 60 * 1000
KEPT_MS = 30 * 24 * 60 * 60 * 1000
FILE = "dropped-hive-entries.json"

Run = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class Dropped:
    target: str
    session: str
    host_keys: tuple[str, ...]
    off: bool
    at_ms: int
    tried_ms: int

    def rests(self, now_ms: int) -> bool:
        return 0 <= now_ms - self.tried_ms < RETRY_MS

    def settled(self, now_ms: int) -> bool:
        """Whether the drop is done, so that a listed entry of this label is one somebody added since."""
        return not 0 <= now_ms - self.at_ms < SETTLED_MS


@dataclass(frozen=True)
class Silence:
    target: str
    counted_ms: int
    seen_ms: int | None


class Kept:
    """The dropped entries of this machine, in one file the command and the sync share."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / FILE

    def read(self) -> dict[str, Dropped]:
        """The dropped entries; an unreadable file is set aside, since it must not stop the sync of the others."""
        try:
            stored: dict[str, dict[str, Any]] = json.loads(self.path.read_text())
            return {label: Dropped(host_keys=tuple(row.pop("host_keys")), **row) for label, row in stored.items()}
        except FileNotFoundError:
            return {}
        except (ValueError, TypeError, AttributeError, KeyError) as unreadable:
            aside = self.path.with_suffix(".unreadable")
            os.replace(self.path, aside)
            print(f"set aside {aside}: {type(unreadable).__name__}: {unreadable}", flush=True)
            return {}

    @contextmanager
    def _locked(self) -> Generator[None]:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def put(self, label: str, entry: Dropped | None) -> None:
        with self._locked():
            rows = self.read()
            if entry is None:
                rows.pop(label, None)
            else:
                rows[label] = entry
            staged = self.path.with_suffix(".new")
            staged.write_text(json.dumps({name: asdict(row) for name, row in rows.items()}))
            os.replace(staged, self.path)


def drop(
    saved: Mapping[str, Any], host_keys: tuple[str, ...], off: bool, kept: Kept, run: Run, now_ms: int, why: str
) -> str:
    """Takes one entry out of the herdr list of this machine; the hive, its pods and its login stay as they are."""
    label = saved["label"]
    session = saved.get("session") or machine.REMOTE_SESSION
    kept.put(label, Dropped(saved["target"], session, host_keys, off, now_ms, now_ms))
    try:
        machine.run_checked(run, ["herdr", "machine", "remove", saved["id"]], None, machine.HERDR_TIMEOUT_S)
    except HiveError:
        if any(entry["id"] == saved["id"] for entry in machine.saved_machines(run).values()):
            kept.put(label, None)
        raise
    return f"dropped herdr entry {label}: {why}"


def stands(label: str, hive: Mapping[str, Any], now_ms: int) -> bool:
    """Whether a pod stands behind a label; a hive of one pod carries no number and stands behind the first."""
    ordinal = "" if label == hive["name"] else machine.pod_ordinal(label)
    live = registry.live_members(hive, now_ms)
    if not ordinal or not live:
        return True
    numbered = {machine.pod_ordinal(member) for member in live} - {""}
    return ordinal in numbered if numbered else int(ordinal) < len(live)


class Memory:
    """What the sync remembers of each entry between its passes, and the entries it or the command dropped."""

    def __init__(self, folder: Path) -> None:
        self.kept = Kept(folder)
        self.silent: dict[str, Silence] = {}
        self.switched: set[str] | None = set()
        self.stood: set[str] = set()

    def count(self, label: str, target: str, now_ms: int) -> int:
        """The counted silence of a label; the time since the last look counts only when that look was recent."""
        before = self.silent.get(label)
        if before is None or before.target != target:
            before = Silence(target, 0, None)
        gap = 0 if before.seen_ms is None else now_ms - before.seen_ms
        counted = before.counted_ms + (gap if 0 <= gap <= GAP_MS else 0)
        self.silent[label] = Silence(target, counted, now_ms)
        return counted

    def pause(self) -> None:
        """A pass that did not reach the hub: the time until the next one does not count."""
        self.silent = {label: replace(silence, seen_ms=None) for label, silence in self.silent.items()}

    def forget(self, label: str) -> None:
        self.silent.pop(label, None)
        self.stood.discard(label)
        if self.switched is not None:
            self.switched.discard(label)

    def labels(self) -> set[str]:
        return self.silent.keys() | self.stood | (self.switched or set())

    def by_sync(self, off: set[str]) -> set[str]:
        """The entries the sync turned off itself. A state saved before this was recorded names none, and until then
        the sync alone turned a hive's entry off."""
        if self.switched is None:
            self.switched = set(off)
        return self.switched

    def lost_pod(self, label: str, hive: Mapping[str, Any] | None, now_ms: int) -> bool:
        """Whether the pod that stood behind a label is gone because its hive now runs as one pod."""
        if hive is None or not registry.live(hive, now_ms):
            return False
        live = registry.live_members(hive, now_ms)
        if stands(label, hive, now_ms):
            if live:
                self.stood.add(label)
            return False
        return label in self.stood and not any(machine.pod_ordinal(member) for member in live)

    def saved(self) -> dict[str, Any]:
        return {
            "silent": {label: asdict(silence) for label, silence in self.silent.items()},
            "switched": None if self.switched is None else sorted(self.switched),
            "stood": sorted(self.stood),
        }

    def resume(self, saved: Mapping[str, Any] | None) -> None:
        if saved is None:
            self.switched = None
            return
        self.silent = {label: Silence(**row) for label, row in saved["silent"].items()}
        self.switched = None if saved["switched"] is None else set(saved["switched"])
        self.stood = set(saved["stood"])
