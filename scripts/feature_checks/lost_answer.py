"""Live check that a claim whose answer was lost is told as the message server ends it, asked of the installed record
store over a server held in memory."""

import asyncio
from types import SimpleNamespace
from typing import Any


class _Server:
    """Takes the messages it was sent in turn, and those of a commit only once another message comes behind them. By
    then the next claimer has replaced the row the claims share."""

    max_payload = 1_000_000

    def __init__(self, loses: bool) -> None:
        self.loses = loses
        self.queued: list[tuple[str, dict[str, str]]] = []
        self.held: dict[str, SimpleNamespace] = {}

    def store(self, subject: str, headers: dict[str, str]) -> None:
        self.held[subject] = SimpleNamespace(data=b"", headers=headers, seq=len(self.held) + 1)

    async def request(self, subject: str, data: bytes, timeout: float, headers: dict[str, str]) -> SimpleNamespace:
        from nats.errors import TimeoutError as BusTimeout

        if "Nats-Batch-Id" in headers:
            self.queued.append((subject, headers))
        if "Nats-Batch-Commit" in headers:
            raise BusTimeout
        if "Nats-Batch-Id" not in headers and not self.loses:
            for sent, noted in self.queued:
                self.store(sent, noted)
            self.store(self.queued[0][0], {})
        return SimpleNamespace(data=b"{}")

    async def get_msg(self, stream: str, subject: str) -> SimpleNamespace:
        from nats.js.errors import NotFoundError

        if subject not in self.held:
            raise NotFoundError(err_code=10037)
        return self.held[subject]

    def naming(self, bucket: str, since: float) -> None:
        """Names no refusal, since this server refuses nothing."""


def _told(loses: bool) -> bool:
    """Whether the store tells a claim whose answer was lost as stored, over a server that loses it or stores it late."""
    from nats.errors import TimeoutError as BusTimeout

    from scripts.inbox.records import Records, Step

    server = _Server(loses)
    bus: Any = SimpleNamespace(
        _config=SimpleNamespace(credentials=None),
        _loop=SimpleNamespace(run=asyncio.run),
        _nc=server,
        _js=server,
        _refusals=server,
    )
    records: Any = Records(bus, "probe")
    records._direct = False

    def claim(step: Step) -> None:
        step.put("waiting", b"2")
        step.put("item", b"claimed")

    try:
        records.run(claim)
    except BusTimeout:
        return False
    return True


def told_as_it_ends() -> bool:
    """Whether a claim the server stored after its answer was lost is told as stored, and one it lost as failed."""
    return _told(loses=False) and not _told(loses=True)
