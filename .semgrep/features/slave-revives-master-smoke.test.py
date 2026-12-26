from typing import Any

REVIVE_GRACE_MS = 120_000


class Red(Exception):
    pass


class Bad:
    # ruleid: feature-slave-revives-master-smoke
    def back(self, masters: list[dict[str, Any]], since_ms: int) -> dict[str, Any]:
        return masters[0]


class Inverted:
    # ruleid: feature-slave-revives-master-smoke
    def back(self, masters: list[dict[str, Any]], since_ms: int) -> dict[str, Any]:
        late = masters[0]["started_at"] - since_ms
        if late < REVIVE_GRACE_MS:
            raise Red(f"the next master started {late // 1000} s after the slave was woken")
        return masters[0]


class Good:
    # ok: feature-slave-revives-master-smoke
    def back(self, masters: list[dict[str, Any]], since_ms: int) -> dict[str, Any]:
        late = masters[0]["started_at"] - since_ms
        if late >= REVIVE_GRACE_MS:
            raise Red(f"the next master started {late // 1000} s after the slave was woken")
        return masters[0]


class Unlaunched:
    # ruleid: feature-slave-revives-master-smoke
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and len(seen["slave"]) == 1


class Launching:
    # ruleid: feature-slave-revives-master-smoke
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and bool(seen["launching"]) and len(seen["slave"]) == 1


class Launched:
    # ok: feature-slave-revives-master-smoke
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and not seen["launching"] and len(seen["slave"]) == 1
