"""A NATS client whose servers answer as told: one list of answers for each ping and one for each account update."""

import json
from types import SimpleNamespace
from typing import Any

Told = str | dict[str, Any] | None


def answer(told: Told) -> bytes:
    """A server's answer: its name alone, its name with more fields, or a message without a body for None."""
    if told is None:
        return b""
    if isinstance(told, str):
        told = {"name": told}
    fields = {key: value for key, value in told.items() if key != "name"}
    return json.dumps({"server": {"name": told["name"]}, **fields}).encode()


class Answers:
    def __init__(self, pings: list[list[Told]], updates: list[list[Told]]) -> None:
        self.told = {"$SYS.REQ.SERVER.PING": pings, "$SYS.REQ.CLAIMS.UPDATE": updates}
        self.waiting: list[bytes] = []
        self.updates: list[bytes] = []
        self.open = 0

    def new_inbox(self) -> str:
        return "_INBOX.x"

    async def subscribe(self, inbox: str) -> "Answers":
        self.waiting, self.open = [], self.open + 1
        return self

    async def publish(self, subject: str, payload: bytes, reply: str) -> None:
        """The last list answers every later request too."""
        rounds = self.told[subject]
        self.waiting = [answer(told) for told in (rounds.pop(0) if len(rounds) > 1 else rounds[0])]
        if subject == "$SYS.REQ.CLAIMS.UPDATE":
            self.updates.append(payload)

    async def next_msg(self, timeout: float) -> Any:
        import asyncio

        from nats.errors import TimeoutError as NoMore

        if self.waiting:
            return SimpleNamespace(data=self.waiting.pop(0))
        await asyncio.sleep(timeout)
        raise NoMore

    async def unsubscribe(self) -> None:
        self.open -= 1

    async def close(self) -> None:
        assert self.open == 0
