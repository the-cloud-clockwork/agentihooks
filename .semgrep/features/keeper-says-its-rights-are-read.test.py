from typing import Any

from scripts.stream_keeper import mend


class Silent:
    allowed: list[str] | None = None
    denied: list[str] = []

    def note(self, name: str, step: str, said: dict[str, Any]) -> None:
        return None

    async def own(self, client: Any, view: Any, now: float) -> None:
        try:
            # ruleid: keeper-says-its-rights-are-read
            self.allowed, self.denied = await mend.own(client)
        except mend.Refused as error:
            self.allowed = None
            self.note("", "rights unread", {"why": str(error), "alert": True})


class SaysAnotherLine:
    allowed: list[str] | None = None
    denied: list[str] = []

    def tell(self, said: dict[str, Any]) -> None:
        return None

    async def own(self, client: Any, view: Any, now: float) -> None:
        # ruleid: keeper-says-its-rights-are-read
        self.allowed, self.denied = await mend.own(client)
        self.tell({"step": "first look", "streams": 2})


class Says:
    allowed: list[str] | None = None
    denied: list[str] = []

    def tell(self, said: dict[str, Any]) -> None:
        return None

    def note(self, name: str, step: str, said: dict[str, Any]) -> None:
        return None

    async def own(self, client: Any, view: Any, now: float) -> None:
        try:
            # ok: keeper-says-its-rights-are-read
            self.allowed, self.denied = await mend.own(client)
        except mend.Refused as error:
            self.allowed = None
            self.note("", "rights unread", {"why": str(error), "alert": True})
            return
        self.tell({"step": "rights read", "streams": 2, "short": 0})

    async def other(self, client: Any) -> None:
        # ok: keeper-says-its-rights-are-read
        self.allowed, self.denied = await mend.own(client)
