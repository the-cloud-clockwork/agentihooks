from typing import Any


class Hasty:
    async def repair(self, client: Any, stream: Any) -> Any:
        return stream

    async def tried(self, client: Any, stream: Any) -> Any:
        # ruleid: keeper-refuses-a-stream-that-keeps-a-history
        return await self.repair(client, stream)


async def mends_whatever_is_due(keeper: Any, client: Any, due: list[Any]) -> list[Any]:
    # ruleid: keeper-refuses-a-stream-that-keeps-a-history
    return [await keeper.repair(client, stream) for stream in due]


class Careful:
    async def repair(self, client: Any, stream: Any) -> Any:
        return stream

    async def tried(self, client: Any, stream: Any) -> Any:
        if stream.history:
            return None
        # ok: keeper-refuses-a-stream-that-keeps-a-history
        return await self.repair(client, stream)
