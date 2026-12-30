"""Signed NATS user credentials for hive members: minted by hive serve, revoked through an account JWT update."""

import asyncio
import json
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts import openbao_kv
from scripts.events import config, nkey, record_names, scope, state, subjects
from scripts.events.dead import DEAD_STREAM
from scripts.events.resource_names import legacy_stream_name
from scripts.hive import account_push, auth, both_stores, buckets, bus_revocations, nats_layout, stop_names
from scripts.hub import slots

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

SIGNER_ENV = "AGENTIHOOKS_NATS_SIGNER"
FILE_SCHEME = "file:"
HUB_PATH = "agentihooks/hub/"
TRUSTED_OPERATOR_ENV = "AGENTIHOOKS_NATS_TRUSTED_OPERATOR"
ACCOUNT_NAME = "SWARM"
MOVED = "moved_members"
LISTED_FIELDS = ("member_swarms", nats_layout.FIELD, MOVED)
REVOKED = bus_revocations.REVOKED
PUSHING = f"{auth.PREFIX}:nats-account-push"
FOR_GOOD = 253402300799
PUSH_TIMEOUT_S = 10
PUSH_LOCK_S = 120
UNSCOPED_RECORD = (
    "the hub signer record has no member_swarms field, so it scopes no member; it mints no unscoped bus credential"
)
UNLIMITED = {"subs": -1, "data": -1, "payload": -1}
# A render with no member, such as the grant grader's, names no one hive.
ANY_HIVE = "*"
ACCOUNT_LIMITS = {
    **UNLIMITED,
    "imports": -1,
    "exports": -1,
    "wildcards": True,
    "conn": -1,
    "leaf": -1,
    "mem_storage": -1,
    "disk_storage": -1,
    "streams": -1,
    "consumer": -1,
}
STORES = ("mem_storage", "disk_storage", "streams", "consumer")
LISTED_LIMITS = {name: limit for name, limit in ACCOUNT_LIMITS.items() if name not in STORES}
MEMBER_PUBLISH = (
    "swarm.*.execution.>",
    "dead.*",
    "dead.*.*",
    "$JS.API.INFO",
    f"$JS.API.STREAM.MSG.GET.{DEAD_STREAM}",
    "$JS.API.STREAM.MSG.GET.AGENTIHOOKS_DEAD",
    "$JS.API.STREAM.INFO.AGENTIHOOKS-EVENTS",
    "$JS.API.STREAM.INFO.AGENTIHOOKS_EVENTS",
    "$JS.API.STREAM.INFO.AGENTIHOOKS-DEAD",
    "$JS.API.STREAM.INFO.AGENTIHOOKS_DEAD",
    "$JS.API.CONSUMER.INFO.>",
    "$JS.API.CONSUMER.MSG.NEXT.>",
    "$JS.ACK.>",
    *(f"$KV.{bucket}.>" for bucket in buckets.NAMES),
    *(f"$JS.API.STREAM.INFO.KV_{bucket}" for bucket in buckets.NAMES),
    *(f"$JS.API.STREAM.MSG.GET.KV_{bucket}" for bucket in buckets.NAMES),
)
MEMBER_DENY = (
    *(f"{subjects.PREFIX}.*.{family}execution.stop{tail}" for family in ("", "events.") for tail in ("", ".>")),
    f"{subjects.PREFIX}.*.{stop_names.FAMILY}.>",
    *(f"{subjects.PREFIX}.*.{family}execution.exited" for family in ("", "events.")),
)
HUB_REQUESTS = (subjects.SLOTS, subjects.EXITS, subjects.GRANTS)
MEMBER_SUB_DENY = (f"{subjects.PREFIX}.*.{stop_names.FAMILY}.>",)
SCHEDULER_BUCKET = "scheduler"
SCHEDULER_STREAM_VERBS = ("INFO", "MSG.GET")
HIVE_RECORDS = "hives"
HIVE_CREDENTIALS = "hive-credentials"
FLEET_READ_VERBS = ("STREAM.INFO", "STREAM.MSG.GET", "CONSUMER.CREATE")
MEMBER_FLEET_BUCKETS = tuple(bucket for bucket in state.FLEET_BUCKETS if bucket != HIVE_CREDENTIALS)
CONTROLLER_FLEET_BUCKETS = state.FLEET_BUCKETS
HIVE_JOIN_BUCKETS = (HIVE_RECORDS, HIVE_CREDENTIALS)
HIVE_JOIN_VERBS = ("STREAM.INFO", "STREAM.MSG.GET", "STREAM.PURGE", "CONSUMER.CREATE")
HIVE_JOIN_LABEL = ":hive-join"
BELLS = f"{record_names.BELL}*"
CONTROLLER_BUCKETS = (
    *buckets.NAMES,
    *slots.BUCKETS,
    *CONTROLLER_FLEET_BUCKETS,
    SCHEDULER_BUCKET,
    "hub-versions",
    "hub-leases",
    "hub-hive-loss",
    "hub-master-grants",
    "hub-timers",
    "hub-github",
    "hub-reconciler",
    "hub-outages",
    "inbox",
    "inbox-wake",
)
HUB_READERS = (
    "hub-claim-lives",
    "hub-handoff-ranking",
    "hub-hive-loss",
    "hub-inbox-wake",
    "hub-inbox-wake-expiry",
    "hub-launch-checks",
    "hub-lifecycle",
    "hub-master-grants",
    "hub-outages",
    "hub-preemption",
    "hub-pulls",
    "hub-readiness",
    "hub-reconciler",
    "hub-record-sweep",
    "hub-reply-wait-ends",
    "hub-task-wait-ends",
    "hub-timers",
    "hub-wait-ends-checks",
    "hub-wait-ends-closed",
    "hub-wait-ends-dequeued",
    "hub-wait-ends-merged",
)
CONTROLLER_LOGINS = (
    f"{auth.PREFIX}:controller",
    f"{auth.PREFIX}:controller:*",
    f"{auth.PREFIX}:state:credentials:*",
)
LAB_SWEEP = (
    f"$JS.API.DIRECT.GET.KV_{record_names.LAB_BUCKET}",
    record_names.confirms(record_names.LAB_BUCKET),
    f"$KV.{record_names.LAB_BUCKET}.{record_names.PARTS}.>",
    f"$KV.{record_names.LAB_BUCKET}.{record_names.CHECKS}.*",
)
# Queue stream names hash the swarm and lane into one token, so stream level API grants take any stream name.
CONTROLLER_PUBLISH = (
    "$KV.swarm-records.k.swarm.seat-priority.>",
    "$KV.swarm-records.p.swarm.seat-priority.>",
    f"{subjects.PREFIX}.>",
    f"legacy.{subjects.PREFIX}.>",
    "dead.>",
    "agentihooks.queue.>",
    "$JS.API.INFO",
    "$JS.API.STREAM.LIST",
    "$JS.API.STREAM.CREATE.*",
    "$JS.API.STREAM.UPDATE.*",
    "$JS.API.STREAM.INFO.*",
    "$JS.API.STREAM.MSG.GET.*",
    "$JS.API.STREAM.MSG.DELETE.*",
    "$JS.API.STREAM.PEER.EVACUATE.*",
    f"$JS.API.STREAM.LEADER.STEPDOWN.KV_{record_names.BUCKET}",
    f"$JS.API.STREAM.LEADER.STEPDOWN.KV_{record_names.LOGIN_BUCKET}",
    *(f"$JS.API.STREAM.PURGE.KV_{bucket}" for bucket in CONTROLLER_BUCKETS),
    "$JS.API.CONSUMER.CREATE.>",
    "$JS.API.CONSUMER.DURABLE.CREATE.>",
    "$JS.API.CONSUMER.INFO.>",
    "$JS.API.CONSUMER.MSG.NEXT.>",
    *(f"$JS.API.CONSUMER.DELETE.*.{reader}" for reader in HUB_READERS),
    "$JS.ACK.>",
    *(f"$KV.{bucket}.>" for bucket in CONTROLLER_BUCKETS),
    *record_names.service_publish(CONTROLLER_LOGINS),
    *LAB_SWEEP,
    "_INBOX.>",
    "_R_.>",
)


@dataclass(frozen=True)
class Signer:
    operator: nkey.KeyPair
    account: nkey.KeyPair
    system_credentials: str = field(repr=False)
    url: str
    trusted_operator: str
    member_swarms: Mapping[str, tuple[str, ...]] | None = None
    accounts: tuple[nats_layout.Account, ...] | None = None
    moved: frozenset[str] = frozenset()


def member_swarms(value) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, dict) or any(not isinstance(swarms, (list, tuple)) for swarms in value.values()):
        raise auth.HiveError("member_swarms must map member ids to lists of swarm names")
    try:
        for swarms in value.values():
            for swarm in swarms:
                subjects.subject(swarm, "execution")
    except ValueError as exc:
        raise auth.HiveError(f"member_swarms contains an invalid swarm name ({exc})") from None
    return {member: tuple(swarms) for member, swarms in value.items()}


def moved_members(value: Any) -> frozenset[str]:
    listed = nats_layout.items(value)
    if listed is None or not all(isinstance(member, str) and member for member in listed):
        raise auth.HiveError(f"{MOVED} must be a list of member ids")
    return frozenset(listed)


def swarm_publish(swarm: str) -> list[str]:
    """A member's grants on one swarm's streams. Of a stream under its old name it may only learn that there is none,
    which it asks before it binds the new one."""
    resources = (
        "EVENTS",
        "DEAD",
        *(f"QUEUE_{lane}" for lane in scope.LANES),
        *(f"STATE_{bucket}" for bucket in buckets.NAMES),
    )
    streams = [subjects.stream_name(swarm, resource) for resource in resources]
    return [
        f"{subjects.PREFIX}.{swarm}.>",
        *(
            subject
            for stream in streams
            for subject in (
                f"$JS.API.STREAM.INFO.{stream}",
                f"$JS.API.STREAM.MSG.GET.{stream}",
                f"$JS.API.CONSUMER.INFO.{stream}.*",
                f"$JS.API.CONSUMER.MSG.NEXT.{stream}.*",
                f"$JS.ACK.{stream}.>",
            )
        ),
        *(f"$JS.API.STREAM.INFO.{legacy_stream_name(swarm, resource)}" for resource in resources),
    ]


def stop_publish(swarm: str, member: str) -> list[str]:
    """The stop stream grants of one member in one swarm: stream info and its own stop consumer only."""
    stream, consumer = stop_names.stream(swarm), stop_names.consumer(swarm, member)
    return [
        f"$JS.API.STREAM.INFO.{stream}",
        f"$JS.API.CONSUMER.INFO.{stream}.{consumer}",
        f"$JS.API.CONSUMER.MSG.NEXT.{stream}.{consumer}",
        f"$JS.ACK.{stream}.{consumer}.>",
    ]


def scheduler_publish(member: str, swarms: tuple[str, ...] | None) -> list[str]:
    bucket = f"{SCHEDULER_BUCKET}-{member}"
    if swarms is None:
        return [f"$KV.{bucket}.>", *(f"$JS.API.STREAM.{verb}.KV_{bucket}" for verb in SCHEDULER_STREAM_VERBS)]
    return [
        *(
            f"$JS.API.STREAM.{verb}.{subjects.stream_name(swarm, f'STATE_{bucket}')}"
            for swarm in swarms
            for verb in SCHEDULER_STREAM_VERBS
        ),
        *(f"$JS.API.STREAM.INFO.{legacy_stream_name(swarm, f'STATE_{bucket}')}" for swarm in swarms),
    ]


def from_environ(environ: Mapping[str, str]) -> Signer | None:
    path = environ.get(SIGNER_ENV)
    if not path:
        return None
    if path.startswith(FILE_SCHEME):
        return _from_file(path.removeprefix(FILE_SCHEME), environ)
    hub, _, name = path.partition(HUB_PATH)
    if hub or "%" in name or any(part in ("", ".", "..") for part in name.split("/")):
        raise auth.HiveError(
            f"the NATS signer record {path} holds the system account credential, "
            f"so it must live under the OpenBao path {HUB_PATH} that only the hub role reads"
        )
    trusted = _trusted(environ)
    bao = openbao_kv.from_env(environ)
    if bao is None:
        raise auth.HiveError(
            f"{SIGNER_ENV} names an OpenBao record, so {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must be set"
        )
    try:
        record, _ = openbao_kv.read(bao, path)
        return signer_of(record, trusted)
    except (openbao_kv.OpenBaoError, KeyError, nkey.NkeyError) as exc:
        raise auth.HiveError(f"the NATS signer record {path} cannot be used ({exc})") from None


def _trusted(environ: Mapping[str, str]) -> str:
    trusted = environ.get(TRUSTED_OPERATOR_ENV)
    if not trusted:
        raise auth.HiveError(
            f"{SIGNER_ENV} is set, so {TRUSTED_OPERATOR_ENV} must name the operator public key the NATS server trusts"
        )
    return trusted


def signer_of(record: Mapping[str, Any], trusted: str) -> Signer:
    """The signer a hub record holds, with the accounts and the moved members it lists."""
    return Signer(
        nkey.from_seed(record["operator_seed"]),
        nkey.from_seed(record["account_seed"]),
        record["system_credentials"],
        record["url"],
        trusted,
        member_swarms(record["member_swarms"]) if "member_swarms" in record else None,
        nats_layout.parse(record[nats_layout.FIELD]) if nats_layout.FIELD in record else None,
        moved_members(record[MOVED]) if MOVED in record else frozenset(),
    )


def _from_file(path: str, environ: Mapping[str, str]) -> Signer:
    trusted = _trusted(environ)
    try:
        record = {found.name: found.read_text() for found in Path(path).iterdir() if found.is_file()}
        listed = {name: json.loads(record[name]) for name in LISTED_FIELDS if name in record}
        return signer_of({**record, **listed}, trusted)
    except (OSError, ValueError, KeyError, TypeError, nkey.NkeyError) as exc:
        raise auth.HiveError(f"the NATS signer file {path} cannot be used ({exc})") from None


def user_claims() -> dict[str, Any]:
    return {"type": "user", "version": 2, "pub": {}, "sub": {}, **UNLIMITED}


def fleet_read(bucket: str) -> list[str]:
    return [f"$JS.API.{verb}.KV_{bucket}" for verb in FLEET_READ_VERBS]


def fleet_publish(member: str, master: bool = False, state_admin: bool = False) -> list[str]:
    """A member's root KV grants: read the fleet state, write its own hive record, and more for masters and admins."""
    readable = (*MEMBER_FLEET_BUCKETS, HIVE_CREDENTIALS) if state_admin else MEMBER_FLEET_BUCKETS
    writable = readable if master or state_admin else ()
    granted = [subject for bucket in readable for subject in fleet_read(bucket)]
    granted += [f"$KV.{bucket}.>" for bucket in writable]
    return granted if HIVE_RECORDS in writable else [*granted, f"$KV.{HIVE_RECORDS}.{member}"]


def _record_reads(bucket: str) -> list[str]:
    """A login's reads of one record bucket. The direct get shows nothing the others do not, and spares the server the
    consumer that a login without it lists records through."""
    return [
        *(f"$JS.API.{verb}.KV_{bucket}" for verb in (*FLEET_READ_VERBS, "DIRECT.GET")),
        record_names.confirms(bucket),
    ]


def every_record() -> list[str]:
    """Read and write every record of the swarm's keys, the gate and the login keys included."""
    buckets_held = (record_names.BUCKET, record_names.LOGIN_BUCKET)
    return [subject for bucket in buckets_held for subject in (*_record_reads(bucket), f"$KV.{bucket}.>")]


def swarm_record_publish(member: str, master: bool = False, state_admin: bool = False) -> list[str]:
    """A member's grants on the swarm's records: read them all but the login keys, write the ones a member may write,
    and read and write every one for a state admin."""
    if state_admin:
        return [*every_record(), BELLS]
    patterns = auth.writable_keys(member, master)
    granted = [subject for pattern in patterns for subject in record_names.covering(pattern)]
    checks = f"$KV.{record_names.BUCKET}.{record_names.CHECKS}.*"
    return [*_record_reads(record_names.BUCKET), *granted, checks, BELLS]


def member_claims(
    user: str,
    swarms: tuple[str, ...] | None = None,
    member: str = ANY_HIVE,
    master: bool = False,
    state_admin: bool = False,
) -> dict[str, Any]:
    base: dict[str, Any] = user_claims()
    named = member != ANY_HIVE
    shared = named and (swarms is None or bool(swarms))
    own = scheduler_publish(member, swarms) if named else []
    if shared:
        own += fleet_publish(member, master, state_admin) + swarm_record_publish(member, master, state_admin)
    bells = [BELLS] if shared else []
    if swarms is None:
        return {
            **base,
            "pub": {
                "allow": [*MEMBER_PUBLISH, *(f"{root}.*.{member}" for root in HUB_REQUESTS), *own],
                "deny": list(MEMBER_DENY),
            },
            "sub": {"allow": [f"{subjects.inbox(user)}.>", *bells]},
        }
    publish = [
        subject
        for swarm in swarms
        for subject in (
            *swarm_publish(swarm),
            subjects.slot_request(swarm, member),
            subjects.exit_report(swarm, member),
            subjects.grant_request(swarm, member),
        )
    ]
    publish += own
    publish += [subject for swarm in swarms for subject in stop_publish(swarm, member)]
    return {
        **base,
        "pub": {"allow": publish, "deny": list(MEMBER_DENY)} if publish else {"deny": [">"]},
        "sub": {
            "allow": [*(f"{subjects.PREFIX}.{swarm}.>" for swarm in swarms), f"{subjects.inbox(user)}.>", *bells],
            "deny": list(MEMBER_SUB_DENY),
        },
    }


def granted_swarms(claims: Mapping[str, Mapping[str, list[str]]]) -> frozenset[str] | None:
    """The swarms a member grant is scoped to, read back from its claims; None for a grant that names no scope."""
    sub = claims.get("sub", {})
    if "deny" not in sub:
        return None
    prefix = f"{subjects.PREFIX}."
    return frozenset(
        allowed.removeprefix(prefix).removesuffix(".>")
        for allowed in sub.get("allow", [])
        if allowed.startswith(prefix) and allowed.endswith(".>")
    )


def controller_claims() -> dict:
    return {
        **user_claims(),
        "pub": {"allow": list(CONTROLLER_PUBLISH)},
        "sub": {"allow": ["_INBOX.>", "swarm.*.slots", *(f"{root}.*.*" for root in HUB_REQUESTS), BELLS]},
    }


def hive_join_claims(user: str) -> dict[str, Any]:
    """The hive endpoint's own grant: the hive records and credentials root KV buckets, which it may chunk and purge, and
    every record of the swarm's keys."""
    base: dict[str, Any] = user_claims()
    return {
        **base,
        "pub": {
            "allow": [
                "$JS.API.INFO",
                *(f"$JS.API.{verb}.KV_{bucket}" for bucket in HIVE_JOIN_BUCKETS for verb in HIVE_JOIN_VERBS),
                *(f"$KV.{bucket}.>" for bucket in HIVE_JOIN_BUCKETS),
                *every_record(),
            ]
        },
        "sub": {"allow": [f"{subjects.inbox(user)}.>"]},
    }


def hive_join_env(signer: Signer) -> dict[str, str]:
    """The bus settings the hive endpoint opens its listed hive buckets with, signed for itself by its own signer."""
    user = nkey.derive(signer.account, nkey.USER, HIVE_JOIN_LABEL)
    jwt = nkey.encode_jwt(signer.account, user.public, "hive-join", hive_join_claims(user.public))
    return {
        config.BACKEND_ENV: "nats",
        config.URL_ENV: signer.url,
        config.BIND_ENV: "1",
        config.CREDENTIALS_ENV: nkey.creds(jwt, user.seed),
    }


def member_user(signer: Signer, member_id: str) -> nkey.KeyPair:
    return nkey.derive(signer.account, nkey.USER, member_id)


def require_listed(signer: Signer, member_id: str) -> tuple[str, ...]:
    if signer.member_swarms is None:
        raise auth.HiveError(UNSCOPED_RECORD)
    if member_id not in signer.member_swarms:
        raise auth.HiveError(
            f"the hub record lists no member swarms for hive member {member_id}; it mints no unscoped bus credential"
        )
    return tuple(signer.member_swarms[member_id])


@dataclass(frozen=True)
class Login:
    """A member's login: the account that signs it, its user and what it may do."""

    account: nkey.KeyPair
    user: nkey.KeyPair
    claims: dict[str, Any]


def member_login(signer: Signer, member_id: str, master: bool = False, state_admin: bool = False) -> Login:
    """The login of a listed member: in the members account once it is moved there, else in the swarm account, where a
    state admin stays."""
    swarms = require_listed(signer, member_id)
    listed = nats_layout.members(signer.accounts)
    moves = listed is not None and member_id in signer.moved and not state_admin
    account = listed.pair(signer.account) if listed and moves else signer.account
    user = nkey.derive(account, nkey.USER, member_id)
    claims = member_claims(user.public, swarms, member=member_id, master=master, state_admin=state_admin)
    return Login(account, user, nats_layout.moved_claims(claims, listed) if listed and moves else claims)


def mint(signer: Signer, member_id: str, master: bool = False, state_admin: bool = False) -> str:
    login = member_login(signer, member_id, master, state_admin)
    jwt = nkey.encode_jwt(login.account, login.user.public, f"hive-{member_id}", login.claims)
    return nkey.creds(jwt, login.user.seed)


def account_jwt(
    operator: nkey.KeyPair,
    account: nkey.KeyPair,
    revocations: Mapping[str, int],
    accounts: Sequence[nats_layout.Account] = (),
) -> str:
    """The swarm account's JWT, with what it offers the listed accounts."""
    claims = {"type": "account", "version": 2, "limits": ACCOUNT_LIMITS, "default_permissions": {"pub": {}, "sub": {}}}
    if accounts:
        claims["exports"] = nats_layout.exports(accounts)
    if revocations:
        claims["revocations"] = dict(revocations)
    return nkey.encode_jwt(operator, account.public, ACCOUNT_NAME, claims)


def account_jwts(
    operator: nkey.KeyPair,
    account: nkey.KeyPair,
    revocations: Mapping[str, int],
    accounts: Sequence[nats_layout.Account] | None,
) -> dict[str, str]:
    """The JWT of every account by its public key, the swarm account's first: a server lets another account in only once
    it holds what the swarm account offers."""
    listed = tuple(accounts or ())
    signed = {account.public: account_jwt(operator, account, revocations, listed)}
    for one in listed:
        claims: dict[str, Any] = {
            "type": "account",
            "version": 2,
            "limits": LISTED_LIMITS,
            "default_permissions": {"pub": {}, "sub": {}},
            "imports": one.imports(account.public),
        }
        if revocations:
            claims["revocations"] = dict(revocations)
        public = one.pair(account).public
        signed[public] = nkey.encode_jwt(operator, public, one.name, claims)
    return signed


def push(signer: Signer, jwt: str) -> list[str]:
    """Send one account update and return the names of the NATS servers once every one confirmed it."""
    return asyncio.run(account_push.send(signer.url, signer.system_credentials, jwt, PUSH_TIMEOUT_S))


def push_all(signer: Signer, jwts: Iterable[str]) -> list[list[str]]:
    """Send account updates in their order, each one confirmed by every server before the next is sent."""
    return [push(signer, jwt) for jwt in jwts]


def revoked(redis: "StoreClient") -> dict[str, int]:
    return {key: int(value) for key, value in redis.hgetall(REVOKED).items()}


def revoke(redis: "StoreClient", signer: Signer, member_id: str) -> str:
    """Revoke a member's bus user, for good unless its id is used again, so no later refresh outlives it: a revocation
    ends every credential issued up to its time, and FOR_GOOD is the last second of the year 9999.

    One push at a time: a push carries every revocation read before it, and an older one landing last would drop some."""
    with redis.lock(PUSHING, timeout=PUSH_LOCK_S, blocking_timeout=PUSH_LOCK_S):
        since = int(time.time()) if bus_revocations.reused(member_id) else FOR_GOOD
        _end(redis, signer, member_users(signer, member_id), since)
    return f"revoked the NATS credential of {member_id}"


def member_users(signer: Signer, member_id: str) -> list[str]:
    """The public key of a member's login in each account the hub may sign it into."""
    listed = nats_layout.members(signer.accounts)
    found = [member_user(signer, member_id).public]
    return [*found, nkey.derive(listed.pair(signer.account), nkey.USER, member_id).public] if listed else found


def _end(redis: "StoreClient", signer: Signer, users: Iterable[str], since: int) -> None:
    """Record that every credential of these users signed up to since is over, and push the accounts that say so."""
    for user in users:
        redis.hset(REVOKED, user, since)
    push_accounts(redis, signer)


def push_accounts(redis: "StoreClient", signer: Signer) -> dict[str, list[str]]:
    """Push every account with every revocation and return which servers confirmed each. The caller holds the PUSHING
    lock."""
    signed = [*account_jwts(signer.operator, signer.account, revoked(redis), signer.accounts).values()]
    issuer = nkey.claims(signed[0])["iss"]
    if issuer != signer.trusted_operator:
        raise auth.HiveError(
            f"refusing to push an account update issued by {issuer}, "
            f"which is not the trusted operator {signer.trusted_operator}"
        )
    names = [ACCOUNT_NAME, *(one.name for one in signer.accounts or ())]
    return dict(zip(names, push_all(signer, signed)))


def push_listed(redis: "StoreClient", signer: Signer | None) -> str:
    """Hand the servers every account the signer record lists, for a new one or a server that holds an old one."""
    if signer is None:
        raise auth.HiveError(f"{SIGNER_ENV} names no signer here")
    if not signer.accounts:
        return "the hub signer record lists no NATS accounts, so nothing was pushed"
    with redis.lock(PUSHING, timeout=PUSH_LOCK_S, blocking_timeout=PUSH_LOCK_S):
        confirmed = push_accounts(redis, signer)
    return "\n".join(f"{name}: confirmed by {', '.join(servers)}" for name, servers in confirmed.items())


def end_logins(redis: "StoreClient", signer: Signer | None, member_id: str, until: int) -> str:
    """End every bus login of a member signed up to until, a unix time, and leave the member and every later login alone.
    The same time may be sent again, to finish a push some server missed."""
    if signer is None:
        raise auth.HiveError(f"{SIGNER_ENV} names no signer here")
    if until > time.time():
        raise auth.HiveError(f"{until} is in the future, so it would end logins that are not signed yet")
    if not bus_revocations.reused(member_id) and auth.recorded_name(redis, member_id) is None:
        raise auth.NoMember(f"no hive member {member_id}")
    with redis.lock(PUSHING, timeout=PUSH_LOCK_S, blocking_timeout=PUSH_LOCK_S):
        held = revoked(redis).get(member_user(signer, member_id).public, 0)
        if until < held:
            raise auth.HiveError(f"the logins of {member_id} signed up to {held} are ended already, later than {until}")
        _end(redis, signer, [member_user(signer, member_id).public], until)
    return f"ended the NATS logins of {member_id} signed up to {until}"


def _confirmed(redis: "StoreClient", signer: Signer | None, member_id: str) -> str:
    if signer is None:
        raise auth.HiveError(f"{SIGNER_ENV} names no signer here")
    done = revoke(redis, signer, member_id)
    bus_revocations.confirm(redis, member_id)
    return done


def retire(
    redis: "StoreClient", signer: Signer | None, member_id: str, end: Callable[[], None]
) -> tuple[list[str], bool]:
    """End a member on the bus and then with end(), trying both, and raise unless both are confirmed.

    Returns what NATS confirmed and whether end() still found the member; one it never knew raises NoMember."""
    name = auth.recorded_name(redis, member_id)
    if name is None:
        name = bus_revocations.name_of(redis, member_id)
    done: list[str] = []
    problems: list[str] = []
    for each in bus_revocations.begin(redis, member_id, name, signer is not None):
        try:
            done.append(_confirmed(redis, signer, each))
        except (auth.HiveError, *state.unavailable(), *both_stores.failures()) as error:
            problems.append(
                f"the NATS credential of {each} may still work ({str(error) or type(error).__name__}); "
                f"agentihooks hive revoke {each} ends it"
            )
    found = True
    try:
        end()
    except auth.NoMember:
        if not (done or problems):
            raise
        found = False
    except auth.HiveError as refused:
        problems.append(str(refused))
        found = False
    if problems:
        ended = [f"the member {member_id} is revoked"] if found else []
        raise auth.HiveError("; ".join([*problems, *ended]))
    return done, found
