from typing import Any


class Begins:
    async def repair(self, client: Any, stream: Any) -> str:
        return stream.name

    async def tried(self, client: Any, stream: Any) -> str | None:
        if stream.history:
            return None
        # ruleid: keeper-reads-its-own-rights-before-a-repair
        return await self.repair(client, stream)


class LooksAfter:
    def lacks(self, stream: Any) -> list[str]:
        return []

    async def repair(self, client: Any, stream: Any) -> str:
        return stream.name

    async def tried(self, client: Any, stream: Any) -> str | None:
        # ruleid: keeper-reads-its-own-rights-before-a-repair
        done = await self.repair(client, stream)
        lacks = self.lacks(stream)
        if lacks:
            return None
        return done


class Asks:
    def lacks(self, stream: Any) -> list[str]:
        return []

    def note(self, name: str, step: str, said: dict[str, Any]) -> None:
        return None

    async def repair(self, client: Any, stream: Any) -> str:
        return stream.name

    async def tried(self, client: Any, stream: Any) -> str | None:
        if stream.history:
            return None
        lacks = self.lacks(stream)
        if lacks:
            self.note(stream.name, "refused", {"lacks": len(lacks), "alert": True})
            return None
        try:
            # ok: keeper-reads-its-own-rights-before-a-repair
            return await self.repair(client, stream)
        except OSError:
            return None

    async def again(self, client: Any, stream: Any) -> str:
        # ok: keeper-reads-its-own-rights-before-a-repair
        return await self.repair(client, stream)
