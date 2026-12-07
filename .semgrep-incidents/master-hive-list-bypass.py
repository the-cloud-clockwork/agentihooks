from typing import Any

from scripts.hive import placement


class Launch:
    # ruleid: master-hive-list-bypass
    def _select(self, config: Any, lane: str, task: str, excluded: Any = None) -> Any:
        hives = [hive for hive in self.hives() if hive["id"] not in (excluded or ())]
        return placement.place_master("claude", "", config.repo, hives, 0)


class ListedLaunch:
    # ok: master-hive-list-bypass
    def _select(self, config: Any, lane: str, task: str, excluded: Any = None) -> Any:
        hives = self.hives()
        hosts = placement.master_hosts(hives, config.master_hives, 0) if lane == placement.MASTER else hives
        hives = [hive for hive in hosts if hive["id"] not in (excluded or ())]
        return placement.place_master("claude", "", config.repo, hives, 0)


class PlaceableLaunch:
    # ok: master-hive-list-bypass
    def _select(self, config: Any, lane: str, task: str, excluded: Any = None) -> Any:
        hosts, waiting = self._placeable(config, lane, 0)
        hives = [hive for hive in hosts if hive["id"] not in (excluded or ())]
        return placement.place_master("claude", "", config.repo, hives, 0)


# ruleid: master-hive-list-bypass
def target(store: Any, config: Any, master: Any, now_ms: int, to: str = "") -> Any:
    hives = placement.for_swarm(store.hives(), config.slug)
    return placement.place("master", master.harness, master.account, "", config.repo, hives, now_ms)


# ok: master-hive-list-bypass
def target(store: Any, config: Any, master: Any, now_ms: int, to: str = "") -> Any:
    hives = placement.master_hosts(placement.for_swarm(store.hives(), config.slug), config.master_hives, now_ms)
    return placement.place("master", master.harness, master.account, "", config.repo, hives, now_ms)


class LateLaunch:
    # ok: master-hive-list-bypass
    def _select(self, config: Any, lane: str, task: str, excluded: Any = None) -> Any:
        # ruleid: master-hive-list-late
        hives = [hive for hive in self.hives() if hive["id"] not in (excluded or ())]
        hosts = placement.master_hosts(hives, config.master_hives, 0)
        return placement.place_master("claude", "", config.repo, hosts, 0)


class Runtime:
    # ruleid: master-hive-list-bypass
    def _master_home(self, lane: str, refused: str) -> str:
        return refused

    # ok: master-hive-list-bypass
    def _on_master_hive(self, store: Any, listed: list[str], host: str, at: int) -> None:
        if refused := placement.master_home_refusal(store.hives(), listed, host, at):
            raise ValueError(refused)
