from typing import Any


def counted(found: Any, server: str) -> bool:
    return any(server in one.peers for one in found.copies)


def read(monitors: Any) -> Any:
    return None


class GoesOnAtOnce:
    async def gone(self, monitors: Any, name: str, server: str, before: Any) -> Any:
        while True:
            found = read(monitors)
            now = next((one for one in found.copies if one.server == server), None)
            # ruleid: keeper-waits-until-a-copy-is-let-go
            if found.leader or now is None or (now != before and not now.waiting):
                return found


class GoesOnWhileCounted:
    async def gone(self, monitors: Any, name: str, server: str, before: Any) -> Any:
        while True:
            found = read(monitors)
            now = next((one for one in found.copies if one.server == server), None)
            # ruleid: keeper-waits-until-a-copy-is-let-go
            if found.leader or counted(found, server) or now is None:
                return found


class WaitsUntilLetGo:
    async def gone(self, monitors: Any, name: str, server: str, before: Any) -> Any:
        while True:
            found = read(monitors)
            now = next((one for one in found.copies if one.server == server), None)
            out = now is None or (now != before and not now.waiting)
            # ok: keeper-waits-until-a-copy-is-let-go
            if found.leader or (out and not counted(found, server)):
                return found
