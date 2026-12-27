from itertools import batched
from typing import Any

# ok: feature-record-listing-pages
LISTED = 400


class Kept:
    def _listed(self, wanted: str) -> Any:
        found: dict[str, Any] = {}
        # ok: feature-record-listing-pages
        for page in batched(self._run(self._subjects(wanted)), LISTED):
            # ok: feature-record-listing-pages
            found |= self._run(self._by_name([*page]))
        return found


class Regressed:
    # ruleid: feature-record-listing-pages
    LISTED = 10_000

    async def _headers(self, wanted: str) -> Any:
        # ruleid: feature-record-listing-pages
        return await self._by_name(await self._subjects(wanted))
