from itertools import batched
from typing import Any

# ok: feature-record-read-names-few-records
NAMED = 8
TOGETHER = 500


class Kept:
    def many(self, keys: list[str]) -> Any:
        # ok: feature-record-read-names-few-records
        return self._run(self._last_all(keys))

    def at_once(self, keys: list[str]) -> Any:
        # ok: feature-record-read-names-few-records
        return self._run(self._last_all(keys))

    async def _last_all(self, keys: list[str]) -> Any:
        # ok: feature-record-read-names-few-records
        pages = [[*page] for page in batched(keys, NAMED)]
        # ok: feature-record-read-names-few-records
        return pages, await self._last_all(keys[1:])

    async def _below(self, subjects: list[str], leader: Any) -> Any:
        if self._believed_s:
            # ok: feature-record-read-names-few-records
            return await self._caught_up(subjects, leader)
        return await self._by_name(subjects)

    async def _since(self, subjects: list[str], leader: Any) -> Any:
        # ok: feature-record-read-names-few-records
        return await self._caught_up(subjects, leader, seq=7)


class Regressed:
    # ruleid: feature-record-read-names-few-records
    NAMED = 500

    def many(self, keys: list[str]) -> Any:
        # ruleid: feature-record-read-names-few-records
        return self._run(self._last_all(keys, TOGETHER))

    def at_once(self, keys: list[str]) -> Any:
        # ruleid: feature-record-read-names-few-records
        return self._run(self._last_all(keys, TOGETHER))

    async def _by_name(self, keys: list[str]) -> Any:
        # ruleid: feature-record-read-names-few-records
        return await self._last_all(keys, 500)

    async def _last_all(self, keys: list[str]) -> Any:
        # ruleid: feature-record-read-names-few-records
        return [[*page] for page in batched(keys, TOGETHER)]

    async def _below(self, subjects: list[str], leader: Any) -> Any:
        # ruleid: feature-record-read-names-few-records
        return await self._caught_up(subjects, leader)
