from typing import Any

from scripts.stream_keeper import mend


class Forgets:
    async def repair(self, client: Any, stream: Any) -> mend.Floor:
        last, void, own = 12657, 0, frozenset({12658, 12659})
        # ruleid: keeper-knows-where-its-own-log-parts-from-the-newest-copy
        return mend.Floor(last, void, own)

    def owed(self, rows: list[tuple[int, str]], shown: dict[str, int]) -> list[tuple[int, str]]:
        # ruleid: keeper-knows-where-its-own-log-parts-from-the-newest-copy
        return mend.owed(rows, shown, set(), True, frozenset())


class Knows:
    async def repair(self, client: Any, stream: Any) -> mend.Floor:
        last, void, own, apart = 12657, 0, frozenset({12658, 12659}), frozenset({12659})
        # ok: keeper-knows-where-its-own-log-parts-from-the-newest-copy
        return mend.Floor(last, void, own, apart)

    def owed(self, rows: list[tuple[int, str]], shown: dict[str, int], floor: mend.Floor) -> list[tuple[int, str]]:
        # ok: keeper-knows-where-its-own-log-parts-from-the-newest-copy
        return mend.owed(rows, shown, set(), True, frozenset(), floor.apart)


def anew(top: int) -> mend.Floor:
    # ok: keeper-knows-where-its-own-log-parts-from-the-newest-copy
    return mend.Floor(0, top, frozenset())
