"""Live check that a store listing nobody answers leaves one line, and an answered or an empty one none."""

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any

from nats.errors import TimeoutError as BusTimeout

LINE = "record-listing-answer "
KEYS = ["one", "two"]
SILENT, ANSWERED, EMPTY = "silent", "answered", "empty"


class Server:
    """A connection whose message server gives every listing the same kind of answer, at once."""

    max_payload = 1 << 20
    subject = "_INBOX.check"

    def __init__(self, kind: str) -> None:
        self.kind = kind

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "Server":
        return self

    async def unsubscribe(self) -> None:
        """Nothing is held for a subscription."""

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        """Every request is taken."""

    async def next_msg(self, timeout: float) -> SimpleNamespace:
        if self.kind == SILENT:
            raise BusTimeout
        if self.kind == EMPTY:
            return SimpleNamespace(data=b"", headers={"Status": "404"})
        end = {"Status": "204", "Nats-Last-Sequence": "0", "Nats-UpTo-Sequence": "1", "Nats-Num-Pending": "0"}
        return SimpleNamespace(data=b"", headers=end)

    async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
        return SimpleNamespace(data=json.dumps({"cluster": {"leader": "one"}, "state": {"last_seq": 1}}).encode())

    async def get_msg(self, stream: str, subject: str) -> SimpleNamespace:
        return SimpleNamespace(data=b"leader", headers=None, seq=1)


class Kept(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def lines(kind: str) -> list[dict[str, Any]]:
    """What a listing with that kind of answer writes, kept here and written to no log."""
    from scripts.inbox import records

    server, kept, logger = Server(kind), Kept(), logging.getLogger(records.__name__)
    bus: Any = SimpleNamespace(
        _config=SimpleNamespace(credentials=None),
        _nc=server,
        _js=SimpleNamespace(_nc=server, _prefix="$JS.API", get_msg=server.get_msg),
        _refusals=SimpleNamespace(naming=lambda bucket, since: None),
    )
    before = logger.propagate
    logger.addHandler(kept)
    logger.propagate = False
    try:
        records.Records(bus, "check", asyncio.run).at_once(KEYS)
    except BusTimeout:
        if kind != SILENT:
            raise
    finally:
        logger.removeHandler(kept)
        logger.propagate = before
    return [json.loads(line.removeprefix(LINE)) for line in kept.lines if line.startswith(LINE)]


def named() -> bool:
    silent = lines(SILENT)
    return (
        [(row["reply"], row["replies"], row["phase"], row["last_reply_at"]) for row in silent]
        == [(Server.subject, 0, "reply", None)]
        and not lines(ANSWERED)
        and not lines(EMPTY)
    )
