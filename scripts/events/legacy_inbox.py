"""Which swarms own entries of the inbox bucket that every swarm shared before each had state streams of its own."""

import re
import zlib
from typing import Any
from weakref import WeakKeyDictionary

from nats.js import JetStreamContext
from nats.js.api import StreamState

from . import nats_batch, nats_payload
from .envelope import Envelope

BUCKET = "inbox"
STREAM, PREFIX = f"KV_{BUCKET}", f"$KV.{BUCKET}."
DELIVERY = re.compile(r"delivery\.[0-9a-f]{64}")
BATCH = 256

_READ: WeakKeyDictionary[JetStreamContext, tuple[tuple[int, int], frozenset[str] | None]] = WeakKeyDictionary()


async def owners(js: JetStreamContext, state: StreamState) -> frozenset[str] | None:
    """The swarms with a live message in the bucket, or None while it holds a live entry whose owner cannot be told.

    A delivery record names no swarm; it belongs to the swarm of the message it confirms. One without its message
    refuses nobody: only migrate_state removes messages, of a swarm that has its own stream by then. The answer is
    kept until the bucket changes, since the hub asks again for a refused swarm on every pass.
    """
    mark = (state.last_seq, state.messages)
    kept = _READ.get(js)
    if kept is None or kept[0] != mark:
        kept = _READ[js] = (mark, await _owners(js))
    return kept[1]


async def _owners(js: JetStreamContext) -> frozenset[str] | None:
    every = await nats_batch.last_per_subject(js, STREAM, [f"{PREFIX}>"], headers_only=True)
    named = [
        subject
        for subject, last in every.items()
        if nats_batch.KV_OPERATION not in last.headers and not _nameless(subject.removeprefix(PREFIX))
    ]

    async def chunk(key: str) -> bytes:
        page: Any = await js.get_msg(STREAM, subject=f"{PREFIX}{key}")
        return page.data or b""

    found: set[str] = set()
    for start in range(0, len(named), BATCH):
        for last in await nats_batch.one_by_one(js, STREAM, named[start : start + BATCH]):
            if last is None or nats_batch.KV_OPERATION in last.headers:
                continue
            try:
                found.add(Envelope.decode(await nats_payload.decode(chunk, last.data)).swarm)
            except (TypeError, ValueError, zlib.error):
                return None
    return frozenset(found)


def _nameless(key: str) -> bool:
    """Whether the key is a delivery record or a page of a large value, which belong to the message they are part of."""
    return bool(DELIVERY.fullmatch(key) or nats_payload.STAGED.fullmatch(key))
