import asyncio
import json
import zlib
from typing import Any
from unittest.mock import AsyncMock

import pytest

from scripts.events import nats_payload
from scripts.events.bus import PayloadTooLarge


@pytest.mark.feature("service-store-diagnostics")
def test_bounded_decoder_keeps_small_plain_compressed_and_paged_values() -> None:
    read = AsyncMock(side_effect=[b"ab", b"cd"])
    decode = getattr(nats_payload, "decode_bounded")
    assert asyncio.run(decode(read, b"plain", 16)) == b"plain"
    assert asyncio.run(decode(read, nats_payload.COMPRESSED + zlib.compress(b"small"), 64)) == b"small"
    token = f"{'a' * 32}.7.{'b' * 32}"
    manifest = nats_payload.PAGED + json.dumps([token, 2]).encode()
    assert asyncio.run(decode(read, manifest, 128)) == b"abcd"
    assert [call.args[0] for call in read.call_args_list] == [f"_chunks.{token}.0", f"_chunks.{token}.1"]


@pytest.mark.feature("service-store-diagnostics")
def test_bounded_decoder_refuses_wire_and_expansion_limits() -> None:
    decode = getattr(nats_payload, "decode_bounded")
    for value in [b"x" * 65, nats_payload.COMPRESSED + zlib.compress(b"x" * 10000)]:
        with pytest.raises(PayloadTooLarge):
            asyncio.run(decode(AsyncMock(), value, 64))
    read = AsyncMock(return_value=b"x" * 80)
    manifest = nats_payload.PAGED + json.dumps([f"{'a' * 32}.7.{'b' * 32}", 2]).encode()
    with pytest.raises(PayloadTooLarge):
        asyncio.run(decode(read, manifest, 128))
    assert read.await_count == 2


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize(
    "manifest",
    [
        [f"{'a' * 32}.7.{'b' * 32}", 65],
        [f"{'a' * 32}.7.{'b' * 32}", -1],
        ["../bad", 1],
        [f"{'a' * 32}.7.{'b' * 32}", True],
    ],
)
def test_bounded_decoder_rejects_bad_manifests_before_fetching(manifest: list[object]) -> None:
    decode = getattr(nats_payload, "decode_bounded")
    read = AsyncMock()
    with pytest.raises((PayloadTooLarge, ValueError)):
        asyncio.run(decode(read, nats_payload.PAGED + json.dumps(manifest).encode(), 65536))
    read.assert_not_awaited()


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("scoped", [False, True])
def test_each_real_store_uses_bounded_decoding(scoped: bool) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.events.nats import NatsStateStore
    from scripts.events.nats_state import ScopedStateStore

    store: Any = object.__new__(ScopedStateStore if scoped else NatsStateStore)
    wire = nats_payload.COMPRESSED + zlib.compress(b"x" * 10000)
    message = SimpleNamespace(data=wire, value=wire, revision=3)
    loop = SimpleNamespace(run=asyncio.run)
    if scoped:
        store._root = SimpleNamespace(_loop=loop)
        store._last = AsyncMock(return_value=message)
        store._revision = Mock(return_value=3)
    else:
        store._loop = loop
        store._kv = SimpleNamespace(get=AsyncMock(return_value=message))
        store._refusals = None
        store._chunked = False
    with pytest.raises(PayloadTooLarge):
        getattr(store, "get_bounded")("known", 64)


@pytest.mark.feature("service-store-diagnostics")
def test_bounded_decoder_reads_the_real_writers_paged_value() -> None:
    chunks: dict[str, bytes] = {}

    async def write(key: str, part: bytes) -> None:
        chunks[key] = part

    value = bytes(range(256)) * 20
    wire = asyncio.run(nats_payload.encode(write, value, 128, nats_payload.scope("known", 7)))
    assert wire.startswith(nats_payload.PAGED)
    read = AsyncMock(side_effect=chunks.__getitem__)
    assert asyncio.run(nats_payload.decode_bounded(read, wire, 65536)) == value
    assert read.await_count == len(chunks)
