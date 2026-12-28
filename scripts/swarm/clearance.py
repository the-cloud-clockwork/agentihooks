"""The Swarm panel's controls on the command line: the operator or any live master of any swarm, and nobody else."""

import os
from collections.abc import Mapping
from typing import Any

from scripts.swarm import naming, seat_fence
from scripts.swarm.store import DISPATCH, FULL, MASTER, OPERATOR, SLAVE, SwarmError

COMMANDS = frozenset({"start", "pause", "stop", "close", "reopen", "set", "lift"})
TYPED_FROM: dict[str, str] = {}


def admitted(store: Any, name: str, leaving: bool) -> Any:
    """The store a swarm command opened, refused to a master that another one replaced while it was silent; only its
    exit command passes."""
    if store is None or leaving or naming.lane_of(name) != MASTER:
        return store
    if text := seat_fence.refusal(store.redis, name):
        raise SwarmError(text)
    return store


def holder(store: Any, slug: str, who: Any, environ: Any = None) -> str:
    name = store.names.resolve(who.name)
    if live(store, who, (MASTER, SLAVE)):
        return name
    if is_operator(store, who, environ):
        return OPERATOR
    raise SwarmError(
        f"only the operator or a live master of any swarm uses the controls of swarm {slug}, and {name} is neither"
    )


def live(store: Any, who: Any, lanes: tuple[str, ...]) -> bool:
    name = store.names.resolve(who.name)
    return any(
        a.lane in lanes and a.state != "finished" and a.name == name
        for other in store.slugs()
        for a in store.agents(other)
    )


def is_operator(store: Any, who: Any, environ: Mapping[str, str] | None = None) -> bool:
    """Whether no session of a swarm typed this. A command on a proof works as that proof, so it counts by the swarm it
    was typed from."""
    env = os.environ if environ is None else environ
    name = store.names.resolve(who.name)
    swarm = TYPED_FROM.get(who.swarm, who.swarm)
    agent = any(a.name == name for other in store.slugs() for a in store.agents(other))
    return not (swarm or agent) and (env.get("AGENTIHOOKS_AGENT_NAME") or OPERATOR) == OPERATOR


def _seated(store, slug, who, lane):
    name = store.names.resolve(who.name)
    here = not who.swarm or store.names.swarm_slug(who.swarm) == slug
    return here and any(a.lane == lane and a.state != "finished" and a.name == name for a in store.agents(slug))


def freezer(store: Any, slug: str, who: Any) -> str:
    if not _seated(store, slug, who, DISPATCH):
        return holder(store, slug, who)
    autonomy = store.config(slug).autonomy
    if autonomy != FULL:
        raise SwarmError(
            f"the dispatcher of swarm {slug} writes a focus only at full autonomy, and its autonomy is {autonomy}"
        )
    return store.names.resolve(who.name)


def coverer(store, slug, who):
    if _seated(store, slug, who, DISPATCH):
        return store.names.resolve(who.name)
    return holder(store, slug, who)


def record(ledger, slug, name, before, after):
    changes = ", ".join(f"{control} from {before[control]} to {after[control]}" for control in before)
    text = f"{name} changed {changes}."
    ledger.notify(slug, text.replace("-", " ").replace("@", " "))
