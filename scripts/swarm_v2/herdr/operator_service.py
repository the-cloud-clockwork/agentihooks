import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Any

from scripts.hive.auth import HiveError
from scripts.storage.errors import StoreError
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.herdr import hive_lifecycle
from scripts.swarm_v2.herdr.attach import Jump
from scripts.swarm_v2.herdr.endpoints import CERTIFICATE_SECONDS
from scripts.swarm_v2.herdr.hive_entries import Memory
from scripts.swarm_v2.herdr.publications import TransportRefused
from scripts.swarm_v2.herdr.reconcile import Report
from scripts.swarm_v2.herdr.upkeep import Attempt, Upkeep
from scripts.swarm_v2.kubernetes import jump
from scripts.swarm_v2.kubernetes.terminal import HostKeys
from scripts.swarm_v2.operator_auth import OPERATOR

TRANSPORT = "transport"
RENEW_SECONDS = CERTIFICATE_SECONDS // 2


def attempts(store: RedisStore) -> list[Attempt]:
    keys = HostKeys(store)
    return [
        attempt
        for slug in store.slugs()
        for attempt in keys.attempts(slug, store.execution_occupants(slug).values(), OPERATOR)
    ]


class Service:
    def __init__(
        self, upkeep: Upkeep, connect: Callable[[], RedisStore], clock: Callable[[], float] = time.time
    ) -> None:
        self.upkeep, self.connect, self.clock = upkeep, connect, clock
        self.synced: float | None = None
        self.outages: dict[str, hive_lifecycle.Outage] = {}
        self.machines: dict[str, hive_lifecycle.SavedMachine] = {}
        self.entries = Memory(upkeep.terminal.home.terminals)

    def _hive_run(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return self.upkeep.terminal.run(command)

    def run_pass(self) -> Report | None:
        try:
            store = self.connect()
            found = jump.recorded(store)
        except (TransportRefused, StoreError) as refused:
            self.entries.pause()
            return Report(refused={TRANSPORT: str(refused)})
        terminal = self.upkeep.terminal
        if found is not None and found != terminal.home.jump:
            terminal.home = replace(terminal.home, jump=found)
            self.upkeep.due = True
        now = self.clock()
        try:
            lines = hive_lifecycle.reconcile(
                store.redis,
                terminal.home.root / ".ssh" / "known_hosts",
                self._hive_run,
                int(now * 1000),
                self.outages,
                self.machines,
                self.entries,
            )
        except (HiveError, StoreError) as refused:
            self.entries.pause()
            return Report(refused={"hives": str(refused)})
        for line in lines:
            print(line, flush=True)
        if self.synced is not None and now - self.synced >= RENEW_SECONDS:
            self.upkeep.due = True
        report = self.upkeep.change(attempts(store))
        if report is not None:
            self.synced = now
        return report

    def saved(self) -> dict[str, Any]:
        jump = self.upkeep.terminal.home.jump
        return {
            "due": self.upkeep.due,
            "seen": self.upkeep.seen,
            "synced": self.synced,
            "hive_outages": {label: asdict(outage) for label, outage in self.outages.items()},
            "hive_machines": {label: asdict(saved) for label, saved in self.machines.items()},
            "hive_entries": self.entries.saved(),
            "jump": None if jump is None else asdict(jump),
        }

    def resume(self, saved: dict[str, Any]) -> None:
        self.upkeep.due, self.upkeep.seen, self.synced = saved["due"], saved["seen"], saved["synced"]
        self.outages = {label: hive_lifecycle.Outage(**value) for label, value in saved.get("hive_outages", {}).items()}
        self.machines = {
            label: hive_lifecycle.SavedMachine(value["target"], tuple(value["host_keys"]), value["failed_at"])
            for label, value in saved.get("hive_machines", {}).items()
        }
        self.entries.resume(saved.get("hive_entries"))
        if saved["jump"] is not None:
            terminal = self.upkeep.terminal
            terminal.home = replace(terminal.home, jump=Jump(**saved["jump"]))
