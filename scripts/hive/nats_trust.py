"""Operator mode trust for the swarm NATS: keys kept once in the hub signer record, service users signed from a list."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from scripts import openbao_kv
from scripts.events import nkey
from scripts.events.config import CREDENTIALS_FIELD
from scripts.hive import auth, nats_grant, nats_layout

if TYPE_CHECKING:
    from redis import Redis

SIGNER_PATH = f"{nats_grant.HUB_PATH}nats-signer"
SYSTEM_ACCOUNT_NAME = "SYS"
SYSTEM_USER = "system"
SYSTEM_LIMITS = {"subs": -1, "data": -1, "payload": -1, "imports": -1, "exports": -1, "conn": -1, "leaf": -1}
DIRECTIONS = {"publish": "pub", "subscribe": "sub"}
RULES = ("allow", "deny")


@dataclass(frozen=True)
class Layout:
    """accounts is None for a users file that lists none; moved names the users whose old login ends."""

    accounts: tuple[nats_layout.Account, ...] | None = None
    moved: tuple[str, ...] = ()


def load_users(path: Path | str) -> list[dict]:
    listed = (yaml.safe_load(Path(path).read_text()) or {}).get("users")
    if not isinstance(listed, list) or not listed:
        raise auth.HiveError(f"{path} must list the service users under users")
    for entry in listed:
        if not isinstance(entry, dict) or not entry.get("user") or not entry.get("openbao"):
            raise auth.HiveError(
                f"every user in {path} needs a user name and the openbao record its credential goes to"
            )
    return listed


def load_retired(path: Path | str) -> list[dict]:
    listed = (yaml.safe_load(Path(path).read_text()) or {}).get("retired") or []
    if not isinstance(listed, list) or any(
        not isinstance(entry, dict) or not entry.get("user") or not entry.get("openbao") for entry in listed
    ):
        raise auth.HiveError(f"every retired user in {path} needs a user name and the openbao record to delete")
    signed = {entry["user"] for entry in load_users(path)} & {entry["user"] for entry in listed}
    if signed:
        raise auth.HiveError(f"{path} lists {', '.join(sorted(signed))} under both users and retired")
    return listed


def load_layout(path: Path | str) -> "Layout":
    """The accounts beside the swarm account and the users that moved into one, as the users file lists them."""
    held: dict[str, Any] = yaml.safe_load(Path(path).read_text()) or {}
    accounts = nats_layout.parse(held["accounts"]) if "accounts" in held else None
    named = {one.name for one in accounts or ()}
    placed = {entry["user"]: entry["account"] for entry in load_users(path) if "account" in entry}
    if unknown := sorted({str(name) for name in placed.values()} - named):
        raise auth.HiveError(f"{path} puts users in {', '.join(unknown)}, which it does not list under accounts")
    moved: Any = held.get("moved") or []
    if not isinstance(moved, list) or (left := [name for name in moved if name not in placed]):
        raise auth.HiveError(f"moved in {path} must list users that have an account ({left if moved else moved!r})")
    return Layout(accounts, tuple(moved))


def _subjects(rules) -> dict:
    if not isinstance(rules, dict):
        rules = {"allow": rules}
    return {rule: list(rules[rule]) for rule in RULES if rules.get(rule)}


def service_claims(entry: Mapping) -> dict:
    permissions = entry.get("permissions") or {}
    claims = nats_grant.user_claims()
    for direction, key in DIRECTIONS.items():
        if direction in permissions:
            claims[key] = _subjects(permissions[direction])
    return claims


def service_user(account: nkey.KeyPair, name: str) -> nkey.KeyPair:
    return nkey.derive(account, nkey.USER, f"service-{name}")


def service_creds(
    swarm: nkey.KeyPair, entry: Mapping[str, Any], accounts: Sequence[nats_layout.Account] | None = None
) -> str:
    """The user's login, signed by the account it names, else by the swarm account."""
    listed = next((one for one in accounts or () if one.name == entry.get("account")), None)
    account = listed.pair(swarm) if listed else swarm
    claims = service_claims(entry)
    if listed:
        claims["tags"] = listed.tags()
    user = service_user(account, entry["user"])
    return nkey.creds(nkey.encode_jwt(account, user.public, entry["user"], claims), user.seed)


def _keys(bao: openbao_kv.OpenBao, url: str) -> dict[str, nkey.KeyPair]:
    record, _ = openbao_kv.read(bao, SIGNER_PATH)
    if not record:
        keys = {
            "operator": nkey.create(nkey.OPERATOR),
            "system": nkey.create(nkey.ACCOUNT),
            "account": nkey.create(nkey.ACCOUNT),
        }
        system_user = nkey.derive(keys["system"], nkey.USER, SYSTEM_USER)
        system_jwt = nkey.encode_jwt(keys["system"], system_user.public, SYSTEM_USER, nats_grant.user_claims())
        created = {
            **{f"{name}_seed": pair.seed for name, pair in keys.items()},
            "system_credentials": nkey.creds(system_jwt, system_user.seed),
            "url": url,
        }
        if openbao_kv.create(bao, SIGNER_PATH, created):
            return keys
        record, _ = openbao_kv.read(bao, SIGNER_PATH)
    try:
        return {name: nkey.from_seed(record[f"{name}_seed"]) for name in ("operator", "system", "account")}
    except (KeyError, nkey.NkeyError) as exc:
        raise auth.HiveError(f"the NATS signer record {SIGNER_PATH} cannot be used ({exc})") from None


def retire(
    bao: openbao_kv.OpenBao, redis: "Redis", account: nkey.KeyPair, retired: Sequence[Mapping]
) -> tuple[dict[str, int], list[str]]:
    now = int(time.time())
    lines = []
    for entry in retired:
        user = service_user(account, entry["user"]).public
        redis.hsetnx(nats_grant.REVOKED, user, now)
        openbao_kv.delete(bao, entry["openbao"])
        lines.append(
            f"{entry['user']}: revoked {user} in the preloaded swarm account, "
            f"deleted OpenBao {openbao_kv.MOUNT}/{entry['openbao']}"
        )
    return nats_grant.revoked(redis), lines


def end_moved(redis: "Redis", swarm: nkey.KeyPair, moved: Sequence[str]) -> list[str]:
    """Revoke the login each moved user had in the swarm account; its record holds the new one and stays."""
    now, lines = int(time.time()), list[str]()
    for name in moved:
        user = service_user(swarm, name).public
        redis.hsetnx(nats_grant.REVOKED, user, now)
        lines.append(f"{name}: revoked its earlier login {user} in the swarm account")
    return lines


def _keep_accounts(bao: openbao_kv.OpenBao, accounts: Sequence[nats_layout.Account]) -> None:
    """Write the accounts into the hub signer record, so the hub signs the same ones."""

    def change(record: dict[str, Any]) -> dict[str, Any]:
        held = {one.name for one in nats_layout.parse(record.get(nats_layout.FIELD) or [])}
        if lost := sorted(held - {one.name for one in accounts}):
            raise auth.HiveError(
                f"{SIGNER_PATH} holds the NATS accounts {', '.join(lost)}, which the users file does not list"
            )
        wanted = [one.record() for one in accounts]
        return {} if record.get(nats_layout.FIELD, []) == wanted else {nats_layout.FIELD: wanted}

    openbao_kv.update(bao, SIGNER_PATH, change)  # pyright: ignore[reportUnknownMemberType]


def trust_values(
    keys: Mapping[str, nkey.KeyPair],
    revoked: Mapping[str, int],
    accounts: Sequence[nats_layout.Account] | None = None,
) -> dict[str, Any]:
    operator, system = keys["operator"], keys["system"]
    operator_claims = {"type": "operator", "version": 2, "system_account": system.public}
    system_claims = {"type": "account", "version": 2, "limits": SYSTEM_LIMITS}
    return {
        "config": {
            "merge": {
                "operator": nkey.encode_jwt(operator, operator.public, "swarm", operator_claims),
                "system_account": system.public,
                "resolver_preload": {
                    system.public: nkey.encode_jwt(operator, system.public, SYSTEM_ACCOUNT_NAME, system_claims),
                    **nats_grant.account_jwts(operator, keys["account"], revoked, accounts),
                },
            }
        }
    }


def _push_live(bao: openbao_kv.OpenBao, redis: "Redis", trusted: str) -> None:
    """Hand the servers the accounts as the signer record lists them now, so a new one works before they restart."""
    signer = nats_grant.signer_of(openbao_kv.read(bao, SIGNER_PATH)[0], trusted)
    with redis.lock(nats_grant.PUSHING, timeout=nats_grant.PUSH_LOCK_S, blocking_timeout=nats_grant.PUSH_LOCK_S):
        nats_grant.push_accounts(redis, signer)


def bootstrap(
    bao: openbao_kv.OpenBao,
    redis: "Redis",
    users: list[dict[str, Any]],
    url: str,
    retired: Sequence[Mapping[str, Any]] = (),
    layout: Layout = Layout(),
) -> tuple[dict[str, Any], list[str]]:
    keys = _keys(bao, url)
    _keep_accounts(bao, layout.accounts or ())
    lines = [f"operator {keys['operator'].public}, swarm account {keys['account'].public}"]
    lines += [f"account {one.name} {one.pair(keys['account']).public}" for one in layout.accounts or ()]
    for entry in users:
        signed = service_creds(keys["account"], entry, layout.accounts)
        total = openbao_kv.merge(bao, entry["openbao"], {CREDENTIALS_FIELD: signed})
        lines.append(f"{entry['user']}: {openbao_kv.summary(entry['openbao'], [CREDENTIALS_FIELD], total)}")
    lines += end_moved(redis, keys["account"], layout.moved)
    revoked, retired_lines = retire(bao, redis, keys["account"], retired)
    lines += retired_lines
    if layout.accounts:
        _push_live(bao, redis, keys["operator"].public)
        lines.append("pushed every account to the NATS servers")
    return trust_values(keys, revoked, layout.accounts), lines
