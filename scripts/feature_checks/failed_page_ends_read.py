"""Live check that a read of the records client sends no more of its pages once one page failed."""

import asyncio
import json
from collections.abc import Coroutine
from types import SimpleNamespace
from typing import Any

PAGES = 50
FAILURE = "page two failed"


class Failing:
    """A connection that counts the pages sent, fails the second and answers no other before the read has ended."""

    max_payload = 1 << 20
    subject = "_INBOX.check"

    def __init__(self) -> None:
        self.sent = 0
        self.ended = asyncio.Event()

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "Failing":
        return self

    async def unsubscribe(self) -> None:
        """Nothing is held for a subscription."""

    async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
        return SimpleNamespace(data=json.dumps({"cluster": {"leader": "one"}, "state": {"last_seq": 1}}).encode())

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        self.sent += 1
        if self.sent == 2:
            raise ConnectionError(FAILURE)

    async def next_msg(self, timeout: float) -> SimpleNamespace:
        await self.ended.wait()
        raise ConnectionError("a page nobody waits for")


def sent() -> tuple[int, int, str]:
    """How many of PAGES pages were sent when the read failed and once nothing of it ran any more, and its failure."""
    from scripts.inbox.records import NAMED, Records

    connection, at_failure = Failing(), list[int]()

    def run(read: Coroutine[Any, Any, Any]) -> Any:
        async def until_nothing_runs() -> Any:
            try:
                return await read
            finally:
                at_failure.append(connection.sent)
                connection.ended.set()
                rest = asyncio.all_tasks() - {asyncio.current_task()}
                await asyncio.gather(*rest, return_exceptions=True)

        return asyncio.run(until_nothing_runs())

    stream = SimpleNamespace(_nc=connection, _prefix="$JS.API")
    bus: Any = SimpleNamespace(_config=SimpleNamespace(credentials=None), _nc=connection, _js=stream)
    try:
        Records(bus, "check", run).many([f"r{number}" for number in range(PAGES * NAMED)])
    except ConnectionError as error:
        return at_failure[0], connection.sent, str(error)
    return at_failure[0], connection.sent, ""


def ends() -> bool:
    at_failure, later, failure = sent()
    return at_failure == later < PAGES and failure == FAILURE
