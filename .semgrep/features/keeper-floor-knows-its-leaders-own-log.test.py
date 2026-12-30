from typing import Any

from scripts.stream_keeper import mend


class Forgets:
    async def repair(self, client: Any, stream: Any) -> mend.Floor:
        last, void = 12657, 0
        # ruleid: keeper-floor-knows-its-leaders-own-log
        return mend.Floor(last, void)


class Knows:
    async def tail(self, client: Any, stream: Any) -> frozenset[int]:
        return frozenset({12658, 12659})

    async def repair(self, client: Any, stream: Any) -> mend.Floor:
        last, void = 12657, 0
        # ok: keeper-floor-knows-its-leaders-own-log
        return mend.Floor(last, void, await self.tail(client, stream))


def measured(keys: int) -> mend.Floor:
    # ok: keeper-floor-knows-its-leaders-own-log
    return mend.Floor(keys // 2, 0)
