from typing import Any


class Unlaunched:
    # ruleid: revive-play-ends-master-inside-launch
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and len(seen["slave"]) == 1


class Launching:
    # ruleid: revive-play-ends-master-inside-launch
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and bool(seen["launching"]) and len(seen["slave"]) == 1


class Launched:
    # ok: revive-play-ends-master-inside-launch
    def seated(self, seen: dict[str, Any]) -> bool:
        return len(seen["master"]) == 1 and not seen["launching"] and len(seen["slave"]) == 1


class Looked:
    def see(self) -> dict[str, Any]:
        return {"master": [{}], "slave": [{}], "launching": []}

    # ok: revive-play-ends-master-inside-launch
    def seated(self) -> bool:
        seen = self.see()
        masters, slaves = seen["master"], seen["slave"]
        return len(masters) == 1 and not seen["launching"] and len(slaves) == 1
