from collections.abc import Callable
from typing import Any


def unlaunched() -> Callable[[dict[str, Any]], bool]:
    # ruleid: revive-play-ends-master-inside-launch
    def seated(seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and len(seen["slave"]) == 1

    return seated


def launching() -> Callable[[dict[str, Any]], bool]:
    # ruleid: revive-play-ends-master-inside-launch
    def seated(seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and bool(seen["launching"]) and len(seen["slave"]) == 1

    return seated


def launched() -> Callable[[dict[str, Any]], bool]:
    # ok: revive-play-ends-master-inside-launch
    def seated(seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and not seen["launching"] and len(seen["slave"]) == 1

    return seated


def looked(see: Callable[[], dict[str, Any]]) -> Callable[[], bool]:
    # ok: revive-play-ends-master-inside-launch
    def seated() -> bool:
        seen = see()
        masters, slaves = seen["master"], seen["slave"]
        return len(masters) == 1 and not seen["launching"] and len(slaves) == 1

    return seated
