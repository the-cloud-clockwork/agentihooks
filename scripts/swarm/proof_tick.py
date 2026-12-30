"""Which ledger a tick or a command typed by hand works on: for a proof swarm the ledger folder of the proof, by the choice
a session of that proof gets; for every other swarm the live one. Three commands are left out: a tick settles itself, a
removal opens no ledger and also clears a swarm with no config, and the control of a proof works as the engineer of the
parent swarm, so it is refused on a proof that brings its own ledger."""

import argparse
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from scripts import operator_env, proof_own_ledger
from scripts.gates import Who
from scripts.swarm import clearance, naming, restore_parts, snapshot
from scripts.swarm.runtime import proof_ledger
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_ledger import ledger_link

LEFT_OUT = frozenset({"tick", "remove"})
BRING_BACK = frozenset({"restore", "reopen", "take-master", "master"})


def settle(store: RedisStore, slugs: Sequence[str]) -> None:
    """Give this process the ledger of the proof it ticks, or refuse a proof that names none. All swarms of a tick share
    one environment, so a tick that also serves a real swarm or a proof on the live ledger keeps the live one."""
    if not slugs or not all(naming.PROOF_RE.fullmatch(slug) for slug in slugs):
        return
    if any(proof_ledger(store.config(slug), store) for slug in slugs):
        return
    _take(slugs[0])


def _take(slug: str) -> None:
    files = operator_env.values(os.environ)
    filled = {name for name in proof_own_ledger.KEPT if name in files and files[name] == os.environ.get(name)}
    named = {name: value for name, value in os.environ.items() if name not in filled}
    try:
        chosen = proof_own_ledger.chosen({**named, "AGENTIHOOKS_SWARM": slug}, files)
    except ValueError as reason:
        raise SwarmError(str(reason)) from None
    for name in proof_own_ledger.NAMES - set(chosen):
        os.environ.pop(name, None)
    os.environ.update(chosen)


def begin(store: RedisStore, args: argparse.Namespace) -> dict[str, str] | None:
    """Settle the ledger of a command typed for a proof, before it reads any. The answer is the environment of the
    shell, for ``outside``."""
    if args.command in LEFT_OUT or not naming.PROOF_RE.fullmatch(args.slug):
        return None
    known = store.redis.exists(store.key(args.slug, "config"))
    if args.command == "proof-control":
        if known and not proof_ledger(store.config(args.slug), store):
            raise SwarmError(f"proof swarm {args.slug} brings its own ledger, so no controller answers for it")
        return None
    shell = dict(os.environ)
    typed_by = Who.from_env()  # pyright: ignore[reportUnknownMemberType]
    clearance.TYPED_FROM[args.slug] = typed_by.swarm
    if known:
        settle(store, [args.slug])
    elif args.command == "create":
        if not ledger_link.shared_directory():  # pyright: ignore[reportUnknownMemberType]
            _take(args.slug)
    elif args.command not in BRING_BACK:
        restore_parts.check(store, args.slug)
        raise SwarmError(f"no swarm {args.slug}")
    elif _saved_own(store, args.slug, vars(args).get("source", "")):
        _take(args.slug)
    return shell


def _saved_own(store: RedisStore, slug: str, source: str) -> bool:
    """Whether the snapshot of a swarm the store lost holds a proof that brings its own ledger."""
    keys = snapshot.document(Path(source).expanduser() if source else snapshot.newest(slug))["state"]["keys"]
    scratch = keys.get(store.key(slug, "config"), {}).get("value", {}).get("scratch") == "True"
    return scratch and store.key(slug, proof_own_ledger.SERVED_KEY) not in keys


def outside[*Given, Answer](args: argparse.Namespace, work: Callable[[*Given], Answer], *given: *Given) -> Answer:
    """Run work on what the whole computer shares, its services and its scheduler, in the environment of the shell."""
    shell: dict[str, str] | None = vars(args).get("shell")
    if shell is None:
        return work(*given)
    settled = dict(os.environ)
    _environ(shell)
    try:
        return work(*given)
    finally:
        _environ(settled)


def _environ(wanted: Mapping[str, str]) -> None:
    for name in set(os.environ) - set(wanted):
        del os.environ[name]
    os.environ.update(wanted)


def admit(store: RedisStore, slug: str) -> None:
    """Refuse a tick of one swarm the Anton controller serves, and settle the ledger of any other."""
    from scripts.swarm import scheduled_tick

    if scheduled_tick.served(store.config(slug)):
        raise SwarmError(scheduled_tick.SERVED.format(slug=slug))
    settle(store, [slug])
