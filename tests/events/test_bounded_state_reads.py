import asyncio
import json
import zlib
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
    manifest = nats_payload.PAGED + json.dumps(["a" * 32, 2]).encode()
    assert asyncio.run(decode(read, manifest, 128)) == b"abcd"
    assert [call.args[0] for call in read.call_args_list] == [f"_chunks.{'a' * 32}.0", f"_chunks.{'a' * 32}.1"]


@pytest.mark.feature("service-store-diagnostics")
def test_bounded_decoder_refuses_wire_and_expansion_limits() -> None:
    decode = getattr(nats_payload, "decode_bounded")
    for value in [b"x" * 65, nats_payload.COMPRESSED + zlib.compress(b"x" * 10000)]:
        with pytest.raises(PayloadTooLarge):
            asyncio.run(decode(AsyncMock(), value, 64))
    read = AsyncMock(return_value=b"x" * 40)
    manifest = nats_payload.PAGED + json.dumps(["a" * 32, 2]).encode()
    with pytest.raises(PayloadTooLarge):
        asyncio.run(decode(read, manifest, 64))
    assert read.await_count <= 2


@pytest.mark.feature("service-store-diagnostics")
@pytest.mark.parametrize("manifest", [["a" * 32, 65], ["a" * 32, -1], ["../bad", 1], ["a" * 32, True]])
def test_bounded_decoder_rejects_bad_manifests_before_fetching(manifest: list[object]) -> None:
    decode = getattr(nats_payload, "decode_bounded")
    read = AsyncMock()
    with pytest.raises((PayloadTooLarge, ValueError)):
        asyncio.run(decode(read, nats_payload.PAGED + json.dumps(manifest).encode(), 65536))
    read.assert_not_awaited()
