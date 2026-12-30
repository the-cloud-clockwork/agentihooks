from typing import Any


class Tells:
    async def tried(self, client: Any, stream: Any) -> Any:
        self.too_large(stream)
        # ruleid: keeper-starts-no-repair-it-can-not-hold
        return await self.repair(client, stream)


class Refuses:
    async def tried(self, client: Any, stream: Any) -> Any:
        if self.outgrows(stream):
            return None
        # ok: keeper-starts-no-repair-it-can-not-hold
        return await self.repair(client, stream)
