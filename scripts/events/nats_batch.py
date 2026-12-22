"""Reads the last message of many JetStream subjects through short lived consumers that each fit the payload limit."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nats.js import JetStreamContext
from nats.js.errors import APIError

from . import nats_payload
from .bus import StateEntry

INACTIVE_NS = 5_000_000_000
TIMEOUT_S = 5.0
WIDE = 256
KV_OPERATION = "KV-Operation"


@dataclass(frozen=True)
class Last:
    data: bytes
    headers: dict[str, str]
    seq: int


def _body(stream: str, subjects: list[str], deliver: str, headers_only: bool = False) -> bytes:
    config = {
        "deliver_policy": "last_per_subject",
        "ack_policy": "none",
        "filter_subjects": subjects,
        "deliver_subject": deliver,
        "inactive_threshold": INACTIVE_NS,
        "mem_storage": True,
        "num_replicas": 1,
        **({"headers_only": True} if headers_only else {}),
    }
    return json.dumps({"stream_name": stream, "config": config}).encode()


def _groups(stream: str, subjects: list[str], deliver: str, limit: int) -> list[list[str]]:
    """Splits subjects into runs whose consumer create fits limit; a subject too long alone is a run of its own."""
    base = len(_body(stream, [], deliver))
    groups: list[list[str]] = []
    sizes: list[int] = []
    for subject in subjects:
        length = len(json.dumps(subject).encode())
        if groups and sizes[-1] + 2 + length <= limit:
            groups[-1].append(subject)
            sizes[-1] += 2 + length
        else:
            groups.append([subject])
            sizes.append(base + length)
    return groups


def _shared(subjects: list[str]) -> str:
    """The longest token prefix every subject extends by at least one token, or an empty string."""
    split = [subject.split(".") for subject in subjects]
    common = min(len(tokens) for tokens in split) - 1
    for index in range(common):
        if any(tokens[index] != split[0][index] for tokens in split):
            common = index
            break
    return ".".join(split[0][:common])


async def last_per_subject(
    js: JetStreamContext, stream: str, subjects: list[str], headers_only: bool = False
) -> dict[str, Last]:
    """Maps each subject that holds a message to its last one, without its data for headers_only.

    More than WIDE subjects under one shared prefix are read through one wildcard consumer, since a create naming
    tens of thousands of filters outlasts its timeout; fewer go in runs of named filters whose create fits the limit.
    """
    wanted = list(dict.fromkeys(subjects))
    if not wanted:
        return {}
    if len(wanted) > WIDE and (shared := _shared(wanted)):
        held = set(wanted)
        every = await _last(js, stream, [f"{shared}.>"], headers_only)
        return {subject: last for subject, last in every.items() if subject in held}
    return await _last(js, stream, wanted, headers_only)


async def _last(js: JetStreamContext, stream: str, wanted: list[str], headers_only: bool) -> dict[str, Last]:
    nc = js._nc  # pyright: ignore[reportPrivateUsage]
    create = f"{js._prefix}.CONSUMER.CREATE.{stream}"  # pyright: ignore[reportPrivateUsage]
    found: dict[str, Last] = {}
    for group in _groups(stream, wanted, nc.new_inbox(), nc.max_payload):
        sub = await nc.subscribe(nc.new_inbox())  # pyright: ignore[reportUnknownMemberType]
        try:
            body = _body(stream, group, sub.subject, headers_only)
            nats_payload.validate(nc, create, body)
            reply = await nc.request(create, body, timeout=TIMEOUT_S)
            info = json.loads(reply.data)
            if "error" in info:
                raise APIError.from_error(info["error"])
            for _ in range(info["num_pending"] + info["delivered"]["consumer_seq"]):
                msg = await sub.next_msg(timeout=TIMEOUT_S)
                found[msg.subject] = Last(msg.data or b"", dict(msg.headers or {}), msg.metadata.sequence.stream)
        finally:
            await sub.unsubscribe()
    return found


async def read_entries(
    js: JetStreamContext,
    stream: str,
    keys: list[str],
    subject: Callable[[str], str],
    read_chunk: Callable[[str], Awaitable[bytes]],
    revision: Callable[[Last], int],
) -> list[StateEntry | None]:
    """Answers each key, in order, with its decoded last entry, or None when it is missing or deleted."""
    found = await last_per_subject(js, stream, [subject(key) for key in keys])
    entries: dict[str, StateEntry] = {}
    for key in dict.fromkeys(keys):
        last = found.get(subject(key))
        if last is not None and last.headers.get(KV_OPERATION) is None:
            value = await nats_payload.decode(read_chunk, last.data)
            entries[key] = StateEntry(key=key, value=value, revision=revision(last))
    return [entries.get(key) for key in keys]
