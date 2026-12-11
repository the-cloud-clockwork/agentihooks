from scripts.swarm.store import MASTER, SLAVE
from scripts.swarm_v2.runtime.base import HIVE_LANES


def _master_only_hive_lane(lane: str, task: dict) -> bool:
    # ruleid: feature-slave-seat-hive-placement
    return lane in HIVE_LANES or lane == "master" or bool(task.get("hive"))


def _hive_lane(lane: str, task: dict) -> bool:
    # ok: feature-slave-seat-hive-placement
    return lane in HIVE_LANES or lane in (MASTER, SLAVE) or bool(task.get("hive"))
