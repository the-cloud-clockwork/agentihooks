from typing import Any

from scripts.hive import reports
from scripts.swarm import local_slots


# ruleid: feature-hive-workstation-limit-counts-every-session
def loaded_hives(store: Any) -> list[dict[str, Any]]:
    return [{**hive, "agents": len(store.slugs())} for hive in store.hives()]


# ruleid: feature-hive-workstation-limit-counts-every-session
def _full(self: Any, hive: str, reserved: int) -> str:
    live = sum(1 for slug in self.store.slugs() for _ in self.store.agents(slug))
    return f"{live} agents on the hive" if live + reserved >= 20 else ""


# ruleid: feature-hive-workstation-limit-counts-every-session
def _workstation_room(self: Any, machine: str, running: int) -> int:
    return local_slots.maximum(self.store, self.slug, running) - running


# ruleid: feature-hive-workstation-limit-counts-every-session
def reserve_room(self: Any, running: int) -> int:
    return local_slots.maximum(self.store, self.slug, running)


# ruleid: feature-hive-workstation-limit-counts-every-session
def workstation_bound(store: Any, bound: int) -> int:
    return bound


class Counted:
    # ok: feature-hive-workstation-limit-counts-every-session
    def loaded_hives(self, store: Any, reading: dict[str, Any]) -> list[dict[str, Any]]:
        hives = store.hives()
        for hive in hives:
            if hive["id"] == "root":
                counted = reports.sessions_on(store, hive["id"], reading)
                hive["agents"] = counted
        return hives

    # ok: feature-hive-workstation-limit-counts-every-session
    def _full(self, hive: str, reserved: int) -> str:
        live = 0
        if hive == "root":
            live = max(live, reports.sessions_on(self.store, hive, self.reading))
        return f"{live} agents on the hive" if live + reserved >= 20 else ""

    # ok: feature-hive-workstation-limit-counts-every-session
    def _workstation_room(self, machine: str, running: int) -> int:
        maximum = local_slots.maximum(self.store, self.slug, running)
        maximum = local_slots.workstation_bound(self.store, machine, "eng", maximum, running, self.reading)
        return maximum - running

    # ok: feature-hive-workstation-limit-counts-every-session
    def reserve_room(self, running: int) -> int:
        bound = local_slots.maximum(self.store, self.slug, running)
        bound = local_slots.workstation_bound(self.store, "root", "eng", bound, running, self.reading)
        return bound

    # ok: feature-hive-workstation-limit-counts-every-session
    def workstation_bound(self, machine: str, bound: int, running: int) -> int:
        outside = max(0, reports.sessions_on(self.store, machine, self.reading) - running)
        return min(bound, max(0, 20 - outside))
