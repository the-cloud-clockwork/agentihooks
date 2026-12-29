"""agentihooks hive add|invite|scope|move|create|refresh|revoke|end-logins|push-accounts|remove|code-names|controller|serve|set|show|list|run|install|bundle-origin|setup."""

import argparse
import contextlib
import fcntl
import http.client
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping, MutableMapping
from importlib import import_module
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from scripts.hive import auth, bundle_origin, pod_identity, registry, server
from scripts.swarm_ledger import ledger_ca, ledger_link

LOCK_FILE = "hive.lock"
RETIRES = (
    "revoke",
    "end-logins",
    "push-accounts",
    "remove",
    "drain",
    "holders",
    "code-names",
    "prune-credentials",
    "settle-stores",
)
ON_REDIS = (
    "this process names a Redis for the swarm's keys, and hives work on NATS records only. Move the keys with release "
    "2.17.1581, the last one that carries the move command (python -m scripts.inbox.records_move), then set "
    "AGENTIHOOKS_SWARM_STORE=records"
)

if TYPE_CHECKING:
    from scripts.hive.nats_grant import Signer
    from scripts.inbox.record_client import StoreClient
    from scripts.openbao_kv import OpenBao


def redis_client() -> "StoreClient":
    """The client of the swarm's records, refused in a process that still keeps the swarm's keys on a Redis."""
    from scripts.events.config import on_records
    from scripts.swarm.store import redis_client as connect

    import_module("hooks.config")
    if not on_records():
        raise auth.HiveError(ON_REDIS)
    return connect()


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def refresh_env(environ: MutableMapping[str, str]) -> str:
    saved = _saved_env(environ)
    url, credential = (
        environ.get(name) or saved.get(name) for name in ("AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL")
    )
    if not (url and credential):
        raise auth.HiveError(
            "this host has not joined a hive: "
            "AGENTIHOOKS_HIVE_URL and AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL must both be set"
        )
    body = {"ledger_credential": credential, **pod_identity.own(environ)}
    grant = _post(url, server.REFRESH_PATH, body, "refresh", environ)
    from scripts.hive import join, own_bus

    grant = own_bus.kept(grant, saved, environ, saved)
    join.save(registry.home(environ), url, {**grant, "ledger_credential": credential}, saved)
    ledger_ca.place(registry.home(environ), grant.get("ledger_ca"), environ)
    environ["AGENTIHOOKS_HIVE_ID"] = grant["id"]
    return grant["id"]


def saved_member(environ: Mapping[str, str]) -> dict[str, str]:
    """The id and the ledger credential of the member hive.env holds."""
    saved = _saved_env(environ)
    names = ("AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL")
    return {name: saved[name] for name in names if saved.get(name)}


def _saved_env(environ: Mapping[str, str]) -> dict[str, str]:
    try:
        lines = (registry.home(environ) / auth.ENV_FILE).read_text().splitlines()
    except OSError:
        return {}
    return dict(line.partition("=")[::2] for line in lines)


@contextlib.contextmanager
def refresh_lock(environ: Mapping[str, str]) -> Iterator[None]:
    path = registry.home(environ) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _trust(environ: Mapping[str, str]) -> dict:
    # The first refresh delivers the ledger CA, so a named file that does not exist yet means system trust.
    if environ.get(ledger_link.CA_ENV) or ledger_link.ca_file(environ).is_file():
        return ledger_link.transport(environ)
    return {}


def _unreached(url: str, error: BaseException) -> str:
    if not isinstance(error, urllib.error.HTTPError):
        return f"the hive at {url} is unreachable ({error})"
    try:
        return json.load(error)["error"]
    except (ValueError, KeyError, TypeError):
        return f"HTTP {error.code}"


def _post(url: str, path: str, body: dict, action: str, environ: Mapping[str, str]) -> dict:
    from scripts.swarm import gate_wait

    parts = urlsplit(url)
    if parts.scheme != "https" and not server.is_loopback(parts.hostname):
        raise auth.HiveError(f"a {action} off loopback carries credentials, so the hive URL must be https")
    request = urllib.request.Request(url.rstrip("/") + path, data=json.dumps(body).encode())
    try:
        trust = _trust(environ)
    except OSError as exc:
        raise auth.HiveError(f"the ledger CA for the hive at {url} could not be read ({exc})") from exc
    try:
        with urllib.request.urlopen(request, timeout=server.REQUEST_TIMEOUT_S, **trust) as response:
            return json.load(response)
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        refusal = auth.HiveAway if gate_wait.unanswered(exc) else auth.HiveError
        raise refusal(_unreached(url, exc)) from exc
    except ValueError as exc:
        raise auth.HiveError(f"the hive at {url} answered with a body that is not JSON") from exc


def _add(args: argparse.Namespace, redis: "StoreClient", label: str) -> dict:
    from scripts.hive import machine
    from scripts.swarm.commands import hive_id

    return machine.add(redis, hive_id(), args.target, label, machine.Delivery(args.url, ledger_ca.served()))


def _invite(args: argparse.Namespace) -> str:
    from dataclasses import replace

    from scripts import openbao_kv
    from scripts.hive import invite, machine, member_swarms, names

    bao = openbao_kv.from_env(os.environ)
    if bao is None:
        raise auth.HiveError(f"{openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must both be set")
    redis = redis_client()
    if args.masters:
        if args.path:
            raise auth.HiveError("the record of a masters member is named after its code; leave --path out")
        label, made_as, part_of = invite.masters_identity(redis, args.label)
    else:
        label, made_as = invite.identity(redis, args.label or names.fresh(machine.recorded(redis)))
        part_of = ""
    request = invite.Request(
        label,
        args.path or invite.default_path(made_as),
        args.like,
        args.url,
        args.swarm_url,
        ledger_ca.served(),
        bus_url=args.bus_url,
        masters=args.masters,
        part_of=part_of,
    )
    if args.lan:
        request = invite.on_lan(request, os.environ)
    if signer_path := member_swarms.signer_path(os.environ):
        request = replace(
            request,
            signer_path=signer_path,
            swarms=member_swarms.swarms(redis, args.swarm),
            sync=member_swarms.sync_target(os.environ),
        )
    return invite.invite(redis, bao, request)


def _signer_record() -> "tuple[OpenBao, str]":
    from scripts import openbao_kv
    from scripts.hive import member_swarms, nats_grant

    bao = openbao_kv.from_env(os.environ)
    path = member_swarms.signer_path(os.environ)
    if bao is None or path is None:
        raise auth.HiveError(
            f"{openbao_kv.URL_ENV}, {openbao_kv.TOKEN_ENV} and {nats_grant.SIGNER_ENV} naming an OpenBao record "
            f"under {nats_grant.HUB_PATH} must all be set to list member swarms"
        )
    return bao, path


def _move(args: argparse.Namespace) -> str:
    from scripts.hive import member_swarms

    bao, path = _signer_record()
    where = "the swarm account" if args.back else "the members account"
    if not member_swarms.move(bao, path, args.id, not args.back):
        return f"hive member {args.id} is already signed into {where}"
    lines = member_swarms.sync(member_swarms.sync_target(os.environ))
    return "; ".join([f"hive member {args.id} is signed into {where} from its next refresh on", *lines])


def _scope(args: argparse.Namespace) -> str:
    from scripts.hive import member_swarms

    bao, path = _signer_record()
    _sign_for_records()
    return member_swarms.backfill(redis_client(), bao, path, args.swarm, target=member_swarms.sync_target(os.environ))


def _create(args: argparse.Namespace) -> str:
    import hooks.config  # noqa: F401  loads the agentihooks env files into os.environ
    from scripts import openbao_kv
    from scripts.hive import create
    from scripts.swarm.commands import hive_id

    bao = openbao_kv.from_env(os.environ)
    if bao is None:
        raise auth.HiveError(f"{openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must both be set")
    tools = create.Tools(redis_client(), bao, os.environ, hive_id(), ledger_ca.served(), signer=_signer)
    given: dict[str, Any] = {
        "repo": args.repo,
        "base": args.base,
        "like": args.like,
        "node": args.node,
        "timeout_s": args.timeout,
        "name": args.name,
        "repos": create.parse_repos(args.repos) if args.repos else None,
    }
    options = create.Options(**{key: value for key, value in given.items() if value is not None}, dry_run=args.dry_run)
    return create.create(tools, options)


def _remove(args: argparse.Namespace) -> str:
    from scripts import openbao_kv
    from scripts.hive import bus_revocations, create, invite, machine, member_swarms, remove
    from scripts.swarm.store import RedisStore

    bao = openbao_kv.from_env(os.environ)
    if bao is None and not args.dry_run:
        raise auth.HiveError(f"{openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must both be set")
    store = RedisStore(redis_client())
    if args.label:
        unsent = [args.id] if auth.member(store.redis, args.id) else bus_revocations.unsent(store.redis, args.id)
        hive = machine.named_member(store.redis, args.id) or next(iter(unsent), args.id)
        label = args.label
    else:
        hive, label = remove.resolve(store.redis, args.id)
    given = {"repo": args.repo, "base": args.base}
    made_as = machine.made_as(store.redis, hive, label)
    plan = remove.Plan(
        hive,
        label,
        args.path or invite.default_path(made_as),
        **{key: value for key, value in given.items() if value is not None},
        wait_s=args.wait,
        signer=_signer(),
        dry_run=args.dry_run,
        signer_path=member_swarms.signer_path(os.environ),
        sync=member_swarms.sync_target(os.environ),
        made_as=made_as if made_as != label else "",
    )
    remove.remove(store, bao, plan, remove.Host(out=create.report))
    return (
        f"dry run of hive remove {label}: nothing written" if args.dry_run else f"hive remove {label}: every step ended"
    )


def _unlist(member: str) -> list[str]:
    from scripts import openbao_kv
    from scripts.hive import member_swarms, remove

    path = member_swarms.signer_path(os.environ)
    if path is None:
        return []
    bao = openbao_kv.from_env(os.environ)  # pyright: ignore[reportUnknownMemberType]
    plan = remove.Plan(member, "", "", signer_path=path, sync=member_swarms.sync_target(os.environ))
    return remove.unlist(None, bao, plan, remove.Host())


def _revoke_member(redis: "StoreClient", member_id: str) -> None:
    from scripts import openbao_kv
    from scripts.hive import root_bus
    from scripts.swarm.probe import ROOT

    if member_id == ROOT:
        root_bus.remove(registry.home())
        return
    auth.revoke(redis, member_id, openbao_kv.from_env(os.environ))


def _ending(redis: "StoreClient", given: str) -> str:
    """The member id a hive revoke means: an id, or the name of one member, or the one it was made under before it got
    its code, or of one NATS has yet to end."""
    from scripts.hive import bus_revocations

    if auth.recorded_name(redis, given) is not None:
        return given
    found = auth.members(redis).items()
    named = [member_id for member_id, member in found if member["name"] == given]
    named = named or [member_id for member_id, member in found if member.get("made_as") == given]
    if len(named) > 1:
        raise auth.HiveError(f"{given} names the members {', '.join(sorted(named))}; pass the id of one")
    return next(iter([*named, *bus_revocations.unsent(redis, given)]), given)


def _retire(args: argparse.Namespace) -> str:
    if args.command == "revoke":
        from scripts.hive import nats_grant

        redis = redis_client()
        member = _ending(redis, args.id)
        unlisted = _unlist(member)
        bus, _ = nats_grant.retire(redis, _signer(), member, lambda: _revoke_member(redis, member))
        return "\n".join([*unlisted, *bus, f"revoked {member}"])
    if args.command == "end-logins":
        from scripts.hive import nats_grant

        redis = redis_client()
        return nats_grant.end_logins(redis, _signer(), _ending(redis, args.id), args.until)
    if args.command == "push-accounts":
        from scripts.hive import nats_grant

        return nats_grant.push_listed(redis_client(), _signer())
    if args.command == "drain":
        return _drain(args.wait)
    if args.command == "holders":
        return auth.backfill_holders(redis_client())
    if args.command == "code-names":
        from scripts.hive import code_names

        return "\n".join(code_names.assign(redis_client(), subprocess.run, args.dry_run))
    if args.command == "prune-credentials":
        return auth.prune_credentials(redis_client(), args.apply)
    if args.command == "settle-stores":
        from scripts.hive import both_stores

        return both_stores.settle_all(redis_client(), args.apply)
    return _remove(args)


def _drain(wait_s: int) -> str:
    from scripts.hive import drain_failures

    try:
        from scripts.hive import remove
        from scripts.swarm.commands import hive_id
        from scripts.swarm.store import RedisStore

        return remove.settle(RedisStore(redis_client()), hive_id(), wait_s, remove.Host(), registry.member_name())
    except BaseException as error:
        drain_failures.keep(error)
        raise


def _signer() -> "Signer | None":
    from scripts.hive import nats_grant

    return nats_grant.from_environ(os.environ)


def _nats_trust(args: argparse.Namespace) -> str:
    import yaml

    from scripts import openbao_kv
    from scripts.hive import nats_trust

    bao = openbao_kv.from_env(os.environ)
    if bao is None:
        raise auth.HiveError(
            f"nats-trust writes OpenBao, so {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV} must be set"
        )
    users, retired = nats_trust.load_users(args.users), nats_trust.load_retired(args.users)
    layout = nats_trust.load_layout(args.users)
    _sign_for_records()
    values, lines = nats_trust.bootstrap(bao, redis_client(), users, args.url, retired, layout)
    Path(args.values).write_text(yaml.safe_dump(values, sort_keys=False))
    return "\n".join([*lines, f"wrote the public operator trust to {args.values}"])


def _nats_remove_server(args: argparse.Namespace) -> str:
    from scripts.hive import server_removal

    signer = _signer()
    if signer is None:
        raise auth.HiveError("AGENTIHOOKS_NATS_SIGNER must name the hub NATS signer, which holds the system login")
    backups = tuple(server_removal.Backup(name, schedule) for name, schedule in args.backup)
    kept = server_removal.kept(args.name, args.values, args.released)
    return server_removal.run(signer, server_removal.Asked(args.name, kept, backups), args.confirm)


def _root_signer(hive: str, named: list[str]) -> tuple["Signer", list[str]]:
    from scripts import openbao_kv
    from scripts.hive import member_swarms, nats_grant

    signer = _signer()
    if signer is None:
        raise auth.HiveError("AGENTIHOOKS_NATS_SIGNER must name the hub NATS signer to mint the root hive credential")
    if signer.member_swarms is None:
        raise auth.HiveError(nats_grant.UNSCOPED_RECORD)
    wanted = member_swarms.swarms(redis_client(), named)
    if set(wanted) <= set(signer.member_swarms.get(hive, ())):
        return signer, []
    bao, path = openbao_kv.from_env(os.environ), member_swarms.signer_path(os.environ)
    if bao is None or path is None:
        raise auth.HiveError(
            f"the hub signer record does not list {hive} for every swarm and this host cannot update it"
        )
    added = member_swarms.extend(bao, path, hive, wanted)
    lines = member_swarms.sync(member_swarms.sync_target(os.environ))
    signer = _signer()
    if signer is None or signer.member_swarms is None or not set(wanted) <= set(signer.member_swarms.get(hive, ())):
        raise auth.HiveError(f"listed hive {hive} in the hub signer record, but a fresh read does not list it")
    return signer, [f"listed hive {hive} for {', '.join(added)} in the hub signer record", *lines]


def _restart_service(path: Path) -> None:
    from scripts.hive import daemon

    try:
        restarted = daemon.install() and daemon.restart()
    except (OSError, subprocess.SubprocessError) as exc:
        raise auth.HiveError(f"wrote {path}, but the hive user service did not restart ({exc})") from exc
    if not restarted:
        raise auth.HiveError(f"wrote {path}, but the hive user service did not restart")


def _root_bus(args: argparse.Namespace) -> str:
    from scripts import operator_env
    from scripts.hive import root_bus, scope
    from scripts.swarm import commands
    from scripts.swarm.probe import ROOT

    operator_env.fill(os.environ)
    if member := scope.member():
        raise auth.HiveError(f"this host joined as hive member {member}, whose hive env carries its bus settings")
    if (hive := commands.hive_id()) != ROOT:
        raise auth.HiveError(f"hive root-bus serves the {ROOT} hive only, and this host is hive {hive}")
    if registry.home() != Path.home() / ".agentihooks":
        raise auth.HiveError(f"the hive user service loads its env from ~/.agentihooks, not {registry.home()}")
    signer, lines = _root_signer(hive, args.swarm)
    path = root_bus.write(registry.home(), signer, hive)
    root_bus.verify(path)
    _restart_service(path)
    return "\n".join([*lines, f"wrote the NATS bus settings of hive {hive} to {path} and restarted the hive service"])


def _serve(args: argparse.Namespace) -> int:
    from scripts.hive import bus_revocations, own_bus

    if bool(args.tls_cert) != bool(args.tls_key):
        raise auth.HiveError("--tls-cert and --tls-key go together")
    tls = (args.tls_cert, args.tls_key) if args.tls_cert else None
    _sign_for_records()
    redis = _reached_redis()
    signer = _signer()
    _open_hive_buckets(signer)
    auth.settle_masters(redis, os.environ)
    if signer is not None:
        bus_revocations.issued(redis)
    elif name := own_bus.withheld(os.environ):
        told = "only an openbao: reference is sent, so joining hives get no store and no bus setting"
        print(f"hive serve: {name} holds a login; {told}", file=sys.stderr)
    httpd = server.make_server(
        redis,
        args.host,
        args.port,
        tls,
        ledger_ca=ledger_ca.served(),
        signer=_signer,
    )
    scheme = "https" if tls else "http"
    print(f"hive endpoint on {scheme}://{args.host}:{httpd.server_address[1]}{server.REFRESH_PATH}", flush=True)
    _sweep_logins()
    httpd.serve_forever()
    return 0


def _sweep_logins() -> None:
    """Sweep the login records from here, since no hive and no other service may write all of them."""
    from scripts.events.config import BusConfig

    if BusConfig.from_environ().backend != "nats":
        return
    from scripts.inbox import record_sweep
    from scripts.scheduler import process_interval

    sweeps = record_sweep.Sweeps(record_sweep.login_sweepers)
    process_interval.Interval(sweeps.run, every=record_sweep.EVERY_S).start()


def _sign_for_records() -> None:
    """Sign a command that holds the hub signer its own bus user before it opens the store, whose keys may be in NATS."""
    from scripts.events.config import on_records
    from scripts.hive import nats_grant

    if on_records() and (signer := _signer()) is not None:
        os.environ.update(nats_grant.hive_join_env(signer))


def _open_hive_buckets(signer: "Signer | None") -> None:
    """Sign the hive endpoint its own bus user when a hive bucket is listed on the bus; otherwise change nothing."""
    from scripts.events import state
    from scripts.hive import both_stores, hive_state, nats_grant

    listed = state.bus_buckets() | both_stores.buckets()
    if signer is not None and listed.intersection((hive_state.RECORDS, hive_state.CREDENTIALS)):
        os.environ.update(nats_grant.hive_join_env(signer))


def _reached_redis() -> "StoreClient":
    """Reach the swarm's records at start, asking again for as long as they stay away, so the hive endpoint is back
    with their open gate and not after a restart pause; a refused login ends it at once."""
    from scripts.swarm import gate_wait

    return gate_wait.reached(redis_client, "hive serve")


def _sections(text: str) -> tuple[str, ...]:
    from scripts.hive import config

    chosen = tuple(name.strip() for name in text.split(",") if name.strip())
    if not chosen:
        raise argparse.ArgumentTypeError(f"name at least one section from {','.join(config.SECTIONS)}")
    if unknown := [name for name in chosen if name not in config.SECTIONS]:
        raise argparse.ArgumentTypeError(
            f"unknown section {', '.join(unknown)}; choose from {','.join(config.SECTIONS)}"
        )
    return chosen


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentihooks hive", description="Hive credentials for remote swarm hosts")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="Save an SSH machine in herdr and deliver its member credential to it")
    add.add_argument("target", help="SSH target herdr machine add dials, such as ssh://worker@host:2222")
    add.add_argument("--url", required=True, help="this hive's endpoint as the machine reaches it, for hive refresh")
    invited = sub.add_parser("invite", help="Mint a hive member and write its credential into an OpenBao record")
    invited.add_argument(
        "label", nargs="?", help="hive name, hive- and four random characters; one is made when omitted"
    )
    invited.add_argument("--path", help="OpenBao record under the secret mount; defaults to k8s/agentihooks-hive-LABEL")
    invited.add_argument("--like", help="OpenBao record of another hive to copy addresses and the ledger CA from")
    invited.add_argument("--url", help="this hive's endpoint as the new hive reaches it, for hive refresh")
    invited.add_argument("--swarm-url", help="ledger address the new hive reaches")
    invited.add_argument(
        "--masters",
        action="store_true",
        help="make the masters member of the named hive: a second member with a code, a record and an OpenBao token "
        "of its own, shown inside that hive",
    )
    invited.add_argument(
        "--lan",
        action="store_true",
        help="the new hive is on the cluster LAN: take the hive endpoint and ledger address from "
        "AGENTIHOOKS_HIVE_LAN_URL and AGENTIHOOKS_HIVE_LAN_LEDGER_URL",
    )
    invited.add_argument(
        "--bus-url",
        help="NATS address the new hive reaches; copied from --like, else the hub signer record, when omitted",
    )
    invited.add_argument(
        "--swarm", action="append", default=[], help="swarm the member's bus credential reaches; every swarm if omitted"
    )
    scoped = sub.add_parser("scope", help="List member swarms in the hub NATS signer record for every unlisted member")
    scoped.add_argument("--swarm", action="append", default=[], help="swarm to list; every swarm if omitted")
    moved = sub.add_parser("move", help="Sign a member into the members' NATS account from its next refresh on")
    moved.add_argument("id")
    moved.add_argument("--back", action="store_true", help="sign it into the swarm account again")
    created = sub.add_parser("create", help="Create a Kubernetes hive from nothing and add it to herdr")
    created.add_argument("--repo", help="GitOps repository of the hive; defaults to antoncore")
    created.add_argument("--base", help="branch the hive pull request merges into; defaults to dev")
    created.add_argument("--like", help="OpenBao record to copy; defaults to the workstation hive's")
    created.add_argument("--node", help="node the hive pod runs on; defaults to worker-001")
    created.add_argument(
        "--name", help="hive name to create; hive- and four random characters; one is made when omitted"
    )
    created.add_argument(
        "--repos", help="comma separated repos the hive works; host/owner/name; defaults to the repos of every swarm"
    )
    created.add_argument("--timeout", type=int, help="seconds each wait may take; defaults to 1800")
    created.add_argument("--dry-run", action="store_true", help="Print every step and file, and write nothing")
    joined = sub.add_parser("join", help="Join this host with one invite file from hive invite")
    joined.add_argument("invite", type=Path, help="private member invite file shared with Kubernetes workers")
    joined.add_argument(
        "--wait",
        action="store_true",
        help="ask again for as long as the hive endpoint or its store is away, as a worker that starts does",
    )
    sub.add_parser("refresh", help="Mint a new bus credential for this hive through its hive endpoint")
    sub.add_parser("revoke", help="End a member's ledger credential and bus credential").add_argument("id")
    ended = sub.add_parser("end-logins", help="End a member's earlier bus logins without retiring it")
    ended.add_argument("id", help="member id or name")
    ended.add_argument(
        "--until", type=int, required=True, metavar="UNIXTIME", help="end every bus login signed up to this second"
    )
    sub.add_parser("push-accounts", help="Hand every NATS server the accounts the hub signer record lists")
    sub.add_parser("holders", help="Write the holder record of every member minted before holder records")
    coded = sub.add_parser(
        "code-names", help="Give every hive made before the name rule its random code once, herdr entry included"
    )
    coded.add_argument("--dry-run", action="store_true", help="Print every change, and write nothing")
    pruned = sub.add_parser(
        "prune-credentials", help="Count, and with --apply remove, the dead records of the hive credential store"
    ).add_mutually_exclusive_group()
    pruned.add_argument("--dry-run", dest="apply", action="store_false", default=False, help="count only (the default)")
    pruned.add_argument("--apply", dest="apply", action="store_true", help="remove the records counted")
    settled = sub.add_parser(
        "settle-stores", help="Count, and with --apply write, the hive records and logins where NATS is behind Redis"
    )
    settled.add_argument("--apply", action="store_true", help="bring NATS to what Redis holds, deletes included")
    removed = sub.add_parser(
        "remove", help="Drain a hive, then delete it from the store, herdr, known hosts, OpenBao and antoncore"
    )
    removed.add_argument("id", metavar="NAME", help="hive name or member id")
    removed.add_argument("--label", help="herdr label and manifest name; defaults to the member's name")
    removed.add_argument("--path", help="OpenBao record under the secret mount; defaults to k8s/agentihooks-hive-LABEL")
    removed.add_argument(
        "--repo", help="repository holding the hive manifests; defaults to the-cloud-clockwork/antoncore"
    )
    removed.add_argument("--base", help="branch the removal pull request merges into; defaults to dev")
    removed.add_argument("--wait", type=int, default=3600, help="seconds to wait for its agents to hand off")
    removed.add_argument("--dry-run", action="store_true", help="Print every step, and write nothing")
    drained = sub.add_parser("drain", help="Take no new agents on this hive and wait until its agents finish")
    drained.add_argument("--wait", type=int, default=3600, help="seconds to wait for its agents to finish")
    sub.add_parser(
        "controller", help="Write a new controller service credential to a private file, retiring the previous one"
    ).add_argument(
        "--holder", default=auth.NO_HOLDER, help="controller replica that keeps its own credential beside the others"
    )
    serve = sub.add_parser("serve", help="Run the hive refresh endpoint")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8770)
    serve.add_argument("--tls-cert", help="PEM certificate; required off loopback")
    serve.add_argument("--tls-key", help="PEM private key for --tls-cert")
    settings = sub.add_parser("set", help=f"Set {', '.join(registry.SETTINGS)} as key=value")
    settings.add_argument("--keep", action="store_true", help="Leave max-agents, excluded, ui and ephemeral as stored")
    settings.add_argument("--started", action="store_true", help=argparse.SUPPRESS)
    settings.add_argument(
        "--wait",
        action="store_true",
        help="ask again for as long as the swarm's records are away, as a worker that starts does",
    )
    settings.add_argument("--reason", default="hive set", help="Why the draining setting changes, kept in its history")
    settings.add_argument("id")
    settings.add_argument("settings", nargs="*", metavar="key=value")
    trust = sub.add_parser(
        "nats-trust", help="Create the swarm NATS operator trust once and sign the service users of a users file"
    )
    trust.add_argument(
        "--users",
        required=True,
        help="YAML file listing each service user and its OpenBao record, and the retired users to revoke",
    )
    trust.add_argument("--url", required=True, help="NATS address the hive join endpoint pushes account updates to")
    trust.add_argument("--values", required=True, help="Helm values file to write the public operator trust to")
    removal = sub.add_parser(
        "nats-remove-server",
        help="Print whether a stopped NATS server can leave the group for good; remove it only with --confirm",
    )
    removal.add_argument("name", help="The stopped server's name")
    removal.add_argument("--values", required=True, help="Helm values file of the servers on the dev branch")
    removal.add_argument(
        "--released", required=True, help="The same file on the released branch; the two must be equal"
    )
    removal.add_argument(
        "--backup",
        required=True,
        action="append",
        nargs=2,
        metavar=("NAME", "SCHEDULE"),
        help="A backup's service user or connection name and its schedule in UTC; none may run. Repeat for each",
    )
    removal.add_argument("--confirm", default="", metavar="NAME", help="The same name again: remove the server")
    sub.add_parser("show", help="Print a hive's record as JSON").add_argument("id")
    sub.add_parser("list", help="One line per hive with its liveness")
    sub.add_parser("run", help="Publish hive telemetry every fifteen seconds")
    sub.add_parser("install", help="Write and enable the hive user service")
    root_bus = sub.add_parser(
        "root-bus",
        help="Mint the root hive's NATS credential with the hub signer and write the bus env its service loads",
    )
    root_bus.add_argument("--swarm", action="append", default=[], help="swarm to list root for; every swarm if omitted")
    compare = sub.add_parser("compare", help="List each live hive's configuration against a base hive's")
    compare.add_argument("--base", help="The base hive id; defaults to this machine's hive")
    compare.add_argument(
        "--required",
        action="store_true",
        help="List each live hive missing a required environment key by name, and exit 1 if any is",
    )
    compare.add_argument(
        "--sections",
        type=_sections,
        help="Comma separated sections to grade and summarise, such as herdr,gws,openbao,conditions,crons; every one if omitted",
    )
    origin = sub.add_parser(
        "bundle-origin", help="Write the linked bundle's git address and branch into the hive settings record"
    )
    origin.add_argument("--path", default=bundle_origin.SETTINGS_PATH, help="OpenBao record under the secret mount")
    setup = sub.add_parser(
        "setup", help="Write the workstation agent settings and the bundle origin into the hive settings record"
    )
    setup.add_argument("--path", default=bundle_origin.SETTINGS_PATH, help="OpenBao record under the secret mount")
    setup.add_argument(
        "--dry-run", action="store_true", help="Print the key names it would write and leave out, and write nothing"
    )
    return parser


def _workers(reported: dict[str, list[dict[str, Any]]], local: dict[str, list[str]], record: dict[str, Any]) -> int:
    """How many of a hive's listed agents count against its agent limit: every one but its masters."""
    from scripts.swarm import local_slots

    hive = str(record["id"])
    names = [str(report["agent"]) for report in reported[hive]] + local.get(hive, [])
    return sum(not local_slots.is_master(name) for name in names)


def _ceiling_columns(record: Any, reading: Any) -> tuple[str, str]:
    """The hive list's max agents column, the ceiling and how it is set, and its headroom column."""
    from scripts.hive import ceiling, headroom

    cap = record["max_agents"]
    top = ceiling.shown(cap, reading)
    marked = registry.AUTO if cap is None else f"cap {cap}"
    return f"{'unknown' if top is None else top} ({marked})", headroom.summary(reading)


def _drain_column(record: dict[str, Any]) -> str:
    """The hive list's column of a draining hive, when the drain began and its newest reason; empty for any other."""
    if record.get("draining") != "yes":
        return ""
    changes: list[dict[str, Any]] = record.get("drains", [])
    current = list(takewhile(lambda change: change["draining"] == "yes", reversed(changes)))
    if not current:
        return "\tdraining"
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(current[-1]["at"] / 1000))
    return f"\tdraining since {since}: {' '.join(current[0]['reason'].split())}"


def _inside(record: dict[str, Any], reports: list[dict[str, Any]], local: list[str], now: int) -> list[str]:
    """The lines below a hive's own: its pods, the agents that reported to it and the local ones."""
    from scripts.hive import join_report

    pods = [
        f"  member {member}\t{'draining' if 'yes' in (record.get('draining'), entry['draining']) else 'taking agents'}"
        f"\theartbeat {now - entry['heartbeat_at']} ms ago"
        for member, entry in sorted(record.get("members", {}).items())
    ]
    return [*pods, *("  " + join_report.summary(report) for report in reports), *(f"  {name}\tlocal" for name in local)]


def _list() -> None:
    from scripts.hive import fold, headroom, join_report, reports, rollout_halts
    from scripts.swarm.store import RedisStore

    now = now_ms()
    redis = redis_client()
    hives = registry.hives(redis)
    inside = fold.owners(redis, hives)
    readings = {record["id"]: headroom.read(redis, record["id"], now) for record in hives}
    store = RedisStore(redis)
    counted = fold.summed(
        reports.census(readings, (agent for slug in store.slugs() for agent in store.agents(slug))), inside
    )
    reported: dict[str, list[dict[str, Any]]] = {
        record["id"]: join_report.live(redis, record["id"]) for record in hives
    }
    local = _local_agents(redis, {(report["slug"], report["agent"]) for rows in reported.values() for report in rows})
    for record in (hive for hive in hives if hive["id"] not in inside):
        state = "live" if registry.live(record, now) else "stale"
        excluded = ",".join(record["excluded"]) or "none"
        top, room = _ceiling_columns(record, readings[record["id"]])
        label = f"\tname={record['name']}" if record["name"] != record["id"] else ""
        workers = _workers(reported, local, record)
        print(
            f"{record['id']}{label}\t{state}{_drain_column(record)}\tui={record['ui']}"
            f"\tworkers={workers} of {top}\tagents={sum(counted[record['id']].values())}"
            f"\texcluded={excluded}\t{room}"
            f"\trelease={record['version'] or 'unknown'}"
        )
        lines = _inside(record, reported[record["id"]], local.pop(record["id"], []), now)
        for part in (hive for hive in hives if inside.get(hive["id"]) == record["id"]):
            beating = "live" if registry.live(part, now) else "lost"
            lines.append(
                f"  masters member {part['name']}\t{part['id']}\t{beating}{_drain_column(part)}"
                f"\trelease={part['version'] or 'unknown'}"
            )
            lines += _inside(part, reported[part["id"]], local.pop(part["id"], []), now)
        print("\n".join(lines) + "\n" if lines else "", end="")
    for hive, names in local.items():
        print(f"{hive}\tunregistered")
        for name in names:
            print(f"  {name}\tlocal")
    for line in rollout_halts.lease_lines(os.environ, now / 1000):
        print(line)


def _local_agents(redis: "StoreClient", reported: set[tuple[str, str]]) -> dict[str, list[str]]:
    from scripts.hive import reports
    from scripts.swarm import runtime, status
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    candidates = [
        agents
        for slug in store.slugs()
        if (
            agents := [
                agent
                for agent in store.agents(slug)
                if agent.runtime_backend == "local" and not reports.host(agent) and (slug, agent.name) not in reported
            ]
        )
    ]
    if not candidates:
        return {}
    herdr = runtime.HerdrRuntime()
    found: dict[str, list[str]] = {}
    for agents in candidates:
        for agent in status.live_agents(agents, herdr):
            found.setdefault(status.agent_hive(agent), []).append(agent.name)
    return found


def _set(args: argparse.Namespace) -> None:
    from scripts.hive import machine, master_notice, pod_identity, scope, sweep
    from scripts.swarm.store import RedisStore

    client = redis_client()
    if (
        not scope.member()
        and args.id != os.environ.get("AGENTIHOOKS_HIVE_ID")
        and registry.show(client, args.id) is None
        and (owner := machine.named_member(client, args.id)) not in (None, args.id)
    ):
        raise auth.HiveError(f"{args.id} is the name of hive {owner}; pass that id")
    drain = registry.Drain(registry.drain_owner(), args.reason)
    lifts = (registry.STOPPING, sweep.REASON) if args.started and pod_identity.enabled() else ()
    record = registry.update(client, args.id, args.settings, keep=args.keep, drain=drain, lifts=lifts)
    if any(setting.startswith("draining=") for setting in args.settings):
        master_notice.drained(RedisStore(client), args.id, record)
    print(json.dumps(record))


def _registry(args: argparse.Namespace) -> None:
    if args.command == "set" and args.wait:
        from scripts.swarm import gate_wait

        gate_wait.reached(lambda: _set(args), "hive set")
    elif args.command == "set":
        _set(args)
    elif args.command == "show":
        record = registry.show(redis_client(), args.id)
        if record is None:
            raise auth.HiveError(f"no hive {args.id}")
        print(json.dumps(record))
    else:
        _list()


def _refresh_root_bus() -> None:
    """Re-mint the stored root hive bus credential when its grant is stale and load the rewritten bus env."""
    from dotenv import dotenv_values

    from scripts.hive import root_bus
    from scripts.swarm.probe import ROOT

    try:
        path = root_bus.refresh(registry.home(), _signer, ROOT)
    except (auth.HiveError, OSError) as exc:
        print(f"hive kept the stored root bus credential ({exc})", file=sys.stderr)
        return
    if path is not None:
        os.environ.update({key: value for key, value in dotenv_values(path).items() if value is not None})
        print(
            f"hive re-minted the root bus credential in {path}: its grant differed from a fresh mint", file=sys.stderr
        )


def _daemon(command: str) -> int:
    from scripts import local_secret, mcp_daemon, serena_router_daemon
    from scripts.hive import daemon, lanes, master_login_recovery
    from scripts.hive.process_table import TABLE

    def run() -> object:
        daemon.fill_operator_env()
        _refresh_root_bus()
        serena_router_daemon.ensure()
        mcp_daemon.ensure()
        if held := local_secret.refusal():
            raise SystemExit(f"hive: {held}")
        master_login_recovery.outlive_stop()
        with TABLE.serve():
            lanes.serve(os.environ)
            return daemon.run(lambda: daemon.clients(redis_client()))

    actions = {"run": run, "install": daemon.install}
    result = actions[command]()
    return 1 if result is False else 0


def _compare(base_id: str | None, required: bool, sections: tuple[str, ...] | None = None) -> int:
    from scripts.hive import config
    from scripts.swarm import commands

    redis, now = redis_client(), now_ms()
    found = {
        record["id"]: config.read(redis, record["id"]) for record in registry.hives(redis) if registry.live(record, now)
    }
    if required:
        from scripts.events.bus import StateRefused
        from scripts.hive import scope
        from scripts.storage.errors import NotPermitted

        try:
            members = set(scope.members(redis))
        except (NotPermitted, StateRefused) as exc:
            raise auth.HiveError(
                "--required reads the login record of every hive, which this machine's login may not read; "
                "run it on the workstation. Plain hive compare works here"
            ) from exc
        incomplete = [
            hive_id for hive_id, other in sorted(found.items()) if _required_report(hive_id, other, hive_id in members)
        ]
        return 1 if incomplete else 0
    base_id = base_id or commands.hive_id()
    base = found.pop(base_id, None)
    if base is None:
        raise auth.HiveError(f"live hive {base_id} published no configuration")
    chosen = sections or config.SECTIONS
    print(f"{base_id}\tbase\t{config.summary(base, chosen)}")
    base_errors = _inventory_report(base_id, base, chosen)
    differing = [hive_id for hive_id, other in sorted(found.items()) if _report(hive_id, base, other, chosen, base_id)]
    return 1 if differing or base_errors else 0


def _required_report(hive_id: str, found: dict[str, Any] | None, member: bool) -> bool:
    if found is None:
        print(f"{hive_id}\tno configuration published")
        return True
    report: dict[str, object] | None = found.get("required")
    if not isinstance(report, dict):
        print(f"{hive_id}\tno required report published")
        return True
    from scripts.hive import config

    missing = config.missing(report, member)
    print(f"{hive_id}\tmissing {' '.join(missing)}" if missing else f"{hive_id}\tcomplete")
    return bool(missing)


def _inventory_report(hive_id: str, snapshot: dict[str, Any], sections: tuple[str, ...]) -> list[str]:
    from scripts.hive import config, config_inventory

    errors = config.failures(snapshot, sections)
    if "profiles" in sections:
        for target, profile in sorted(config_inventory.reported_profiles(snapshot).items()):
            print(f"  {hive_id} global {target} {profile}")
    if {"profiles", "rules", "skills"}.intersection(sections):
        for entry in snapshot.get("unmanaged", []):
            print(f"  {hive_id} info unmanaged {entry}")
        for entry in snapshot.get("role_installs", []):
            print(f"  {hive_id} info role {entry}")
    if "repos" in sections:
        for folder in snapshot.get("no_remote", []):
            print(f"  {hive_id} info no remote {folder}")
    for error in errors:
        print(f"  {hive_id} installation {error}")
    return errors


def _report(
    hive_id: str, base: dict[str, Any], other: dict[str, Any] | None, sections: tuple[str, ...], base_id: str
) -> bool:
    from scripts.hive import config
    from scripts.swarm.probe import ROOT

    if other is None:
        print(f"{hive_id}\tno configuration published")
        return True
    lines = config.differences(
        base, other, sections, "base" if base_id == ROOT else "other" if hive_id == ROOT else "neither"
    )
    failed = bool(lines or config.failures(other, sections))
    print(f"{hive_id}\t{'differs' if failed else 'equal'}\t{config.summary(other, sections)}")
    for line in lines:
        print(f"  {line}")
    _inventory_report(hive_id, other, sections)
    return failed


def _setup(args: argparse.Namespace) -> str:
    import hooks.config  # noqa: F401  loads the agentihooks env files into os.environ
    from scripts.hive import setup

    return setup.publish(os.environ, args.path, args.dry_run)


def main(argv: list[str]) -> int:
    return _run(_parser().parse_args(argv))


def _run(args: argparse.Namespace) -> int:
    try:
        if args.command == "add":
            from scripts.hive import machine
            from scripts.swarm.commands import hive_id

            redis = redis_client()
            machine.check_ui(redis, hive_id())
            label = machine.name(redis, machine.host(args.target), subprocess.run)
            grant = _add(args, redis, label)
            print(f"added {args.target} to herdr as {label}; its hive member is {grant['id']}")
        elif args.command in ("invite", "create", "scope", "move"):
            print({"invite": _invite, "create": _create, "scope": _scope, "move": _move}[args.command](args))
        elif args.command in ("join", "refresh"):
            member_id = _joined(args) if args.command == "join" else _refreshed()
            action = "joined" if args.command == "join" else "refreshed the credential of"
            print(f"{action} hive member {member_id}; it is in {registry.home() / auth.ENV_FILE}")
        elif args.command in RETIRES:
            print(_retire(args))
        elif args.command in ("run", "install"):
            return _daemon(args.command)
        elif args.command == "compare":
            return _compare(args.base, args.required, args.sections)
        elif args.command == "controller":
            path = auth.write_controller_env(registry.home(), _issued_controller(args.holder))
            print(f"issued a controller credential; it is in {path}")
        elif args.command in ("set", "show", "list"):
            _registry(args)
        elif args.command == "bundle-origin":
            print(bundle_origin.publish(os.environ, args.path))
        elif args.command in ("setup", "nats-trust", "nats-remove-server", "root-bus"):
            run = {
                "setup": _setup,
                "nats-trust": _nats_trust,
                "nats-remove-server": _nats_remove_server,
                "root-bus": _root_bus,
            }[args.command]
            print(run(args))
        else:
            return _serve(args)
    except auth.HiveError as exc:
        print(f"hive {args.command} refused: {exc}", file=sys.stderr)
        return 1
    return 0


def _refreshed() -> str:
    with refresh_lock(os.environ):
        return refresh_env(os.environ)


def _joined(args: argparse.Namespace) -> str:
    """Join with the invite; told to wait, ask again for as long as the hive endpoint or its store is away, so a
    worker that starts beside an endpoint still waiting for the swarm's records is back with it."""
    from scripts.hive import join
    from scripts.swarm import gate_wait

    def enroll() -> str:
        with refresh_lock(os.environ):
            return join.enroll(args.invite, os.environ)

    if not args.wait:
        return enroll()
    return gate_wait.reached(enroll, "hive join", away=lambda error: isinstance(error, auth.HiveAway))


def _issued_controller(holder: str) -> str:
    """Issue the controller credential, asking again for as long as the swarm's records stay away and answering the
    container's live probe meanwhile, so the controller is back with their open gate and not after a restart pause."""
    from scripts.swarm import gate_wait
    from scripts.swarm_v2 import control_service

    with control_service.starting(os.environ):
        return gate_wait.reached(lambda: auth.issue_controller(redis_client(), holder), "hive controller")
