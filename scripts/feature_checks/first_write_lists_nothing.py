"""Live check that the installed state stores list no names of their stream at a write, and that the hub's sweep removes
the parts nobody names, on a stand in for the message server that only keeps what it was asked."""

import asyncio
import json
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from typing import Any

BUCKET = "probe"
PREFIX = f"$KV.{BUCKET}."
WRITTEN = datetime(2026, 1, 1, tzinfo=UTC)


class _Server:
    """One bucket that holds a key and some parts, and notes which names were asked for and which part went."""

    _prefix = "$JS.API"
    max_payload = 1 << 20

    def __init__(self, parts: list[str], written: datetime = WRITTEN) -> None:
        self.names = [f"{PREFIX}key", *parts]
        self.written = written
        self.listed: list[str] = []
        self.gone: list[str] = []
        self._nc = self

    def _under(self, wildcard: str) -> dict[str, int]:
        self.listed.append(wildcard)
        return {name: 1 for name in self.names if name.startswith(wildcard.removesuffix(">"))}

    async def request(self, subject: str, body: bytes, timeout: float) -> SimpleNamespace:
        found = self._under(json.loads(body)["subjects_filter"])
        answer = {"cluster": {"leader": "one"}, "state": {"subjects": found}, "total": len(found)}
        return SimpleNamespace(data=json.dumps(answer))

    async def stream_info(self, name: str, subjects_filter: str = "") -> SimpleNamespace:
        found = self._under(subjects_filter) if subjects_filter else {}
        return SimpleNamespace(config=SimpleNamespace(metadata={}), state=SimpleNamespace(subjects=found))

    async def streams_info(self, offset: int = 0) -> list[SimpleNamespace]:
        config = SimpleNamespace(name=f"KV_{BUCKET}", subjects=[f"{PREFIX}>"], metadata={}, deny_delete=True)
        return [] if offset else [SimpleNamespace(config=config)]

    async def get_last_msg(self, stream: str, name: str) -> SimpleNamespace:
        return SimpleNamespace(time=self.written, seq=1, data=b"small", headers=None)

    async def get_msg(self, stream: str, **asked: Any) -> SimpleNamespace:
        from scripts.events.nats_payload import NotFoundError

        if asked["seq"] > 1:
            raise NotFoundError
        return SimpleNamespace(seq=1, data=b"small")

    async def purge_stream(self, stream: str, subject: str) -> None:
        self.gone.append(subject)

    async def publish(self, *_: Any, **__: Any) -> SimpleNamespace:
        return SimpleNamespace(seq=2)

    async def create(self, *_: Any) -> int:
        return 2

    async def key_value(self, bucket: str) -> "_Server":
        return self


def _written() -> bool:
    """Whether the first write of either store asks for the parts of its own key and for no other name."""
    from scripts.events.nats import NatsStateStore
    from scripts.events.nats_state import ScopedStateStore

    server: Any = _Server([])
    loop: Any = SimpleNamespace(run=asyncio.run)
    root: Any = SimpleNamespace(_js=server, _nc=server, _loop=loop, _config=SimpleNamespace(provision=False))
    NatsStateStore(loop, server, BUCKET, provision=False).create("key", b"small")
    ScopedStateStore(root, "crew", BUCKET).create("key", b"small")
    return len(server.listed) == 2 and all("_chunks." in wildcard for wildcard in server.listed)


def _swept() -> bool:
    """Whether the sweep removes the old parts and leaves the young ones, asking for all names only for the old."""
    from scripts.events import nats_sweep

    parts = [f"{PREFIX}_chunks.{'0' * 32}.0.{'0' * 32}.{index}" for index in range(2)]
    old, young = _Server(parts), _Server(parts, datetime.now(UTC) + timedelta(minutes=1))
    with redirect_stdout(StringIO()):
        for server in (old, young):
            bus: Any = SimpleNamespace(_js=server, _loop=SimpleNamespace(run=asyncio.run))
            nats_sweep.sweep(bus, lambda: True)
    asked = f"{PREFIX}_chunks.>"
    return (old.gone, old.listed) == (parts, [asked, f"{PREFIX}>"]) and (young.gone, young.listed) == ([], [asked])


def held() -> bool:
    return _written() and _swept()
