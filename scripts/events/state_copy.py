"""agentihooks state-copy: copies the fleet state stores' Redis keys into their NATS KV buckets before their switch.

With no flag it counts and writes nothing; --apply copies, and a rerun writes nothing; --verify compares the key sets
and value digests of both sides. It never deletes from Redis or NATS and never changes a store switch.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from nats.aio.client import Client
from nats.js import JetStreamContext
from nats.js.errors import NotFoundError

from . import nats as nats_bus
from . import nats_batch, nats_payload, state
from .config import BACKEND_ENV, BusConfig
from .redis_state import RedisStateStore

MAPPED = "_mapped-"
CHUNKS = "_chunks."
NATS_KEY = re.compile(r"[-/_=a-zA-Z0-9]+(?:\.[-/_=a-zA-Z0-9]+)*")


class Refused(RuntimeError):
    pass


def nats_key(key: str) -> str:
    if NATS_KEY.fullmatch(key) and not key.startswith((MAPPED, CHUNKS)):
        return key
    return MAPPED + key.encode().hex()


def redis_key(name: str) -> str:
    return bytes.fromhex(name.removeprefix(MAPPED)).decode() if name.startswith(MAPPED) else name


def switched(bucket: str, environ: Mapping[str, str]) -> str | None:
    if bucket in state.bus_buckets(environ):
        return f"{bucket}: its switch is on ({state.BUS_BUCKETS_ENV} lists it), so Redis is no longer its current copy"
    if state.backend(environ) == "bus":
        return f"{bucket}: {state.BACKEND_ENV}=bus puts every state store on the bus, so Redis is no longer its copy"
    return None


def redis_hashes(redis: Any, bucket: str) -> list[str]:
    from scripts.hive import hive_state

    if bucket == hive_state.CREDENTIALS:
        from scripts.hive.auth import PREFIX

        return [RedisStateStore(redis, "credentials", PREFIX).watch_key]
    if bucket != hive_state.RECORDS:
        return [RedisStateStore(redis, bucket).watch_key]
    pattern = RedisStateStore(redis, "hive-*").watch_key
    head, tail = pattern.split("hive-*")
    found = (key.removeprefix(head).removesuffix(tail) for key in redis.scan_iter(match=pattern))
    return [RedisStateStore(redis, name).watch_key for name in sorted(found) if ":" not in name]


@dataclass(frozen=True)
class Source:
    values: dict[str, bytes]
    mapped: int
    ttl_ms: int


def read_redis(redis: Any, bucket: str) -> Source:
    values: dict[str, bytes] = {}
    holders: dict[str, str] = {}
    mapped = ttl_ms = 0
    for current in redis_hashes(redis, bucket):
        ttl_ms = max(ttl_ms, int(redis.pttl(current)))
        for key, raw in redis.hscan_iter(current):
            name = nats_key(key)
            if name in holders:
                raise Refused(f"{bucket}: key {key!r} is held by both {holders[name]} and {current}")
            holders[name] = current
            mapped += name != key
            values[name] = base64.b64decode(json.loads(raw)["value"])
    return Source(values, mapped, ttl_ms)


@dataclass(frozen=True)
class Room:
    used: int
    limit: int
    account_used: int
    account_limit: int

    def free(self) -> int | None:
        pairs = ((self.limit, self.used), (self.account_limit, self.account_used))
        spare = [limit - used for limit, used in pairs if limit >= 0]
        return min(spare) if spare else None


async def _entries(js: JetStreamContext, bucket: str) -> dict[str, bytes] | None:
    stream, prefix = f"KV_{bucket}", f"$KV.{bucket}."
    try:
        await js.stream_info(stream)
    except NotFoundError:
        return None
    found = await nats_batch.last_per_subject(js, stream, [f"{prefix}>"])
    held = {
        subject.removeprefix(prefix): last.data
        for subject, last in found.items()
        if last.headers.get(nats_batch.KV_OPERATION) is None
    }

    async def read(key: str) -> bytes:
        return held[key]

    return {key: await nats_payload.decode(read, value) for key, value in held.items() if not key.startswith(CHUNKS)}


async def _room(js: JetStreamContext, bucket: str) -> Room:
    account = await js.account_info()
    try:
        info = await js.stream_info(f"KV_{bucket}")
    except NotFoundError:
        limit = nats_bus.STATE_LIMITS.get(bucket, {}).get("max_bytes", -1)
        return Room(0, limit, account.storage, account.limits.max_storage)
    limit = -1 if info.config.max_bytes is None else info.config.max_bytes
    return Room(info.state.bytes, limit, account.storage, account.limits.max_storage)


class NatsTarget:
    def __init__(self, config: BusConfig) -> None:
        self._config = replace(config, scoped=False)
        self._loop = asyncio.new_event_loop()
        self._client = Client()
        auth = nats_bus.auth_options(config.credentials)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        options: dict[str, Any] = {**nats_bus.connect_options(config), **auth}
        self._loop.run_until_complete(self._client.connect(config.url or nats_bus.DEFAULT_URL, **options))
        self._js = self._client.jetstream()  # pyright: ignore[reportUnknownMemberType]
        self._writer: nats_bus.NatsBus | None = None
        self._provisioned: set[str] = set()

    def entries(self, bucket: str) -> dict[str, bytes] | None:
        return self._loop.run_until_complete(_entries(self._js, bucket))

    def room(self, bucket: str) -> Room:
        return self._loop.run_until_complete(_room(self._js, bucket))

    def write(self, bucket: str, key: str, value: bytes) -> None:
        if self._config.provision and bucket not in self._provisioned:
            self._loop.run_until_complete(nats_bus.provision_state(self._js, bucket, self._config.replicas))
            self._provisioned.add(bucket)
        if self._writer is None:
            self._writer = nats_bus.open_bus(replace(self._config, provision=False))
        store = self._writer.state(bucket, fleet=True)
        entry = store.get(key)
        if entry is None:
            store.create(key, value)
        else:
            store.update(key, value, entry.revision)

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
        self._loop.run_until_complete(self._client.close())
        self._loop.close()


def _digests(values: Mapping[str, bytes]) -> dict[str, str]:
    return {key: hashlib.sha256(value).hexdigest() for key, value in values.items()}


def count(bucket: str, source: Source, target: NatsTarget) -> str:
    held = target.entries(bucket)
    room = target.room(bucket)
    pending = {key: value for key, value in source.values.items() if (held or {}).get(key) != value}
    size = sum(len(value) for value in pending.values())
    free = room.free()
    return (
        f"{bucket}: redis keys {len(source.values)}, bytes {sum(len(value) for value in source.values.values())}, "
        f"mapped names {source.mapped}, ttl ms {source.ttl_ms}; "
        f"nats bucket {'present' if held is not None else 'absent'}, keys {len(held or {})}, "
        f"only in nats {len((held or {}).keys() - source.values.keys())}; "
        f"to write {len(pending)} keys, {size} bytes; stream used {room.used} limit {room.limit}, "
        f"account used {room.account_used} limit {room.account_limit}, "
        f"free {'unlimited' if free is None else free}, fits {'yes' if free is None or size <= free else 'no'}"
    )


def apply(bucket: str, source: Source, target: NatsTarget) -> str:
    if source.ttl_ms > 0:
        raise Refused(f"{bucket}: its Redis store expires in {source.ttl_ms} ms and its NATS bucket keeps no expiry")
    if source.mapped:
        raise Refused(
            f"{bucket}: {source.mapped} keys have names NATS refuses and its bus readers ask for the raw name, "
            "so a mapped copy would be unreachable"
        )
    held = target.entries(bucket) or {}
    pending = {key: value for key, value in source.values.items() if held.get(key) != value}
    for key in sorted(pending):
        target.write(bucket, key, pending[key])
    return (
        f"{bucket}: wrote {len(pending)} of {len(source.values)} keys, "
        f"{len(source.values) - len(pending)} unchanged, {len(held.keys() - source.values.keys())} only in nats kept"
    )


def verify(bucket: str, source: Source, target: NatsTarget) -> tuple[bool, str]:
    want = _digests(source.values)
    have = _digests(target.entries(bucket) or {})
    missing = len(want.keys() - have.keys())
    extra = len(have.keys() - want.keys())
    differing = sum(want[key] != have[key] for key in want.keys() & have.keys())
    same = not (missing or extra or differing)
    return same, (
        f"{bucket}: {'same' if same else 'differs'}; redis keys {len(want)}, nats keys {len(have)}, "
        f"missing {missing}, only in nats {extra}, differing {differing}"
    )


def run(buckets: list[str], mode: str, redis: Any, target: NatsTarget, environ: Mapping[str, str]) -> int:
    status = 0
    for bucket in buckets:
        try:
            reason = switched(bucket, environ)
            if reason is not None:
                raise Refused(reason)
            source = read_redis(redis, bucket)
            if mode == "verify":
                same, line = verify(bucket, source, target)
                status = max(status, int(not same))
            else:
                line = apply(bucket, source, target) if mode == "apply" else count(bucket, source, target)
        except (Refused, ValueError) as refusal:
            print(f"state-copy: refused {refusal}", file=sys.stderr)
            status = 2
            continue
        print(line)
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks state-copy", description=__doc__)
    parser.add_argument("store", choices=[*state.FLEET_BUCKETS, "all"])
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--apply", action="store_true", help="Copy every key NATS lacks or holds another value for")
    chosen.add_argument("--verify", action="store_true", help="Compare key sets and value digests; exit 1 on a gap")
    args = parser.parse_args(argv)
    from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

    redis = redis_client()
    config = BusConfig.from_environ()
    if config.backend != "nats":
        print(f"state-copy: {BACKEND_ENV} is {config.backend!r}; the copy needs the nats bus", file=sys.stderr)
        return 2
    buckets: list[str] = list(state.FLEET_BUCKETS) if args.store == "all" else [args.store]
    mode = "apply" if args.apply else "verify" if args.verify else "count"
    target = NatsTarget(config)
    try:
        return run(buckets, mode, redis, target, os.environ)
    finally:
        target.close()
