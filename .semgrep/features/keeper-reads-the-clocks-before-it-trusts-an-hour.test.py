from datetime import datetime
from typing import Any

from scripts.stream_keeper import mend


class Trusts:
    async def tail(self, client: Any, name: str, above: list[int], cut: datetime) -> set[int]:
        own = set[int]()
        for at in above:
            # ruleid: keeper-reads-the-clocks-before-it-trusts-an-hour
            if await mend.stored(client, name, at) <= cut:
                own.add(at)
        return own


class Looks:
    async def clocks_agree(self, name: str, records: int) -> bool:
        return True

    async def tail(self, client: Any, name: str, above: list[int], cut: datetime) -> set[int]:
        own = set[int]()
        if above and await self.clocks_agree(name, len(above)):
            for at in above:
                # ok: keeper-reads-the-clocks-before-it-trusts-an-hour
                if await mend.stored(client, name, at) <= cut:
                    own.add(at)
        return own


async def measured(client: Any, name: str) -> datetime:
    # ok: keeper-reads-the-clocks-before-it-trusts-an-hour
    return await mend.stored(client, name, 1)
