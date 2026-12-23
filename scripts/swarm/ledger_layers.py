"""A swarm's part in the life of its ledger."""

import json
from typing import Any

from scripts.gates import Who
from scripts.swarm import clearance
from scripts.swarm.store import MASTER, SwarmError

ACTIVE = "active"
ON_OFF = {"on": True, "off": False}


def on_off(key: str, value: str) -> bool:
    if value not in ON_OFF:
        raise SwarmError(f"{key} takes on or off")
    return ON_OFF[value]


def active_of(value: str) -> bool:
    return on_off(ACTIVE, value)


def reading(ledger: Any, slug: str) -> str:
    return "on" if ledger.active(slug) else "off"


def set_active(store: Any, ledger: Any, slug: str, values: list[bool]) -> None:
    if not values:
        return
    who = Who.from_env()  # pyright: ignore[reportUnknownMemberType]
    operator = clearance.is_operator(store, who)  # pyright: ignore[reportUnknownMemberType]
    if not (operator or clearance.live(store, who, (MASTER,))):
        raise SwarmError("only the operator or a master sets the active check")
    ledger.set_active(slug, values[-1])
    print(json.dumps({"swarm": slug, "active": values[-1]}))


def running_off_home(store: Any, ledger: Any, slug: str) -> bool:
    try:
        return store.config(slug).state != "stopped" and ledger.binned(slug)
    except SwarmError:
        return False
