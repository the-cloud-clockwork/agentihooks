"""Live check that the installed restore creates a listed store with three copies on three servers, and with one and a
line that says so when a server is down or alone, and puts messages with one repeated id back at once, on a stand in for
the message server that keeps what it was asked."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

LISTED = "inbox,names"
INBOX, NAMES, PLAIN = "AGENTIHOOKS-probe-inbox", "KV_names", "KV_routing"
STORES = {INBOX: "swarm.probe.state.inbox.>", NAMES: "$KV.names.>", PLAIN: "$KV.routing.>"}
NOT_CLUSTERED = 10074
OTHER_STREAM = 10060
THREE, ONE_DOWN, ALONE = (3, 3), (3, 2), (1, 1)
REPEATED, MANY = "probe-id", 3000


class _Server:
    """The replica count each stream was last given, on a cluster of so many servers with so many of them up. The first
    ``late`` writes to a new stream find nobody who listens."""

    add_consumer: Any = None

    def __init__(self, servers: int, up: int, late: int) -> None:
        self.servers, self.up, self.late = servers, up, late
        self.unheard = 0
        self.counts: dict[str, int] = {}
        self.landed = 0

    async def streams_info(self, offset: int) -> list[Any]:
        return []

    async def add_stream(self, stream: Any, num_replicas: int) -> Any:
        from nats.js.errors import APIError

        if num_replicas > self.servers:
            raise APIError(code=500, err_code=NOT_CLUSTERED, description="not clustered")
        self.counts[stream.name], self.landed, self.unheard = num_replicas, 0, self.late
        peers = [SimpleNamespace(offline=number >= self.up) for number in range(1, num_replicas)]
        return SimpleNamespace(
            config=SimpleNamespace(num_replicas=num_replicas, duplicate_window=stream.duplicate_window),
            state=SimpleNamespace(last_seq=0),
            cluster=SimpleNamespace(replicas=peers) if self.servers > 1 else None,
        )

    async def publish(self, subject: str, data: bytes, timeout: float, headers: dict[str, str] | None) -> Any:
        from nats.js.api import Header
        from nats.js.errors import APIError, NoStreamResponseError

        if self.unheard:
            self.unheard -= 1
            raise NoStreamResponseError
        if Header.EXPECTED_STREAM in (headers or {}):
            raise APIError(code=400, err_code=OTHER_STREAM, description="expected stream does not match")
        self.landed += 1
        return SimpleNamespace(seq=self.landed)

    async def update_stream(self, stream: Any) -> None:
        self.counts[stream.name] = stream.num_replicas

    async def purge_stream(self, name: str, subject: str) -> None:
        return None

    async def delete_stream(self, name: str) -> None:
        del self.counts[name]


class _Repeating(_Server):
    """A server that stores a repeated id once for as long as its stream has a duplicate window, leaves a window of zero
    out of its answer as the real one does, and gives every stream ``own`` when that is set."""

    def __init__(self, own: float = 0) -> None:
        super().__init__(*THREE, late=0)
        self.own = own
        self.window: float | None = None
        self.seen: dict[str, int] = {}
        self.stored: list[tuple[int, str]] = []

    async def add_stream(self, stream: Any, num_replicas: int) -> Any:
        created = await super().add_stream(stream, num_replicas)
        self.window = created.config.duplicate_window = self.own or stream.duplicate_window or None
        return created

    async def publish(self, subject: str, data: bytes, timeout: float, headers: dict[str, str] | None) -> Any:
        from nats.js.api import Header

        name = (headers or {}).get(Header.MSG_ID, "")
        if self.window and name in self.seen:
            return SimpleNamespace(seq=self.seen[name])
        answer = await super().publish(subject, data, timeout, headers)
        self.seen[name] = answer.seq
        self.stored.append((answer.seq, name))
        return answer


def _parts(stores: dict[str, str], headers: dict[str, str], count: int) -> dict[str, bytes]:
    """A saved set whose every stream holds so many records, each with these headers."""
    records: list[dict[str, Any]] = [
        {"seq": number, "subject": "probe", "headers": headers, "data": ""} for number in range(1, count + 1)
    ]
    entry: dict[str, Any] = {"consumers": [], "first_seq": 1, "last_seq": count, "chunks": ["chunk"]}
    streams = {name: {**entry, "config": {"name": name, "subjects": [taken]}} for name, taken in stores.items()}
    return {"chunk": json.dumps(records).encode(), "set": json.dumps({"streams": streams}).encode()}


def _played(stand_in: _Server, parts: dict[str, bytes]) -> str:
    """What a restore of the set into this server tells."""
    from scripts.events.config import COPIED_STORES_ENV, copied_stores
    from scripts.swarm_v2 import backup_jetstream

    async def session(server: backup_jetstream.Server, work: Callable[[Any], Awaitable[Any]]) -> Any:
        return await work(SimpleNamespace(js=stand_in, client=None))

    target = backup_jetstream.Server("", replicas=1, copied=copied_stores({COPIED_STORES_ENV: LISTED}))
    store: Any = SimpleNamespace(get=parts.__getitem__)
    with patch.object(backup_jetstream, "_session", session), redirect_stderr(StringIO()) as told:
        backup_jetstream.restore(store, "set", target, force=True)
    return told.getvalue()


def _restored(servers: int, up: int, late: int = 0) -> tuple[list[int], list[str]]:
    """The copies of the listed inbox, the listed bucket and the plain one, and the streams the lines name."""
    stand_in = _Server(servers, up, late)
    told = _played(stand_in, _parts(STORES, {}, 1))
    lines = [line for line in told.splitlines() if " 1 instead of 3 copies: " in line]
    return [stand_in.counts[name] for name in STORES], [line.split()[1] for line in lines]


def repeated() -> bool:
    """Whether many messages with one id land at their own sequences with no pause, in a stream without a duplicate
    window, and a server that keeps one is refused by the name of the stream."""
    return _all_land() and _window_refused()


def _repeats() -> dict[str, bytes]:
    from nats.js.api import Header

    return _parts({PLAIN: STORES[PLAIN]}, {Header.MSG_ID.value: REPEATED}, MANY)


def _all_land() -> bool:
    from scripts.swarm_v2.backup_jetstream import Refused, Shifted

    pauses: list[float] = []
    turn = asyncio.sleep

    async def noted(delay: float) -> None:
        pauses.append(delay)
        await turn(0)

    stand_in = _Repeating()
    with patch.object(asyncio, "sleep", noted):
        try:
            _played(stand_in, _repeats())
        except (Refused, Shifted):
            return False
    return stand_in.stored == [(number, REPEATED) for number in range(1, MANY + 1)] and not any(pauses)


def _window_refused() -> bool:
    from scripts.swarm_v2.backup_jetstream import Refused, Shifted

    try:
        _played(_Repeating(own=120.0), _repeats())
    except Refused as error:
        return str(error).startswith(f"{PLAIN}: ") and "duplicate detection" in str(error)
    except Shifted:
        return False
    return False


def held() -> bool:
    fewer = ([1, 1, 1], [INBOX, NAMES])
    return (_restored(*THREE), _restored(*ONE_DOWN), _restored(*ALONE)) == (([3, 3, 1], []), fewer, fewer)


def waited() -> bool:
    """Every store is restored though the server hears of each new stream only after two writes to it."""
    from nats.js.errors import NoStreamResponseError

    try:
        return _restored(*THREE, late=2) == ([3, 3, 1], [])
    except NoStreamResponseError:
        return False
