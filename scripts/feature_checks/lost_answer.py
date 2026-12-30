"""Live check that a claim whose answer was lost is told as the message server ends it, asked of the installed record
store over a server held in memory."""

import asyncio
import json
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any


class _Server:
    """Takes the messages it was sent in turn, and those of a commit only once another message comes behind them. By
    then the next claimer has replaced the row the claims share. With prompt it stores and answers each at once."""

    max_payload = 1_000_000

    def __init__(self, loses: bool, prompt: bool = False) -> None:
        self.loses = loses
        self.prompt = prompt
        self.queued: list[tuple[str, dict[str, str]]] = []
        self.held: dict[str, SimpleNamespace] = {}

    def store(self, subject: str, headers: dict[str, str]) -> None:
        self.held[subject] = SimpleNamespace(data=b"", headers=headers, seq=len(self.held) + 1)

    async def request(self, subject: str, data: bytes, timeout: float, headers: dict[str, str]) -> SimpleNamespace:
        from nats.errors import TimeoutError as BusTimeout

        if self.prompt:
            self.store(subject, headers)
            return SimpleNamespace(data=json.dumps({"seq": self.held[subject].seq}).encode())
        if "Nats-Batch-Id" in headers:
            self.queued.append((subject, headers))
        if "Nats-Batch-Commit" in headers:
            raise BusTimeout
        if "Nats-Batch-Id" not in headers and not self.loses:
            for sent, noted in self.queued:
                self.store(sent, noted)
            self.store(self.queued[0][0], {})
        return SimpleNamespace(data=b"{}")

    async def publish(self, subject: str, data: bytes, headers: dict[str, str]) -> None:
        self.queued.append((subject, headers))

    async def get_msg(self, stream: str, subject: str) -> SimpleNamespace:
        from nats.js.errors import NotFoundError

        if subject not in self.held:
            raise NotFoundError(err_code=10037)
        return self.held[subject]

    async def stream_info(self, name: str) -> SimpleNamespace:
        """The stream as a claim of a running swarm finds it, made a day ago by another process."""
        config = SimpleNamespace(name=name, subjects=[f"$KV.{name.removeprefix('KV_')}.>"])
        made = datetime.now(UTC) - timedelta(days=1)
        return SimpleNamespace(config=config, cluster=None, created=made, did_create=False)

    def naming(self, bucket: str, since: float) -> None:
        """Names no refusal, since this server refuses nothing."""


class _Batches:
    """Stores a batch once its commit is asked for and calls one incomplete that lacks a message, as the server does.
    It counts the answers it was waited for, and with drops the first message it is sent gets lost."""

    max_payload = _Server.max_payload

    def __init__(self, drops: bool) -> None:
        self.drops = drops
        self.answers = 0
        self.kept = _Server(loses=False)
        self.get_msg, self.stream_info, self.naming = self.kept.get_msg, self.kept.stream_info, self.kept.naming

    async def publish(self, subject: str, data: bytes, headers: dict[str, str]) -> None:
        if self.drops:
            self.drops = False
        else:
            await self.kept.publish(subject, data, headers)

    async def request(self, subject: str, data: bytes, timeout: float, headers: dict[str, str]) -> SimpleNamespace:
        self.answers += 1
        await self.publish(subject, data, headers)
        if "Nats-Batch-Commit" not in headers:
            return SimpleNamespace(data=b"")
        sent, self.kept.queued = self.kept.queued, []
        if [noted["Nats-Batch-Sequence"] for _, noted in sent] != [str(number + 1) for number in range(len(sent))]:
            refusal = {"code": 400, "err_code": 10176, "description": "atomic publish batch is incomplete"}
            return SimpleNamespace(data=json.dumps({"error": refusal}).encode())
        for name, noted in sent:
            self.kept.store(name, noted)
        return SimpleNamespace(data=json.dumps({"seq": len(self.kept.held)}).encode())


def _records(server: _Server | _Batches) -> Any:
    from scripts.inbox.records import Records

    bus: Any = SimpleNamespace(
        _config=SimpleNamespace(credentials=None),
        _loop=SimpleNamespace(run=asyncio.run),
        _nc=server,
        _js=server,
        _refusals=server,
    )
    records: Any = Records(bus, "probe")
    records._direct = False
    return records


def _claimed(records: Any, *keys: str) -> bool:
    """Whether the store tells a claim that writes keys as stored."""
    from nats.errors import TimeoutError as BusTimeout

    def claim(step: Any) -> None:
        for key in keys:
            step.put(key, b"claimed")

    try:
        records.run(claim)
    except BusTimeout:
        return False
    return True


def _told(loses: bool) -> bool:
    """Whether the store tells a claim whose answer was lost as stored, over a server that loses it or stores it late."""
    return _claimed(_records(_Server(loses)), "waiting", "item")


def _told_in_shared_record(loses: bool) -> bool:
    """The same for a claim held in one record alone, which another claimer writes before it is read back."""
    from nats.errors import TimeoutError as BusTimeout

    server = _Server(loses, prompt=True)
    records, others = _records(server), _records(server)
    publish = records._publish

    async def unanswered(messages: Any, name: str) -> None:
        if not loses:
            await publish(messages, name)
        if not await asyncio.to_thread(_claimed, others, "claims"):
            raise RuntimeError("the other claimer did not write the record")
        raise BusTimeout

    records._publish = unanswered
    return _claimed(records, "claims")


def told_as_it_ends() -> bool:
    """Whether a claim the server stored after its answer was lost is told as stored, and one it lost as failed."""
    return _told(loses=False) and not _told(loses=True)


def told_in_shared_record() -> bool:
    """Whether a stored claim is told as stored though another writer changed its record since, and a lost one as failed."""
    return _told_in_shared_record(loses=False) and not _told_in_shared_record(loses=True)


def _batch(drops: bool) -> tuple[int, int]:
    """How many records of a claim of two the server holds after it, and how many answers the claim waited for."""
    from nats.js.errors import APIError

    server = _Batches(drops)
    with suppress(APIError):
        _claimed(_records(server), "waiting", "item")
    return len(server.kept.held), server.answers


def waits_once() -> bool:
    """Whether a batch of two waits for its commit alone, and one that lost its start is sent again and stored whole."""
    return _batch(drops=False) == (2, 1) and _batch(drops=True) == (2, 3)
