"""Records of one JetStream key value bucket that several keys of change in one transaction.

A step reads records, stages writes and commits them as one atomic batch (nats-server 2.12). Every record the step read,
written or not, must still be at the revision it read, or nothing is stored and the step runs again on fresh reads. It
is what WATCH, MULTI and EXEC are on Redis.
"""

import json
import re
import uuid
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from nats.errors import TimeoutError as BusTimeout
from nats.js import api
from nats.js.errors import APIError, NotFoundError

from scripts.events import nats_batch, nats_payload
from scripts.events.bus import StateConflict

ATTEMPTS = 8
BATCH_LIMIT = 1000
COMMIT_S = 5.0
DROPPED_LIFE_S = 3600
STEP = "AgentiHooks-Step"
LAST = "Nats-Expected-Last-Subject-Sequence"
LAST_OF = "Nats-Expected-Last-Subject-Sequence-Subject"
LIFE = "Nats-TTL"
OPERATION = "KV-Operation"
DELETE = "DEL"
CHECKS = "_check"
CHANGED = frozenset({10071, 10164})
PLAIN = re.compile(r"[^A-Za-z0-9_-]")


@dataclass(frozen=True)
class Record:
    """value is None when no record is held; revision is then what a write must still find there."""

    value: bytes | None
    revision: int


@dataclass(frozen=True)
class Write:
    value: bytes | None
    life_s: int = 0


@dataclass
class Step:
    records: "Records"
    read: dict[str, Record] = field(default_factory=dict[str, Record])
    writes: dict[str, Write] = field(default_factory=dict[str, Write])

    def get(self, key: str) -> bytes | None:
        """The record as this step sees it: its own staged write, else what it read first."""
        if key in self.writes:
            return self.writes[key].value
        if key not in self.read:
            self.read[key] = self.records.get(key)
        return self.read[key].value

    def put(self, key: str, value: bytes, life_s: int = 0) -> None:
        """Stage a record; with life_s the server removes it that many seconds after the commit."""
        self.get(key)
        self.writes[key] = Write(value, life_s)

    def drop(self, key: str) -> None:
        if self.get(key) is not None:
            self.writes[key] = Write(None, DROPPED_LIFE_S)


def token(part: str) -> str:
    """part as one subject token: any other character than a letter, a digit, _ or - is written =XX."""
    return PLAIN.sub(lambda found: "".join(f"={byte:02X}" for byte in found.group().encode()), part)


def key_of(*parts: str) -> str:
    return ".".join(token(part) for part in parts)


def parts_of(key: str) -> list[str]:
    return [
        re.sub(rb"=([0-9A-F]{2})", lambda found: bytes([int(found.group(1), 16)]), part.encode()).decode()
        for part in key.split(".")
    ]


class Records:
    def __init__(self, bus: Any, bucket: str) -> None:
        self._bus = bus
        self._stream = f"KV_{bucket}"
        self._prefix = f"$KV.{bucket}."

    def provision(self, replicas: int = 1) -> None:
        config = api.StreamConfig(
            name=self._stream,
            subjects=[f"{self._prefix}>"],
            max_msgs_per_subject=1,
            num_replicas=replicas,
            discard=api.DiscardPolicy.NEW,
            deny_delete=True,
            allow_atomic=True,
            allow_msg_ttl=True,
        )
        self._run(self._bus._js.add_stream(config))

    def _run(self, call: Any) -> Any:
        return self._bus._loop.run(call)

    def get(self, key: str) -> Record:
        """The record as the stream's leader holds it."""
        found = self._last(key)
        if found is None:
            return Record(None, 0)
        headers = found.headers or {}
        return Record(None if headers.get(OPERATION) else nats_payload.expanded(found.data or b""), int(found.seq))

    def _last(self, key: str) -> Any:
        try:
            return self._run(self._bus._js.get_msg(self._stream, subject=self._prefix + key))
        except NotFoundError:
            return None

    def under(self, *parts: str) -> dict[str, Record]:
        """Every record held below the key parts name."""
        root = f"{self._prefix}{key_of(*parts)}."
        found = self._run(nats_batch.last_per_subject(self._bus._js, self._stream, [f"{root}>"]))
        return {
            subject.removeprefix(self._prefix): Record(nats_payload.expanded(last.data), last.seq)
            for subject, last in found.items()
            if last.headers.get(OPERATION) is None
        }

    def run[T](self, body: Callable[[Step], T]) -> T:
        """Run body and commit what it staged, again on fresh reads while another writer changed what it read."""
        for _ in range(ATTEMPTS):
            step = Step(self)
            result = body(step)
            try:
                self.commit(step)
            except StateConflict:
                continue
            return result
        raise StateConflict(f"the records of {self._stream} kept changing")

    def commit(self, step: Step) -> None:
        if not step.writes:
            return
        name = uuid.uuid4().hex
        messages = list(self._messages(step, name))
        if len(messages) > BATCH_LIMIT:
            raise ValueError(f"a step of {len(messages)} records is over the {BATCH_LIMIT} one batch may hold")
        for subject, data, headers in messages:
            nats_payload.validate(self._bus._nc, subject, data, headers)
        with self._settled(step, name):
            self._run(self._publish(messages, name))

    def _messages(self, step: Step, name: str) -> Iterator[tuple[str, bytes, dict[str, str]]]:
        limit = self._bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
        for key, write in step.writes.items():
            headers = {STEP: name, LAST: str(step.read[key].revision)}
            if write.life_s:
                headers[LIFE] = f"{write.life_s}s"
            if write.value is None:
                headers[OPERATION] = DELETE
            value = write.value or b""
            if len(value) > limit:
                value = nats_payload.COMPRESSED + zlib.compress(value)
            yield self._prefix + key, value, headers
        only_read = [key for key in step.read if key not in step.writes]
        for number, key in enumerate(only_read):
            headers = {LAST: str(step.read[key].revision), LAST_OF: self._prefix + key, LIFE: "1s"}
            yield f"{self._prefix}{CHECKS}.{number}", b"", headers

    async def _publish(self, messages: list[tuple[str, bytes, dict[str, str]]], name: str) -> None:
        nc = self._bus._nc
        for number, (subject, data, headers) in enumerate(messages, 1):
            batch = {**headers, "Nats-Batch-Id": name, "Nats-Batch-Sequence": str(number)}
            if number == len(messages):
                batch["Nats-Batch-Commit"] = "1"
            elif number > 1:
                await nc.publish(subject, data, headers=batch)
                continue
            answer = await nc.request(subject, data, timeout=COMMIT_S, headers=batch)
            if answer.data and (error := json.loads(answer.data).get("error")):
                raise APIError.from_error(error)

    @contextmanager
    def _settled(self, step: Step, name: str) -> Iterator[None]:
        """A lost answer is settled by reading one written record back: it names the step that wrote it."""
        try:
            yield
        except APIError as error:
            if error.err_code in CHANGED:
                raise StateConflict(f"a record of {self._stream} changed meanwhile") from error
            raise
        except BusTimeout:
            found = self._last(next(iter(step.writes)))
            if found is None or (found.headers or {}).get(STEP) != name:
                raise
