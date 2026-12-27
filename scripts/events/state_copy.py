"""agentihooks state-copy: copies the fleet state stores' Redis keys into their NATS KV buckets before their switch.

With no flag it counts and writes nothing; --apply copies, and a rerun writes nothing; --verify compares the key sets
and value digests of both sides. --cutover reads a Deployment container's live switch list, copies every store
it lacks and verifies each store this process's list adds; with nothing added it copies nothing. Hive logins are
counted and verified but never copied, and a cutover that adds them is refused. --back goes the other way for the
stores live on NATS (state_back). It never deletes from Redis or NATS and never changes a store switch.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from nats.aio.client import Client
from nats.errors import Error as NatsError
from nats.js import JetStreamContext
from nats.js.errors import NotFoundError

from . import nats as nats_bus
from . import nats_batch, nats_payload, nats_replicas, state
from .bus import StateStore
from .config import BACKEND_ENV, CREDENTIALS_ENV, BusConfig
from .redis_state import RedisStateStore

NAMES = "names"
HIVES = "hives"
LOGINS = "hive-credentials"
NO_LOGIN_COPY = f"{LOGINS}: a login is never copied, since a copy cannot tell a revoked or rotated one from a live one"
SERVICE = "service."
CLOCKS = {HIVES: "heartbeat_at", LOGINS: "expires"}
BEATS = {HIVES: ("heartbeat_at", "beat_at", "link_rtt_ms", "link_slow_beats"), LOGINS: ("expires",)}
LEFT_OUT = {
    HIVES: "heartbeat_at, beat_at, link_rtt_ms, link_slow_beats and members.*.heartbeat_at",
    LOGINS: "expires of service logins",
}
SCAN_PAGE = 1000
AGREE_READINGS = 31
AGREE_PAUSE_S = 3.0
MAPPED = "_mapped-"
CHUNKS = "_chunks."
NATS_KEY = re.compile(r"[-/_=a-zA-Z0-9]+(?:\.[-/_=a-zA-Z0-9]+)*")
ACCOUNT_INFO = "$JS.API.INFO"
VIOLATION = re.compile(r'permissions violation for \w+ to "([^"]+)"', re.IGNORECASE)


class Refused(RuntimeError):
    pass


class Unreadable(RuntimeError):
    def __init__(self, subject: str) -> None:
        super().__init__(
            f"NATS refused {subject} to this login; reading it needs a login that may publish {subject}, "
            f"such as the controller's, named by {CREDENTIALS_ENV}"
        )


class Violations:
    def __init__(self) -> None:
        self.subjects: list[str] = []

    def recording(self, then: Callable[[Exception], Awaitable[None]] | None) -> Callable[[Exception], Awaitable[None]]:
        async def record(error: Exception) -> None:
            if found := VIOLATION.search(str(error)):
                self.subjects.append(found[1])
            if then is not None:
                await then(error)

        return record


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
    found = (key.removeprefix(head).removesuffix(tail) for key in redis.scan_iter(match=pattern, count=SCAN_PAGE))
    return [RedisStateStore(redis, name).watch_key for name in sorted(found) if ":" not in name]


@dataclass(frozen=True)
class Source:
    values: dict[str, bytes]
    mapped: int
    ttl_ms: int


def _stored(bucket: str, key: str, raw: str) -> bytes:
    """The value of one store row; a row that cannot be read is refused by its kind, never by its key or content."""
    try:
        return base64.b64decode(json.loads(raw)["value"])
    except (KeyError, TypeError, ValueError):
        kind = f"{key.partition('.')[0]} value" if "." in key and bucket != HIVES else "value"
        raise Refused(f"{bucket}: cannot be read; Redis holds a malformed {kind}") from None


def read_redis(redis: Any, bucket: str) -> Source:
    values: dict[str, bytes] = {}
    holders: dict[str, str] = {}
    mapped = ttl_ms = 0
    if bucket == NAMES:
        from scripts.swarm.naming import NameRegistry

        values = {key: json.dumps(value).encode() for key, value in NameRegistry(redis).legacy_rows(redis).items()}
    for current in redis_hashes(redis, bucket):
        ttl_ms = max(ttl_ms, int(redis.pttl(current)))
        for key, raw in redis.hscan_iter(current):
            name = nats_key(key)
            if name in holders:
                raise Refused(f"{bucket}: key {key!r} is held by both {holders[name]} and {current}")
            holders[name] = current
            mapped += name != key
            values[name] = _stored(bucket, key, raw)
    return Source(values, mapped, ttl_ms)


@dataclass(frozen=True)
class Room:
    used: int | None
    limit: int | None
    account_used: int | None
    account_limit: int | None
    refused: tuple[str, ...] = ()

    def free(self) -> int | None:
        pairs = ((self.limit, self.used), (self.account_limit, self.account_used))
        spare = [limit - used for limit, used in pairs if limit is not None and used is not None and limit >= 0]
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


async def _past(js: JetStreamContext, stream: str, subject: str) -> list[bytes]:
    """Every value NATS still keeps for one key, oldest first; a paged one stays a reference no store value equals."""
    values: list[bytes] = []
    sequence = 1
    while True:
        try:
            message = await js.get_msg(stream, seq=sequence, subject=subject, next=True)
        except NotFoundError:
            return values
        sequence = (message.seq or sequence) + 1
        values.append(nats_payload.expanded(message.data or b""))


async def _account(js: JetStreamContext) -> tuple[int, int]:
    account = await js.account_info()
    return account.storage, account.limits.max_storage


async def _stream(js: JetStreamContext, bucket: str) -> tuple[int, int]:
    try:
        info = await js.stream_info(f"KV_{bucket}")
    except NotFoundError:
        return 0, nats_bus.STATE_LIMITS.get(bucket, {}).get("max_bytes", -1)
    return info.state.bytes, -1 if info.config.max_bytes is None else info.config.max_bytes


class NatsTarget:
    def __init__(self, config: BusConfig) -> None:
        self._config = replace(config, scoped=False)
        self._loop = asyncio.new_event_loop()
        self._client = Client()
        auth = nats_bus.auth_options(config.credentials)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        options: dict[str, Any] = {**nats_bus.connect_options(config), **auth}
        self.violations = Violations()
        refusals = nats_bus.Refusals()
        options["error_cb"] = refusals.recording(self.violations.recording(options.get("error_cb")))
        self._loop.run_until_complete(self._client.connect(config.url or nats_bus.DEFAULT_URL, **options))
        self._js = self._client.jetstream()  # pyright: ignore[reportUnknownMemberType]
        self._js._api_request = refusals.ending(self._js._api_request)  # pyright: ignore[reportPrivateUsage]
        self._writer: nats_bus.NatsBus | None = None
        self._provisioned: set[str] = set()
        self._refused: dict[str, Unreadable] = {}

    def _read[T](self, read: Coroutine[Any, Any, T], subject: str, *more: str) -> T:
        if refusal := self._refused.get(subject):
            read.close()
            raise refusal
        seen = len(self.violations.subjects)
        try:
            return self._loop.run_until_complete(read)
        except NatsError as error:
            named = VIOLATION.search(str(error))
            recorded = self.violations.subjects[seen:]
            if named is None and not (isinstance(error, asyncio.TimeoutError) and recorded):
                raise
            reported = named[1] if named else recorded[-1]
            refused = next((one for one in (subject, *more) if one.lower() == reported.lower()), reported)
            self._refused[refused] = Unreadable(refused)
            raise self._refused[refused] from error

    def _reading(self, read: Coroutine[Any, Any, tuple[int, int]], subject: str) -> tuple[int, int] | Unreadable:
        try:
            return self._read(read, subject)
        except Unreadable as refusal:
            return refusal

    def entries(self, bucket: str) -> dict[str, bytes] | None:
        stream = f"KV_{bucket}"
        more = (f"$JS.API.{verb}.{stream}" for verb in ("CONSUMER.CREATE", "STREAM.MSG.GET"))
        return self._read(_entries(self._js, bucket), f"$JS.API.STREAM.INFO.{stream}", *more)

    def unsealed(self) -> list[str]:
        """The buckets of the account that accept rollups."""
        found = self._read(nats_replicas.rollup_buckets(self._js), "$JS.API.STREAM.LIST")
        return sorted((info.config.name or "").removeprefix("KV_") for info in found)

    def past(self, bucket: str, key: str) -> list[bytes]:
        stream = f"KV_{bucket}"
        return self._read(_past(self._js, stream, f"$KV.{bucket}.{key}"), f"$JS.API.STREAM.MSG.GET.{stream}")

    def room(self, bucket: str) -> Room:
        stream = self._reading(_stream(self._js, bucket), f"$JS.API.STREAM.INFO.KV_{bucket}")
        account = self._reading(_account(self._js), ACCOUNT_INFO)
        refused = tuple(dict.fromkeys(str(part) for part in (stream, account) if isinstance(part, Unreadable)))
        used, limit = (None, None) if isinstance(stream, Unreadable) else stream
        account_used, account_limit = (None, None) if isinstance(account, Unreadable) else account
        return Room(used, limit, account_used, account_limit, refused)

    def write(self, bucket: str, key: str, value: bytes) -> None:
        if self._config.provision and bucket not in self._provisioned:
            made = nats_bus.provision_state(self._js, bucket, *self._config.counts(bucket))
            create, *more = (f"$JS.API.STREAM.{verb}.KV_{bucket}" for verb in ("CREATE", "INFO", "UPDATE"))
            self._read(made, create, *more)
            self._provisioned.add(bucket)
        store = self._store(bucket)
        entry = store.get(key)
        if entry is None:
            store.create(key, value)
        else:
            store.update(key, value, entry.revision)

    def _store(self, bucket: str) -> StateStore:
        if self._writer is None:
            self._writer = nats_bus.open_bus(replace(self._config, provision=False))
        return self._writer.state(bucket, fleet=True)

    def close(self) -> None:
        """Close every connection; one NATS dropped before is named and never replaces the answer already given."""
        closes: list[Callable[[], object]] = [lambda: self._loop.run_until_complete(self._client.close())]
        if self._writer is not None:
            closes.insert(0, self._writer.close)
        for close in closes:
            try:
                close()
            except (*unanswered(), RuntimeError) as error:
                print(f"state-copy: a NATS connection did not close cleanly ({_named(error)})", file=sys.stderr)
        self._loop.close()


def _digests(values: Mapping[str, bytes]) -> dict[str, str]:
    return {key: hashlib.sha256(value).hexdigest() for key, value in values.items()}


def _blanked(record: dict[str, Any], beats: tuple[str, ...]) -> dict[str, Any]:
    return {field: None if field in beats else value for field, value in record.items()}


def _record(value: bytes) -> dict[str, Any] | None:
    found: dict[str, Any] | list[Any] | None = json.loads(value) if value else None
    return found if isinstance(found, dict) else None


def _still(record: dict[str, Any], beats: tuple[str, ...]) -> dict[str, Any]:
    still = _blanked(record, beats)
    if "members" in still:
        still["members"] = {name: _blanked(entry, ("heartbeat_at",)) for name, entry in still["members"].items()}
    return still


def _only_beats(bucket: str, key: str, want: bytes, have: bytes) -> bool:
    """True when two copies differ only in the fields a beat moves and the NATS copy is not the newer one."""
    if bucket not in BEATS or (bucket == LOGINS and not key.startswith(SERVICE)):
        return False
    current, copied, clock = _record(want), _record(have), CLOCKS[bucket]
    if current is None or copied is None or copied.get(clock, 0) > current.get(clock, 0):
        return False
    return _still(current, BEATS[bucket]) == _still(copied, BEATS[bucket])


def _shown(value: int | None) -> str:
    return "not readable" if value is None else str(value)


def count(bucket: str, source: Source, target: NatsTarget) -> str:
    unread: tuple[str, ...] = ()
    try:
        held = target.entries(bucket)
    except Unreadable as refusal:
        held, unread = None, (str(refusal),)
    room = target.room(bucket)
    refused = tuple(dict.fromkeys((*unread, *room.refused)))
    pending = {key: value for key, value in source.values.items() if (held or {}).get(key) != value}
    size = sum(len(value) for value in pending.values())
    free = room.free()
    nats = (
        "nats keys not readable; to write unknown"
        if unread
        else f"nats bucket {'present' if held is not None else 'absent'}, keys {len(held or {})}, "
        f"only in nats {len((held or {}).keys() - source.values.keys())}; "
        f"to write {len(pending)} keys, {size} bytes"
    )
    fits = (
        "free unknown, fits unknown"
        if refused
        else f"free {'unlimited' if free is None else free}, fits {'yes' if free is None or size <= free else 'no'}"
    )
    return (
        f"{bucket}: redis keys {len(source.values)}, bytes {sum(len(value) for value in source.values.values())}, "
        f"mapped names {source.mapped}, ttl ms {source.ttl_ms}; {nats}; "
        f"stream used {_shown(room.used)} limit {_shown(room.limit)}, "
        f"account used {_shown(room.account_used)} limit {_shown(room.account_limit)}, {fits}"
        + "".join(f"; not readable: {reason}" for reason in refused)
    )


def apply(bucket: str, source: Source, target: NatsTarget) -> str:
    if bucket == LOGINS:
        raise Refused(NO_LOGIN_COPY)
    if source.ttl_ms > 0:
        raise Refused(f"{bucket}: its Redis store expires in {source.ttl_ms} ms and its NATS bucket keeps no expiry")
    if source.mapped:
        raise Refused(
            f"{bucket}: {source.mapped} keys have names NATS refuses and its bus readers ask for the raw name, "
            "so a mapped copy would be unreachable"
        )
    try:
        held = target.entries(bucket) or {}
    except Unreadable as refusal:
        raise Refused(f"{bucket}: its NATS keys cannot be read, so nothing is copied blind; {refusal}") from refusal
    room = target.room(bucket)
    if room.refused:
        raise Refused(f"{bucket}: its room cannot be read, so nothing is copied blind; {'; '.join(room.refused)}")
    pending = {key: value for key, value in source.values.items() if held.get(key) != value}
    try:
        for key in sorted(pending):
            target.write(bucket, key, pending[key])
    except Unreadable as refusal:
        raise Refused(f"{bucket}: its store cannot be opened, so nothing is copied; {refusal}") from refusal
    return (
        f"{bucket}: wrote {len(pending)} of {len(source.values)} keys, "
        f"{len(source.values) - len(pending)} unchanged, {len(held.keys() - source.values.keys())} only in nats kept"
    )


def verify(bucket: str, source: Source, target: NatsTarget) -> tuple[bool, str]:
    want = _digests(source.values)
    try:
        held = target.entries(bucket) or {}
    except Unreadable as refusal:
        return False, f"{bucket}: unknown; redis keys {len(want)}, nats keys not readable; not readable: {refusal}"
    have = _digests(held)
    missing = len(want.keys() - have.keys())
    extra = len(have.keys() - want.keys())
    changed = [key for key in want.keys() & have.keys() if want[key] != have[key]]
    beats = sum(_only_beats(bucket, key, source.values[key], held[key]) for key in changed)
    differing = len(changed) - beats
    left_out = f"; {beats} moved only by a beat, left out {LEFT_OUT[bucket]}" if beats else ""
    same = not (missing or extra or differing)
    return same, (
        f"{bucket}: {'same' if same else 'differs'}; redis keys {len(want)}, nats keys {len(have)}, "
        f"missing {missing}, only in nats {extra}, differing {differing}{left_out}"
    )


def unanswered() -> tuple[type[BaseException], ...]:
    from scripts.storage.errors import StoreError

    return (NatsError, OSError, StoreError)


def _named(error: BaseException) -> str:
    return f"{type(error).__module__.partition('.')[0]} {type(error).__name__}"


def agreed(bucket: str, redis: Any, target: NatsTarget) -> tuple[bool, str]:
    """Whether a store written to both sides holds each key the same on both at some reading of this check.

    One reading asks Redis first and NATS after it, so a beat, a renewal or a new login in between differs in that
    reading alone, and a reading NATS does not answer counts for nothing. A key no reading finds the same has a writer
    that reaches one side only, or a write NATS missed."""
    left: set[str] | None = None
    answered = 0
    for reading in range(1, AGREE_READINGS + 1):
        try:
            want = read_redis(redis, bucket).values
            held = target.entries(bucket) or {}
        except Unreadable as refusal:
            return False, f"{bucket}: cannot be read; {refusal}"
        except unanswered() as error:
            print(f"{bucket}: reading {reading} went unanswered ({_named(error)})", file=sys.stderr)
        else:
            answered += 1
            differing = {key for key in want.keys() | held.keys() if want.get(key) != held.get(key)}
            left = differing if left is None else left & differing
            if not left:
                return True, f"{bucket}: same; redis keys {len(want)}, nats keys {len(held)}, readings {reading}"
        time.sleep(AGREE_PAUSE_S)
    if left is None:
        return False, f"{bucket}: cannot be read; none of {AGREE_READINGS} readings was answered"
    return False, f"{bucket}: differs; {len(left)} keys never the same in {answered} readings"


def run(buckets: list[str], mode: str, redis: Any, target: NatsTarget, environ: Mapping[str, str]) -> int:
    from scripts.hive import both_stores

    status = 0
    for bucket in buckets:
        try:
            reason = switched(bucket, environ)
            if reason is not None:
                raise Refused(reason)
            source = read_redis(redis, bucket)
            if mode == "verify":
                both = bucket in both_stores.buckets(environ)
                same, line = agreed(bucket, redis, target) if both else verify(bucket, source, target)
                status = max(status, int(not same))
            else:
                line = apply(bucket, source, target) if mode == "apply" else count(bucket, source, target)
        except (Refused, ValueError) as refusal:
            print(f"state-copy: refused {refusal}", file=sys.stderr)
            status = 2
            continue
        print(line)
    return status


def rollups(target: NatsTarget) -> int:
    """Name every bucket that accepts rollups, through which a login that may write one key can empty it."""
    try:
        found = target.unsealed()
    except Unreadable as refusal:
        print(f"rollups: unknown; {refusal}")
        return 1
    print(f"rollups: {len(found)} buckets accept them{': ' + ', '.join(found) if found else ''}")
    return int(bool(found))


class Api(Protocol):
    def send(self, method: str, path: str) -> tuple[int, Any]: ...


def live_switch(api: Api, namespace: str, workload: str) -> str:
    deployment, _, container = workload.partition("/")
    if not (deployment and container):
        raise Refused(f"--cutover takes DEPLOYMENT/CONTAINER, not {workload!r}")
    status, body = api.send("GET", f"/apis/apps/v1/namespaces/{namespace}/deployments/{deployment}")
    if status != 200:
        raise Refused(f"the API server answered {status} for {namespace}/{deployment}")
    containers = body["spec"]["template"]["spec"]["containers"]
    found = next((one for one in containers if one["name"] == container), None)
    if found is None:
        raise Refused(f"{namespace}/{deployment} runs no container {container}")
    entry: dict[str, Any] = next(
        (one for one in found.get("env", []) if one["name"] == state.BUS_BUCKETS_ENV), dict[str, Any]()
    )
    if "valueFrom" in entry:
        raise Refused(f"{namespace}/{deployment} takes {state.BUS_BUCKETS_ENV} from a reference")
    return entry.get("value", "")


def ended(buckets: list[str], environ: Mapping[str, str], live: str) -> int | None:
    """The exit code of a cutover that has nothing to copy or check, or is refused; None when it has."""
    from scripts.hive import both_stores

    try:
        switching = state.bus_buckets(environ) - state.bus_buckets({state.BUS_BUCKETS_ENV: live})
        written = both_stores.buckets(environ)
    except ValueError as refusal:
        print(f"state-copy: refused {refusal}", file=sys.stderr)
        return 2
    if LOGINS in switching - written:
        print(f"state-copy: refused {NO_LOGIN_COPY}", file=sys.stderr)
        return 2
    if not switching.intersection(buckets):
        print(f"state-copy: nothing to cut over; the live switch lists {live or 'no store'}")
        return 0
    return None


def cutover(buckets: list[str], redis: Any, target: NatsTarget, environ: Mapping[str, str], live: str) -> int:
    from scripts.hive import both_stores

    if (code := ended(buckets, environ, live)) is not None:
        return code
    held = {**environ, state.BUS_BUCKETS_ENV: live}
    on = state.bus_buckets(held)
    switching = state.bus_buckets(environ) - on
    written = both_stores.buckets(environ)
    status = 0
    for bucket in buckets:
        if bucket in on:
            print(f"{bucket}: kept, its switch is already on")
            continue
        if bucket in written:
            print(f"{bucket}: not copied, every write already reaches both stores")
        elif bucket == LOGINS:
            print(f"{bucket}: left alone, logins are never copied")
        else:
            status = max(status, run([bucket], "apply", redis, target, held))
        if bucket in switching:
            status = max(status, run([bucket], "verify", redis, target, held))
    return status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks state-copy", description=__doc__)
    parser.add_argument("store", choices=[*state.FLEET_BUCKETS, "all"])
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument("--apply", action="store_true", help="Copy every key NATS lacks or holds another value for")
    chosen.add_argument("--verify", action="store_true", help="Compare key sets and value digests; exit 1 on a gap")
    chosen.add_argument(
        "--cutover",
        metavar="DEPLOYMENT/CONTAINER",
        help="Copy every store that container's live switch lacks and verify each store this switch list adds",
    )
    parser.add_argument(
        "--back", action="store_true", help="Count, or with --apply write, what Redis lacks of the stores live on NATS"
    )
    args = parser.parse_args(argv)
    if args.back and (args.verify or args.cutover):
        parser.error("--back goes alone or with --apply")
    from scripts.swarm.store import redis_client  # pyright: ignore[reportUnknownVariableType]

    config = BusConfig.from_environ()
    if config.backend != "nats":
        print(f"state-copy: {BACKEND_ENV} is {config.backend!r}; the copy needs the nats bus", file=sys.stderr)
        return 2
    buckets: list[str] = list(state.FLEET_BUCKETS) if args.store == "all" else [args.store]
    mode = "apply" if args.apply else "verify" if args.verify else "count"
    live: str | None = None
    if args.cutover:
        from scripts.swarm_v2.kubernetes import client

        try:
            namespace = (client.ACCOUNT / "namespace").read_text().strip()
            live = live_switch(client.KubeHttp.in_cluster(os.environ), namespace, args.cutover)
        except (Refused, OSError, KeyError) as refusal:
            print(f"state-copy: refused the cutover, its live switch is unread: {refusal}", file=sys.stderr)
            return 2
        if (code := ended(buckets, os.environ, live)) is not None:
            return code
    target: NatsTarget | None = None
    try:
        redis = redis_client()
        target = NatsTarget(config)
        if args.back:
            from . import state_back

            return state_back.run(args.store, args.apply, redis, target, os.environ)
        if live is not None:
            return cutover(buckets, redis, target, os.environ, live)
        status = run(buckets, mode, redis, target, os.environ)
        return max(status, rollups(target)) if args.verify else status
    except unanswered() as error:
        if live is None:
            raise
        print(f"state-copy: refused, a store cannot be read ({_named(error)}); nothing is switched", file=sys.stderr)
        return 2
    finally:
        if target is not None:
            target.close()
