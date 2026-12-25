import datetime
from typing import Any

from scripts.events import nats_batch, nats_payload, nats_sweep


class NatsStateStore:
    async def _write(self, key: str, value: bytes) -> int:
        self: Any
        revision = await self._kv.create(key, value)
        # ok: state-store-lists-names
        await nats_payload.reclaim(self._js, "stream", "prefix.", key, self._history, revision)
        # ruleid: state-store-lists-names
        await nats_payload.sweep(self._js, "stream", "prefix.", self._history, datetime.datetime.now(datetime.UTC))
        # ruleid: state-store-lists-names
        await nats_batch.subjects_under(self._js, "stream", "prefix._chunks.>")
        # ruleid: state-store-lists-names
        await nats_payload.reclaim_all(self._js, "stream", "prefix.")
        return revision

    async def _opened(self) -> Any:
        self: Any
        # ok: state-store-lists-names
        return await self._js.stream_info("stream")


class ScopedStateStore:
    async def _write(self, key: str, value: bytes) -> int:
        self: Any
        # ruleid: state-store-lists-names
        info = await self._root._js.stream_info(self._stream, subjects_filter="prefix.>")
        # ruleid: state-store-lists-names
        nats_sweep.sweep(self._root, lambda: True)
        return len(info.state.subjects or {})


async def _stale(js: Any, prefix: str) -> list[str]:
    # ok: state-store-lists-names
    parts = await nats_batch.subjects_under(js, "stream", f"{prefix}_chunks.>")
    # ruleid: state-store-lists-names
    keys = await nats_batch.subjects_under(js, "stream", f"{prefix}>")
    return parts + keys


async def _named(js: Any, prefix: str) -> list[str]:
    # ok: state-store-lists-names
    return await nats_batch.subjects_under(js, "stream", f"{prefix}>")
