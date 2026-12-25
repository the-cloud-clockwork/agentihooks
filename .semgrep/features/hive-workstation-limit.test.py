from typing import Any

from scripts.hive import reports


# ruleid: feature-hive-workstation-limit-counts-every-session
def loaded_hives(store: Any) -> list[dict[str, Any]]:
    return [{**hive, "agents": len(store.slugs())} for hive in store.hives()]


# ruleid: feature-hive-workstation-limit-counts-every-session
def _full(self: Any, hive: str, reserved: int) -> str:
    live = sum(1 for slug in self.store.slugs() for _ in self.store.agents(slug))
    return f"{live} agents on the hive" if live + reserved >= 20 else ""


# ruleid: feature-hive-workstation-limit-counts-every-session
def _workstation_room(self: Any, machine: str, running: int) -> int:
    return self.maximum(machine) - running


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
        outside = 0
        if machine == "root":
            outside = max(0, reports.sessions_on(self.store, machine, self.reading) - running)
        return self.maximum(machine) - outside - running
