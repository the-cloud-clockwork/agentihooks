"""Which ledger a tick started by hand works on: for a proof swarm the ledger folder of the proof, by the choice a
session of that proof gets; for every other swarm the live one."""

import os
from collections.abc import Sequence

from scripts import operator_env, proof_own_ledger
from scripts.swarm import naming
from scripts.swarm.runtime import proof_ledger
from scripts.swarm.store import RedisStore, SwarmError


def settle(store: RedisStore, slugs: Sequence[str]) -> None:
    """Give this process the ledger of the proof it ticks, or refuse a proof that names none. All swarms of a tick share
    one environment, so a tick that also serves a real swarm or a proof on the live ledger keeps the live one."""
    if not slugs or not all(naming.PROOF_RE.fullmatch(slug) for slug in slugs):
        return
    if any(proof_ledger(store.config(slug), store) for slug in slugs):
        return
    files = operator_env.values(os.environ)
    filled = {name for name in proof_own_ledger.KEPT if name in files and files[name] == os.environ.get(name)}
    named = {name: value for name, value in os.environ.items() if name not in filled}
    try:
        chosen = proof_own_ledger.chosen({**named, "AGENTIHOOKS_SWARM": slugs[0]}, files)
    except ValueError as reason:
        raise SwarmError(str(reason)) from None
    for name in proof_own_ledger.NAMES - set(chosen):
        os.environ.pop(name, None)
    os.environ.update(chosen)


def admit(store: RedisStore, slug: str) -> None:
    """Refuse a tick of one swarm the Anton controller serves, and settle the ledger of any other."""
    from scripts.swarm import scheduled_tick

    if scheduled_tick.served(store.config(slug)):
        raise SwarmError(scheduled_tick.SERVED.format(slug=slug))
    settle(store, [slug])
