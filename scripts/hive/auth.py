"""Hive credentials: a member is minted with a ledger credential in the hive state store and a Redis ACL user."""

import dataclasses
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from scripts import openbao_kv
from scripts.auth import switch
from scripts.events import state
from scripts.events.bus import StateConflict, StateStore
from scripts.events.redis_state import RedisStateStore, _entry
from scripts.hive import both_stores, bus_revocations, hive_state, redis_acl, write_stop
from scripts.swarm.keyspace import ROOT

# Outside the ROOT keyspace, so a member's ACL user cannot read the credential store.
PREFIX = f"{ROOT}-hive"
NAME_ENV = "AGENTIHOOKS_HIVE_NAME"
# ACL cannot confine a user to one database, so a hive's Redis serves that hive alone.
ACL_PATTERNS = (f"{ROOT}:*",)
ACL_CATEGORIES = ("+@all", "-@admin", "-@dangerous")
# Only keys a traced worker command writes; an entry with no writer widens every member's login.
WORKER_KEYS = (
    "swarm:*:agents",
    "swarm:*:hosts",
    "swarm:*:executions",
    "swarm:*:lease-cache",
    "swarm:state:fencing:*",
    "swarm:*:fence:*",
    "swarm:state:counters:*",
    "swarm:*:execution-publishing",
    "swarm:*:codex-transport",
    "swarm:*:codex-endpoints",
    "swarm:*:codex-openings",
    "swarm:*:codex-viewers",
    "swarm:*:launch-endings",
    "swarm:*:spawned",
    "swarm:*:identity-conflicts",
    "swarm:*:desired-routes",
    "swarm:*:state-since",
    "swarm:*:claim:*",
    "swarm:*:ready",
    "swarm:*:restart-causes",
    "swarm:*:transfers",
    "swarm:*:handoff:*",
    "swarm:*:handoff-seat:*",
    "swarm:*:handoff-envelope:*",
    "swarm:*:findings",
    "swarm:*:checks:*",
    "swarm:*:merge-stall",
    "swarm:*:merge-stall-notice",
    "swarm:*:queue-priority-active",
    "swarm:*:queue-priority-displaced",
    "swarm:*:merge-priority-order",
    "swarm:*:hive-placement-waits",
    "swarm:*:dev-red",
    "swarm:*:prerequisite-waits",
    "swarm:*:stage-covers",
    "swarm:*:gate-lifts:tasks:*",
    "swarm:*:gate-lift-drops",
    "swarm:*:expert-lineages",
    "swarm:*:expert-running",
    "swarm:*:expert-proofs",
    "swarm:*:expert-closing",
    "swarm:*:review:*",
    "swarm:*:review-tasks",
    "seat:*:recaps",
    "seat:*:learned",
    "seat-learned:*",
    "seat-of:*:exit",
    "instruction-register:*",
)
INDEX = hive_state.LEGACY_INDEX
MASTERS = both_stores.MASTERS
MASTERS_ENV = "AGENTIHOOKS_HIVE_MASTER_MEMBERS"
STATE_ADMINS_ENV = "AGENTIHOOKS_HIVE_STATE_ADMIN_MEMBERS"
MEMBER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
MASTER_FAMILIES = (
    "swarm",
    "seat",
    "seat-of",
    "seat-index",
    "seat-legacy",
    "seat-learned",
    "culture",
    "names",
    "inbox",
)
ENV_FILE = "hive.env"
OPENBAO_ACCESSOR = "openbao_accessor"
PASSWORDS = "passwords"
PASSWORDS_KEPT = 4
POD_GONE_S = 86_400
UNNAMED_POD = ""
NATS_CREDS_FILE = "hive.creds"
# Below the home, where the hooks' *.env autoload never puts it into other processes.
CONTROLLER_ENV_FILE = "controller/credential.env"
SERVICE_TTL_S = 300
SERVICES = both_stores.SERVICES
NO_HOLDER = ""
CONTROLLER_HOLDER = "controller-"


class HiveError(Exception):
    pass


class NoMember(HiveError):
    pass


class StoreRefused(HiveError):
    """A refusal by the hive state store: its reply names what was refused, its message adds the store's own text."""

    def __init__(self, reply: str, detail: str) -> None:
        super().__init__(f"{reply} ({detail})")
        self.reply = reply


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


AGENT_TOKENS_KEPT = 8


def _agent_key(member_id: str, slug: str, name: str) -> str:
    """The credential store key of the one record holding an agent's newest token digests."""
    return f"agent.{member_id}.{_digest(json.dumps([slug, name]))}"


def _tokens(record: Any) -> list[str]:
    """The token digests an agent record holds."""
    return list(record["tokens"]) if record else []


def _with_token(current: Any, digest: object, slug: str, name: str, held: str) -> dict[str, Any]:
    """The agent record with held appended, keeping the newest AGENT_TOKENS_KEPT digests of the same ledger."""
    kept = _tokens(current) if current and current["ledger"] == digest else []
    return {"ledger": digest, "scope": [slug, name], "tokens": [*kept, held][-AGENT_TOKENS_KEPT:]}


def _without_token(current: dict[str, Any] | None, held: str) -> dict[str, Any] | None:
    """The agent record without held, or None once it holds no token."""
    remaining = [token for token in _tokens(current) if token != held]
    return {**current, "tokens": remaining} if current and remaining else None


def _store(client):
    return hive_state.credentials(client, PREFIX)


def _legacy(client, read):
    return lambda: read(client) if hive_state.on_redis(hive_state.CREDENTIALS) else None


def _legacy_member(member_id: str):
    def read(client) -> dict | None:
        stored = client.hgetall(f"{PREFIX}:member:{member_id}")
        if not stored:
            return None
        agents = {
            field.removeprefix("agent:"): json.loads(value)
            for field, value in stored.items()
            if field.startswith("agent:")
        }
        return {"name": stored.get("name", ""), "ledger": stored.get("ledger", ""), "agents": agents}

    return read


def _refusals() -> tuple[type[BaseException], ...]:
    missed = both_stores.failures() if hive_state.CREDENTIALS in both_stores.buckets() else ()
    return (*state.unavailable(), *state.refused(), *missed, redis_acl.Refused)


def _refused(exc: BaseException, what: str) -> StoreRefused:
    source = "Redis" if hive_state.on_redis(hive_state.CREDENTIALS) else "the hive state store"
    return StoreRefused(f"{source} refused {what}", str(exc))


def member(client: Any, member_id: str) -> dict[str, Any] | None:
    return _member(client, _store(client), member_id)


def _member(client: Any, store: StateStore, member_id: str) -> dict[str, Any] | None:
    return hive_state.read(store, f"member.{member_id}", _legacy(client, _legacy_member(member_id)))


def recorded_name(client: Any, member_id: str) -> str | None:
    """The name of a member the write authority still holds, None once it is ended there."""
    found = _member(client, both_stores.authority(_store(client)), member_id)
    return found["name"] if found else None


def members(client: Any) -> dict[str, dict[str, Any]]:
    return {member_id: found for member_id in hive_state.index(client) if (found := member(client, member_id))}


def mint(redis: object, name: str, redis_url: str, openbao_accessor: str = "") -> dict[str, str]:
    member_id = secrets.token_hex(8)
    password = secrets.token_urlsafe()
    ledger = secrets.token_urlsafe()
    digest = _digest(ledger)
    store = _store(redis)
    try:
        record: dict[str, object] = {"name": name, "ledger": digest, "agents": {}}
        if openbao_accessor:
            record[OPENBAO_ACCESSOR] = openbao_accessor
        hive_state.amend(store, f"member.{member_id}", lambda _: record)
        hive_state.amend(store, f"ledger.{digest}", lambda _: member_id)
        hive_state.amend(store, f"holder.{member_id}", lambda _: digest)
        hive_state.indexed(redis, member_id, True)
        _set_user(redis, member_id, password)
        redis_acl.save(redis)
    except _refusals() as exc:
        _forget(redis, member_id, digest)
        raise _refused(exc, "the new member") from exc
    return {
        "id": member_id,
        "name": name,
        "ledger_credential": ledger,
        "redis_url": _with_user(redis_url, f"hive-{member_id}", password),
    }


def member_of(redis, credential: str) -> str | None:
    try:
        return ledger_member(redis, credential)
    except state.unavailable() as exc:
        raise _refused(exc, "the member lookup") from exc


def refresh(redis: Any, credential: str, redis_url: str, pod: str = UNNAMED_POD) -> dict[str, str]:
    """A new Redis password for one pod of the hive this ledger credential belongs to; its other pods keep theirs."""
    password = secrets.token_urlsafe()
    held = both_stores.authority(_store(redis))
    try:
        member_id = _ledger_member(redis, held, credential)
        if member_id is None:
            raise HiveError("the ledger credential belongs to no hive member")
        hive_state.indexed(redis, member_id, True)
        _record_password(redis, member_id, pod, password)
        _set_user(redis, member_id, password)
        if _ledger_member(redis, held, credential) != member_id:
            hive_state.indexed(redis, member_id, False)
            redis_acl.end(redis, f"hive-{member_id}")
            raise HiveError("the ledger credential belongs to no hive member")
        redis_acl.save(redis)
    except _refusals() as exc:
        raise _refused(exc, "the refreshed member") from exc
    name = recorded_name(redis, member_id) or ""
    return {"id": member_id, "name": name, "redis_url": _with_user(redis_url, f"hive-{member_id}", password)}


def rename(redis: Any, member_id: str, name: str, made_as: str) -> None:
    """Changes the name of a member, keeping its login and the name its hive was made under; no member is made."""

    def write(record: dict[str, Any] | None) -> object:
        if record is None:
            return hive_state.KEEP
        return {**record, "name": name, "made_as": record.get("made_as") or made_as}

    legacy = _legacy(redis, _legacy_member(member_id))
    hive_state.amend(_store(redis), f"member.{member_id}", write, legacy)


def _live_pods(client: Any, member_id: str, now: float) -> set[str]:
    from scripts.hive import registry

    record = hive_state.read(both_stores.authority(hive_state.records(client, member_id)), member_id) or {}
    beats: dict[str, dict[str, Any]] = record.get("members", {})
    return {pod for pod, entry in beats.items() if now * 1000 - entry["heartbeat_at"] <= registry.LIVE_MS}


def _record_password(client: Any, member_id: str, pod: str, password: str) -> None:
    """Record the digest of pod's new password in the member record and forget pods unseen for POD_GONE_S.

    A hive with no such record yet keeps the password its Redis user has, as the unnamed pod's. The leading store must
    take the write; one that follows and is away never refuses the refresh, which is how a locked out pod recovers."""
    now = time.time()
    live = _live_pods(client, member_id, now)
    before = redis_acl.password_digests(client, f"hive-{member_id}")[:1]
    unnamed = {UNNAMED_POD: {"digest": digest, "seen": now} for digest in before}

    def change(record: dict[str, Any] | None) -> object:
        if record is None:
            return hive_state.KEEP
        stored: dict[str, dict[str, Any]] = record.get(PASSWORDS, unnamed)
        others = [(name, {**held, "seen": now} if name in live else held) for name, held in stored.items()]
        seen = [(name, held) for name, held in others if name != pod and now - held["seen"] <= POD_GONE_S]
        newest = sorted(seen, key=lambda item: item[1]["seen"], reverse=True)[: PASSWORDS_KEPT - 1]
        return {**record, PASSWORDS: {**dict(newest), pod: {"digest": _digest(password), "seen": now}}}

    store, key = _store(client), f"member.{member_id}"
    hive_state.amend(both_stores.authority(store), key, change, _legacy(client, _legacy_member(member_id)))
    if isinstance(store, both_stores.BothStores):
        with suppress(*both_stores.failures()):
            store.follow(key)


def _recorded_digests(client: Any, member_id: str) -> list[str]:
    record = hive_state.read(both_stores.authority(_store(client)), f"member.{member_id}") or {}
    passwords: dict[str, dict[str, Any]] = record.get(PASSWORDS, {})
    return [held["digest"] for held in passwords.values()]


def _set_user(client: Any, member_id: str, password: str) -> None:
    """Set the member's Redis user, again while another pod's refresh changes the recorded passwords meanwhile."""
    keys = write_stop.member_keys(client, _acl_keys(member_id, member_id in masters(client)))
    user, own = f"hive-{member_id}", _digest(password)
    applied, kept = None, _recorded_digests(client, member_id)
    while kept != applied:
        redis_acl.set_user(client, user, own, ACL_CATEGORIES, keys, ACL_PATTERNS, kept)
        applied, kept = kept, _recorded_digests(client, member_id)


def _acl_keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    return (f"%R~{ROOT}:*", *(f"~{pattern}" for pattern in writable_keys(member_id, master)))


def writable_keys(member_id: str, master: bool = False) -> tuple[str, ...]:
    """The key patterns a member may write, on Redis and as records on NATS."""
    own = f"{ROOT}:hive:{member_id}"
    granted = tuple(f"{family}:*" for family in MASTER_FAMILIES) if master else ()
    return (
        own,
        f"{own}:*",
        f"{ROOT}:swarm:state:hive-{member_id}:*",
        f"{ROOT}:swarm:state:scheduler-{member_id}:*",
        *(f"{ROOT}:{key}" for key in WORKER_KEYS),
        *(f"{ROOT}:{key}" for key in granted),
    )


def regrant(redis: Any) -> None:
    capable = masters(redis)
    for member_id in hive_state.index(redis):
        keys = write_stop.member_keys(redis, _acl_keys(member_id, member_id in capable))
        redis_acl.regrant(redis, f"hive-{member_id}", ACL_CATEGORIES, keys, ACL_PATTERNS)
    redis_acl.save(redis)


def masters(client: Any) -> frozenset[str]:
    """The member ids the hive endpoint last settled as master capable, read from the credential store."""
    return frozenset(hive_state.read(both_stores.authority(_store(client)), MASTERS) or ())


def _member_ids(environ: Mapping[str, str], name: str) -> tuple[str, ...] | None:
    listed = environ.get(name)
    if listed is None:
        return None
    named = tuple(sorted({member.strip() for member in listed.split(",") if member.strip()}))
    for member in named:
        if not MEMBER_ID.fullmatch(member):
            raise HiveError(f"{name} takes hive member ids, not {member!r}")
    return named


def listed_masters(environ: Mapping[str, str]) -> tuple[str, ...] | None:
    """The master capable member ids the deployment names, or None when it names no list at all."""
    return _member_ids(environ, MASTERS_ENV)


def state_admins(environ: Mapping[str, str]) -> frozenset[str]:
    """The member ids the deployment lets write every fleet state bucket on the bus, hive credentials included."""
    return frozenset(_member_ids(environ, STATE_ADMINS_ENV) or ())


def settle_masters(redis: Any, environ: Mapping[str, str]) -> None:
    """Store the deployment's master capable members when it names them, then regrant every member from the store."""
    named = listed_masters(environ)
    if named is not None:
        try:
            hive_state.amend(_store(redis), MASTERS, lambda _: list(named))
        except _refusals() as exc:
            raise _refused(exc, "the master capable members") from exc
    regrant(redis)


def _forget(redis, member_id: str, digest: str) -> None:
    store = _store(redis)
    try:
        hive_state.amend(store, f"ledger.{digest}", lambda _: None)
        hive_state.amend(store, f"holder.{member_id}", lambda _: None)
        hive_state.amend(store, f"member.{member_id}", lambda _: None)
        hive_state.indexed(redis, member_id, False)
        redis_acl.end(redis, f"hive-{member_id}")
    except _refusals():
        pass


def _with_user(url: str, user: str, password: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(parts._replace(netloc=f"{user}:{password}@{host}"))


def ledger_member(redis: Any, credential: str) -> str | None:
    return _ledger_member(redis, _store(redis), credential)


def _ledger_member(redis: Any, store: StateStore, credential: str) -> str | None:
    digest = _digest(credential)
    return hive_state.read(store, f"ledger.{digest}", _legacy(redis, lambda c: c.get(f"{PREFIX}:ledger:{digest}")))


def _mapped(redis: object, store: object, digest: str | None, member_id: str) -> bool:
    """True when the ledger credential with this digest belongs to member_id."""
    if digest is None:
        return False
    return (
        hive_state.read(store, f"ledger.{digest}", _legacy(redis, lambda c: c.get(f"{PREFIX}:ledger:{digest}")))
        == member_id
    )


def _backfill(redis: object, store: StateStore, member_id: str) -> str | None:
    """Write a member's holder record from its member record when its ledger credential still maps to it."""
    source = both_stores.authority(store)
    found: dict[str, Any] | None = _member(redis, source, member_id)
    digest: str | None = found["ledger"] if found else None
    if not _mapped(redis, source, digest, member_id):
        return None

    def held(_: object) -> str | None:
        return digest

    hive_state.amend(store, f"holder.{member_id}", held)
    return digest


def backfill_holders(redis: object) -> str:
    """Write the holder record of every indexed member that has none and whose ledger credential still maps to it."""
    store = _store(redis)
    written: list[str] = []
    indexed: list[str] = hive_state.index(redis)
    for member_id in indexed:
        held = hive_state.read(both_stores.authority(store), f"holder.{member_id}")
        if held is None and _backfill(redis, store, member_id):
            written.append(member_id)
    return f"wrote the holder record of {', '.join(written)}" if written else "wrote no holder record"


Rows = list[tuple[str, int]]


def _rows(store: RedisStateStore, match: str) -> Iterator[tuple[str, int, Any]]:
    """Every credential store field matching match, with its revision and decoded value, None for a tombstone."""
    for key, raw in store.redis.hscan_iter(store.watch_key, match=match, count=1000):
        entry = _entry(key, raw)
        yield key, entry.revision, json.loads(entry.value) if entry.value else None


def _lapsed(held: Any, now: float) -> bool:
    return not held or held.get("expires", float("inf")) <= now


def _sweep_services(store: Any, kept: str, now: float) -> None:
    """Delete the lapsed service records the service index lists and index kept, so records stop piling up."""
    held, removed = both_stores.authority(store), set[str]()
    for key in hive_state.read(held, SERVICES) or ():
        entry = held.get(key)
        if entry is None:
            removed.add(key)
            continue
        if key == kept or not _lapsed(json.loads(entry.value) if entry.value else None, now):
            continue
        try:
            store.delete(key, entry.revision)
        except StateConflict:
            continue
        removed.add(key)
    hive_state.amend(store, SERVICES, lambda current: sorted((set(current or ()) - removed) | {kept}))


def _indexed(store: RedisStateStore, present: set[str], apply: bool) -> int:
    """Add the present service records to the service index, so a later service credential issue sweeps them."""
    added = present - set(hive_state.read(store, SERVICES) or ())
    if apply and added:
        hive_state.amend(store, SERVICES, lambda current: sorted(set(current or ()) | present))
    return len(added)


def _removed(store: RedisStateStore, rows: Rows) -> int:
    """Delete each row at the revision it was read at; a row that changed since is kept."""
    removed = 0
    for key, revision in rows:
        try:
            store.delete(key, revision)
        except StateConflict:
            continue
        removed += 1
    return removed


def _stripped(current: Any) -> object:
    return {**current, "agents": {}} if current and current.get("agents") else hive_state.KEEP


@dataclasses.dataclass
class _Prune:
    members: list[str] = dataclasses.field(default_factory=list)
    entries: int = 0
    per_token: Rows = dataclasses.field(default_factory=list)
    foreign: Rows = dataclasses.field(default_factory=list)
    services: Rows = dataclasses.field(default_factory=list)
    live: Rows = dataclasses.field(default_factory=list)
    ledgers: list[str] = dataclasses.field(default_factory=list)


def _owner(redis: object, store: RedisStateStore, owners: dict[str, object], digest: str) -> object:
    if digest not in owners:
        owners[digest] = hive_state.read(
            store, f"ledger.{digest}", _legacy(redis, lambda c: c.get(f"{PREFIX}:ledger:{digest}"))
        )
    return owners[digest]


def _planned(redis: Any, store: RedisStateStore, now: float) -> _Prune:
    """What the prune removes: member agent maps, agent records no live ledger holds, expired service records."""
    plan = _Prune()
    owners: dict[str, object] = {}
    for key, revision, value in _rows(store, "*"):
        family, _, rest = key.partition(".")
        if family == "member" and value and value.get("agents"):
            plan.members.append(key)
            plan.entries += len(value["agents"])
        elif family == "agent" and not (value and "tokens" in value):
            plan.per_token.append((key, revision))
        elif family == "agent" and _owner(redis, store, owners, value["ledger"]) != rest.partition(".")[0]:
            plan.foreign.append((key, revision))
        elif family == "service":
            (plan.services if _lapsed(value, now) else plan.live).append((key, revision))
    legacy = f"{PREFIX}:ledger:"
    for name in redis.scan_iter(match=f"{legacy}*", count=1000):
        digest = name.removeprefix(legacy)
        if store.get(f"ledger.{digest}") is None:
            plan.ledgers.append(digest)
    return plan


def _materialized(redis: Any, store: RedisStateStore, digests: list[str]) -> int:
    """Write each legacy only ledger mapping into the store, never over a field written since."""
    written = 0
    for digest in digests:
        held = redis.get(f"{PREFIX}:ledger:{digest}")
        if held is None:
            continue
        try:
            store.create(f"ledger.{digest}", json.dumps(held).encode())
        except StateConflict:
            continue
        written += 1
    return written


def prune_credentials(redis: Any, apply: bool) -> str:
    """Counts, and with apply removes, the dead records of the Redis credential store; legacy keys stay."""
    store = _store(redis)
    if not isinstance(store, RedisStateStore):
        raise HiveError("prune-credentials runs only while the hive credentials are on Redis")
    start = redis.get(store.revision_key)
    plan = _planned(redis, store, time.time())
    planned = (len(plan.members), len(plan.per_token), len(plan.foreign), len(plan.services), len(plan.ledgers))
    done = planned
    if apply:
        for key in plan.members:
            hive_state.amend(store, key, _stripped)
        done = (
            len(plan.members),
            _removed(store, plan.per_token),
            _removed(store, plan.foreign),
            _removed(store, plan.services),
            _materialized(redis, store, plan.ledgers),
        )
    present = {key for key, _, _ in _rows(store, "service.*")} if apply else {key for key, _ in plan.live}
    indexed = _indexed(store, present, apply)
    verb = "" if apply else "would "
    return "\n".join(
        (
            f"{verb}strip the agents map of {done[0]} member records ({plan.entries} entries)",
            f"{verb}remove {done[1]} per-token agent records",
            f"{verb}remove {done[2]} agent records whose ledger credential maps to no member of theirs",
            f"{verb}remove {done[3]} expired service records",
            f"{verb}write {done[4]} ledger mappings held only in legacy keys",
            f"{verb}index {indexed} live service records",
            f"kept {sum(planned) - sum(done)} records that changed during the run",
            f"store revision {start} -> {redis.get(store.revision_key)}",
        )
    )


def _unheld(redis: object, store: StateStore, member_id: str) -> str | None:
    """The ledger digest for a member with no holder record: backfilled and logged until refusal is enforced."""
    if switch.holders_enforced(os.environ):
        return None
    digest = _backfill(redis, store, member_id)
    print(
        f"hive agent token: member {member_id} had no holder record, "
        f"{'wrote it from its member record' if digest else 'and none could be written'}; "
        f"{switch.HOLDERS_ENV}={switch.ENFORCE} refuses it",
        file=sys.stderr,
    )
    return digest


def issue_agent(redis: object, member_id: str, slug: str, name: str) -> str:
    """A hive agent token scoped to one ledger and agent, recorded on its own from the member's holder record."""
    store = _store(redis)
    source = both_stores.authority(store)
    digest = hive_state.read(source, f"holder.{member_id}")
    if digest is None:
        digest = _unheld(redis, store, member_id)
    if not _mapped(redis, source, digest, member_id):
        raise HiveError("Hive membership was revoked")
    token = f"hive.{member_id}.{secrets.token_urlsafe()}"
    held = _digest(token)
    key = _agent_key(member_id, slug, name)
    hive_state.amend(store, key, partial(_with_token, digest=digest, slug=slug, name=name, held=held))
    if not _mapped(redis, source, digest, member_id):
        hive_state.amend(store, key, partial(_without_token, held=held))
        raise HiveError("Hive membership was revoked")
    return token


def agent_member(redis: object, token: str, slug: str, name: str) -> str | None:
    member_id = token.removeprefix("hive.").partition(".")[0]
    store = _store(redis)
    scoped = hive_state.read(store, _agent_key(member_id, slug, name))
    if _digest(token) not in _tokens(scoped) or scoped["scope"] != [slug, name]:
        return None
    digest = scoped["ledger"]
    current = hive_state.read(store, f"ledger.{digest}", _legacy(redis, lambda c: c.get(f"{PREFIX}:ledger:{digest}")))
    return member_id if current == member_id else None


def issue_controller(redis: object, holder: str = NO_HOLDER) -> str:
    if holder:
        return issue_service(redis, f"{CONTROLLER_HOLDER}{holder}")
    credential = secrets.token_urlsafe()
    hive_state.amend(_store(redis), "controller", lambda _: _digest(credential))
    return credential


def issue_service(redis: Any, holder: str) -> str:
    credential = f"{holder}.{secrets.token_urlsafe()}"
    keep_service(redis, credential)
    _sweep_services(_store(redis), _service_key(holder), time.time())
    return credential


def _service_key(holder: str) -> str:
    return f"service.{_digest(holder)}"


def keep_service(redis, credential: str) -> None:
    held = {"digest": _digest(credential), "expires": time.time() + SERVICE_TTL_S}
    hive_state.amend(_store(redis), _service_key(credential.rpartition(".")[0]), lambda _: held)


def _expected(redis, holder: str, dot: str) -> str | None:
    if not dot:
        return hive_state.read(_store(redis), "controller", _legacy(redis, lambda c: c.get(f"{PREFIX}:controller")))
    legacy = _legacy(redis, lambda c: (held := c.get(f"{PREFIX}:controller:{holder}")) and {"digest": held})
    service = hive_state.read(_store(redis), _service_key(holder), legacy)
    return service["digest"] if service and service.get("expires", float("inf")) > time.time() else None


def controller(redis, credential: str) -> bool:
    if not credential:
        return False
    holder, dot, _ = credential.rpartition(".")
    expected = _expected(redis, holder, dot)
    return bool(expected) and hmac.compare_digest(expected, _digest(credential))


@contextmanager
def _revoking(member_id: str) -> Iterator[None]:
    try:
        yield
    except _refusals() as exc:
        raise HiveError(
            f"revoking {member_id} is incomplete and a Redis restart before it completes revives its Redis user; "
            f"run revoke again ({exc})"
        ) from exc


def _finished(store: StateStore, *keys: str) -> bool:
    """Bring these keys to NATS or raise when logins are written to both stores; True when NATS was behind."""
    return isinstance(store, both_stores.BothStores) and store.finish(*keys)


def revoke(redis: object, member_id: str, bao: openbao_kv.OpenBao | None = None) -> None:
    """End every credential of a member, the Redis ones before NATS is asked, so a NATS outage never keeps them."""
    store = _store(redis)
    held = both_stores.authority(store)
    found = _member(redis, held, member_id)
    if not found:
        with _revoking(member_id):
            if left := redis_acl.left(redis, f"hive-{member_id}"):
                redis_acl.end(redis)
            if _finished(store, f"member.{member_id}") or left:
                return
        raise NoMember(f"no hive member {member_id}")
    bus_revocations.begin(redis, member_id, found["name"])
    digest = found["ledger"]
    if accessor := _accessor(found):
        _revoke_token(bao, member_id, accessor)
    with _revoking(member_id):
        if accessor:
            hive_state.amend(held, f"member.{member_id}", _without_accessor)
        hive_state.amend(
            held, f"ledger.{digest}", lambda _: None, _legacy(redis, lambda c: c.get(f"{PREFIX}:ledger:{digest}"))
        )
        redis_acl.end(redis, f"hive-{member_id}")
        hive_state.indexed(redis, member_id, False)
        hive_state.amend(held, f"holder.{member_id}", lambda _: None)
        _finished(store, f"ledger.{digest}", f"holder.{member_id}")
        hive_state.amend(held, f"member.{member_id}", lambda _: None, _legacy(redis, _legacy_member(member_id)))
        _finished(store, f"member.{member_id}")


def user_left(redis: Any, member_id: str) -> str:
    """How a report of a revoked member goes on while its Redis user could not be dropped; empty once it is gone."""
    user = f"hive-{member_id}"
    if not redis_acl.left(redis, user):
        return ""
    return f" except its Redis user {user}: no Redis answered, and it may work until the hive endpoint reaches one"


def end_left(redis: Any) -> None:
    """Drop the Redis users of ended members that no Redis was there to drop before."""
    try:
        redis_acl.end(redis)
    except _refusals() as exc:
        print(f"the Redis users left of ended hives were not dropped: {exc}", file=sys.stderr, flush=True)


def strays(redis: Any, source: Any) -> list[str]:
    """The hive users on redis whose hive is not in the index source holds."""
    kept = {f"hive-{member_id}" for member_id in hive_state.index(source)}
    return sorted({user for user in map(str, redis.acl_users()) if user.startswith("hive-")} - kept)


def _accessor(record: dict[str, object]) -> str:
    """The OpenBao token accessor a member record keeps, or nothing for a member minted without one."""
    return str(record.get(OPENBAO_ACCESSOR) or "")


def _revoke_token(bao: openbao_kv.OpenBao | None, member_id: str, accessor: str) -> None:
    """End the OpenBao token a member holds, refusing without a client so no member is revoked with a live token."""
    if bao is None:
        raise HiveError(f"{member_id} holds an OpenBao token; set OPENBAO_URL and OPENBAO_TOKEN to revoke it")
    try:
        openbao_kv.revoke_accessor(bao, accessor)
    except openbao_kv.OpenBaoError as exc:
        raise HiveError(f"the OpenBao token of {member_id} was not revoked ({exc})") from None


def _without_accessor(current: dict[str, object] | None) -> object:
    """The member record without its OpenBao token accessor, so a retried revoke never ends the token twice."""
    if current is None:
        return hive_state.KEEP
    return {key: value for key, value in current.items() if key != OPENBAO_ACCESSOR}


def write_env(home: Path | str, url: str, grant: dict) -> Path:
    creds = Path(home) / NATS_CREDS_FILE
    if grant.get("nats_credentials"):
        grant = {**grant, "bus_credentials": str(write_private(creds, grant["nats_credentials"]))}
    elif (kept := kept_bus(home, grant["id"])) is not None:
        grant = {**grant, **kept}
    else:
        creds.unlink(missing_ok=True)
    return write_private(Path(home) / ENV_FILE, env_text(url, grant))


def kept_bus(home: Path | str, member_id: str) -> dict | None:
    from dotenv import dotenv_values

    creds, saved = Path(home) / NATS_CREDS_FILE, Path(home) / ENV_FILE
    if not creds.is_file():
        return None
    values = dotenv_values(saved, interpolate=False)
    if values.get("AGENTIHOOKS_HIVE_ID") != member_id:
        return None
    swarms = values.get("AGENTIHOOKS_BUS_SWARMS")
    return {
        "bus_credentials": str(creds),
        "bus_scoped": values.get("AGENTIHOOKS_BUS_SCOPED") == "1",
        "bus_swarms": swarms.split(",") if swarms else [],
    }


def env_text(url: str, grant: dict) -> str:
    bus = (
        f"AGENTIHOOKS_BUS_CREDENTIALS={grant['bus_credentials']}\nAGENTIHOOKS_BUS_BIND=1\n"
        if grant.get("bus_credentials")
        else ""
    )
    if grant.get("bus_url"):
        bus += f"AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={grant['bus_url']}\n"
    if grant.get("bus_scoped"):
        bus += "AGENTIHOOKS_BUS_SCOPED=1\n"
    if grant.get("bus_swarms"):
        bus += f"AGENTIHOOKS_BUS_SWARMS={','.join(grant['bus_swarms'])}\n"
    if "state_bus_buckets" in grant:
        bus += f"{state.BUS_BUCKETS_ENV}={grant['state_bus_buckets']}\n"
    if "hive_write_both" in grant:
        bus += f"{both_stores.BOTH_ENV}={grant['hive_write_both']}\n"
    if "hive_write_lead" in grant:
        bus += f"{both_stores.LEAD_ENV}={grant['hive_write_lead']}\n"
    name = f"{NAME_ENV}={grant['name']}\n" if grant.get("name") else ""
    return (
        f"AGENTIHOOKS_HIVE_ID={grant['id']}\n"
        f"{name}"
        f"AGENTIHOOKS_HIVE_URL={url}\n"
        f"AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL={grant['ledger_credential']}\n"
        f"AGENTIHOOKS_HIVE_REDIS_URL={grant['redis_url']}\n"
        f"{bus}"
    )


def write_controller_env(home: Path | str, credential: str) -> Path:
    return write_private(Path(home) / CONTROLLER_ENV_FILE, f"AGENTIHOOKS_CONTROLLER_CREDENTIAL={credential}\n")


def write_private(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    return path
