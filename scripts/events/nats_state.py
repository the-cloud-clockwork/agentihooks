import functools
from collections.abc import Iterator
from typing import TYPE_CHECKING

from nats.errors import Error as NatsError
from nats.js.api import StreamConfig, StreamState
from nats.js.errors import APIError, NotFoundError

from . import legacy_inbox, nats_batch, nats_payload, nats_remove, nats_replicas
from .bus import StateConflict, StateEntry
from .nats_names import existing_stream
from .resource_names import legacy_stream_name
from .subjects import stream_name, subject

if TYPE_CHECKING:
    from .nats import NatsBus

REVISION = "AgentiHooks-State-Revision"
REVISION_BASE = "agentihooks_revision_base"
IMPORT_PENDING = "agentihooks_import_pending"
LAST_SUBJECT_SEQUENCE = nats_payload.LAST_SUBJECT_SEQUENCE
HISTORY = 64


class LegacyStateUnowned(RuntimeError):
    """A swarm's scoped state stream cannot be created over a legacy bucket that still holds entries."""


class ScopedStateStore:
    def __init__(self, root: "NatsBus", swarm: str, bucket: str, *, importing: bool = False) -> None:
        self._root, self._swarm, self._bucket = root, swarm, bucket
        self._stream = root._loop.run(
            existing_stream(
                root._js, stream_name(swarm, f"STATE_{bucket}"), legacy_stream_name(swarm, f"STATE_{bucket}")
            )
        )
        if root._config.provision:
            root._loop.run(self._provision(importing))
        info = root._loop.run(nats_replicas.ready(root._js, self._stream))
        metadata = info.config.metadata or {}
        if metadata.get(IMPORT_PENDING) and not root._config.provision:
            raise RuntimeError("scoped state migration is incomplete")
        self._revision_base = int(metadata.get(REVISION_BASE, "0"))

    @nats_replicas.opening
    async def _provision(self, importing: bool) -> None:
        try:
            await self._root._js.stream_info(self._stream)
        except NotFoundError:
            try:
                legacy = await self._root._js.stream_info(f"KV_{self._bucket}")
            except NotFoundError:
                legacy = None
            if not importing and legacy is not None and legacy.state.messages and await self._may_own(legacy.state):
                raise LegacyStateUnowned(
                    f"legacy state requires explicit key ownership: swarm {self._swarm!r} bucket {self._bucket!r}"
                )
            replicas, new_replicas = self._root._config.counts(self._bucket)
            config = StreamConfig(
                subjects=[f"{subject(self._swarm, 'state', self._bucket)}.>"],
                max_msgs_per_subject=HISTORY,
                metadata={IMPORT_PENDING: "true"} if importing else None,
            )
            await nats_replicas.create(self._root._js, replicas, self._stream, config, new_replicas)

    async def _may_own(self, state: StreamState) -> bool:
        """Whether the shared bucket may hold entries of this swarm; a read that fails counts as yes, since the hub
        skips a refused swarm but stops for every swarm on any other error."""
        if self._bucket != legacy_inbox.BUCKET:
            return True
        try:
            owners = await legacy_inbox.owners(self._root._js, state)  # pyright: ignore[reportPrivateUsage]
        except NatsError:
            return True
        return owners is None or self._swarm in owners

    def _subject(self, key: str) -> str:
        return subject(self._swarm, "state", self._bucket, *key.split("."))

    def _revision(self, message) -> int:
        return int((message.headers or {}).get(REVISION, self._revision_base + message.seq))

    async def _last(self, key: str):
        try:
            return await self._root._js.get_last_msg(self._stream, self._subject(key))
        except NotFoundError:
            return None

    def get(self, key: str) -> StateEntry | None:
        message = self._root._loop.run(self._last(key))
        if message is None:
            return None
        value = self._root._loop.run(nats_payload.decode(self._read_chunk, message.data or b""))
        return StateEntry(key=key, value=value, revision=self._revision(message))

    def get_bounded(self, key: str, max_bytes: int) -> StateEntry | None:
        message = self._root._loop.run(self._last(key))
        if message is None:
            return None
        value = self._root._loop.run(nats_payload.decode_bounded(self._read_chunk, message.data or b"", max_bytes))
        return StateEntry(key=key, value=value, revision=self._revision(message))

    def get_many(self, keys: list[str]) -> list[StateEntry | None]:
        root = self._root
        read = nats_batch.read_entries(root._js, self._stream, keys, self._subject, self._read_chunk, self._revision)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportPrivateUsage]
        return root._loop.run(read)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType, reportPrivateUsage]

    def create(self, key: str, value: bytes) -> int:
        try:
            return self._root._loop.run(self._write(key, value, 0))
        except APIError as exc:
            if exc.err_code != 10071:
                raise
            raise StateConflict(f"state key {key!r} exists") from exc

    async def _write(self, key: str, value: bytes, last: int) -> int:
        limit = nats_payload.room(self._root._nc.max_payload, key)
        pages = nats_batch.in_streams_account(self._root._js)
        part = functools.partial(self._create_chunk, key)
        value = await nats_payload.encode(part, value, limit, nats_payload.scope(key, last), pages)
        try:
            revision = await self._write_raw(key, value, last)
        except APIError as exc:
            if exc.err_code == 10071:
                prefix = f"{subject(self._swarm, 'state', self._bucket)}."
                await nats_payload.discard(self._root._js, self._stream, prefix, value)
            raise
        if pages:
            await self._reclaim(key, revision - self._revision_base)
        return revision

    async def _reclaim(self, key: str, below: int) -> None:
        prefix = f"{subject(self._swarm, 'state', self._bucket)}."
        await nats_payload.reclaim(self._root._js, self._stream, prefix, key, lambda: self._history(key), below)

    async def _history(self, key: str) -> list[bytes]:
        return await nats_payload.history(self._root._js, self._stream, self._subject(key))

    async def _write_raw(self, key: str, value: bytes, last: int) -> int:
        ack = await nats_payload.publish(
            self._root._js,
            self._subject(key),
            value,
            stream=self._stream,
            headers={LAST_SUBJECT_SEQUENCE: str(last)},
        )
        return self._revision_base + ack.seq

    async def _create_chunk(self, owner: str, key: str, value: bytes) -> None:
        headers = nats_payload.part_headers(owner)
        try:
            await nats_payload.publish(self._root._js, self._subject(key), value, stream=self._stream, headers=headers)
        except APIError as exc:
            if exc.err_code not in nats_payload.LOST_CREATE:
                raise

    async def _read_chunk(self, key: str) -> bytes:
        message = await self._last(key)
        if message is None:
            raise ValueError(f"state page {key!r} is missing")
        return message.data

    def update(self, key: str, value: bytes, revision: int) -> int:
        current = self._root._loop.run(self._last(key))
        if current is None or self._revision(current) != revision:
            raise StateConflict(f"state key {key!r} is not at revision {revision}")
        try:
            return self._root._loop.run(self._write(key, value, current.seq))
        except APIError as exc:
            if exc.err_code != 10071:
                raise
            raise StateConflict(f"state key {key!r} is not at revision {revision}") from exc

    def delete(self, key: str, revision: int) -> int:
        """Remove the key's messages up to revision, oldest first, so its name leaves the stream; a delete marker would
        keep it."""
        current = self._root._loop.run(self._last(key))
        if current is None or self._revision(current) != revision:
            raise StateConflict(f"state key {key!r} is not at revision {revision}")
        self._root._loop.run(self._erase(key, current.seq))
        return revision

    async def _erase(self, key: str, last: int) -> None:
        sequence = 1
        while sequence <= last and (message := await self._next(key, sequence)) is not None and message.seq <= last:
            await nats_remove.remove(self._root._js, self._stream, message.seq, self._bucket)
            sequence = message.seq + 1

    async def _next(self, key: str, sequence: int):
        try:
            return await self._root._js.get_msg(self._stream, seq=sequence, subject=self._subject(key), next=True)
        except NotFoundError:
            return None

    def watch(self, key: str, from_revision: int = 1) -> Iterator[StateEntry]:
        sequence = max(from_revision - self._revision_base, 1)
        while (message := self._root._loop.run(self._next(key, sequence))) is not None:
            sequence = message.seq + 1
            revision = self._revision(message)
            if revision >= from_revision:
                value = self._root._loop.run(nats_payload.decode(self._read_chunk, message.data or b""))
                yield StateEntry(key=key, value=value, revision=revision)
