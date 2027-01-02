"""Live check that a hive entry with no answer for an hour leaves the herdr list, that a machine of the operator stays,
and that the entry comes back under its name once its address answers."""

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from scripts.hive import machine, names, registry
from scripts.swarm_v2.herdr import hive_lifecycle
from scripts.swarm_v2.herdr.hive_entries import Memory

MINUTE = 60_000
OWN = "devbox"


class Herdr:
    """A herdr list whose machines answer by address; it refuses a question about an entry that is off."""

    def __init__(self, entries: dict[str, str]) -> None:
        self.entries = {label: {"target": target, "enabled": True} for label, target in entries.items()}
        self.answering: set[str] = set()

    def __call__(self, command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        out, code = "", 0
        if command[:2] == ["herdr", "--machine"]:
            entry = self.entries[command[2]]
            code = 0 if entry["enabled"] and entry["target"] in self.answering else 1
        elif command[0] == "ssh":
            code = 0 if self.answering & set(command) else 1
        elif command[2] == "list":
            out = json.dumps([{"id": label, "label": label, **entry} for label, entry in self.entries.items()])
        elif command[2] == "remove":
            del self.entries[command[3]]
        elif command[2] == "add":
            code = 0 if command[-1] in self.answering else 1
            if code == 0:
                self.entries[command[4]] = {"target": command[-1], "enabled": True}
        else:
            self.entries[command[3]]["enabled"] = command[2] == "enable"
        return subprocess.CompletedProcess(command, code, out, "")


def holds() -> bool:
    hive = names.fresh(set())
    target = f"ssh://worker@{hive}.invalid:2250"
    herdr = Herdr({hive: target, OWN: f"ssh://{OWN}.invalid"})
    outages: dict[str, hive_lifecycle.Outage] = {}
    saved: dict[str, hive_lifecycle.SavedMachine] = {}
    with tempfile.TemporaryDirectory() as folder:
        memory, hosts = Memory(Path(folder)), Path(folder) / "known_hosts"

        def after(first: int, last: int) -> list[str]:
            for minute in range(first, last + 1):
                now = (minute + 1) * MINUTE
                record = {"id": hive, "name": hive, "heartbeat_at": now, "beat_at": now}
                with (
                    patch.object(registry, "hives", return_value=[record]),
                    patch.object(machine, "removed", return_value={}),
                    patch.object(machine, "label_member", return_value=None),
                    patch.object(machine, "named_member", return_value=None),
                ):
                    hive_lifecycle.reconcile(Mock(), hosts, herdr, now, outages, saved, memory)
            return sorted(herdr.entries)

        both = sorted([hive, OWN])
        if after(0, 59) != both or after(60, 60) != [OWN]:
            return False
        herdr.answering.add(target)
        return after(61, 66) == both
