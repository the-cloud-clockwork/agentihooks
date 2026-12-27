"""Live check that a read of the records client sends no more of its pages once one page failed."""

import asyncio
from collections.abc import Coroutine
from types import SimpleNamespace
from typing import Any

from scripts.feature_checks.record_read_names import Noted

PAGES = 50
FAILURE = "page two failed"


class Failing(Noted):
    """A connection that fails its second request and answers no other before the read has ended."""

    def __init__(self) -> None:
        super().__init__()
        self.ended = asyncio.Event()

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        await super().publish(subject, data, reply)
        if len(self.named) == 2:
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
                at_failure.append(len(connection.named))
                connection.ended.set()
                rest = asyncio.all_tasks() - {asyncio.current_task()}
                await asyncio.gather(*rest, return_exceptions=True)

        return asyncio.run(until_nothing_runs())

    bus: Any = SimpleNamespace(_config=SimpleNamespace(credentials=None), _nc=connection, _js=connection)
    try:
        Records(bus, "check", run).many([f"r{number}" for number in range(PAGES * NAMED)])
    except ConnectionError as error:
        return at_failure[0], len(connection.named), str(error)
    return at_failure[0], len(connection.named), ""


def ends() -> bool:
    at_failure, later, failure = sent()
    return at_failure == later < PAGES and failure == FAILURE
