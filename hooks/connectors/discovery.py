"""Which connectors are installed, and the one behind a name once it passed the contract.

A package offers a connector as an entry point of the group ``agentihooks.connectors``: its name is the connector's
name and its value a class or a function that returns the connector when called with no argument.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors import contract
from hooks.connectors.attempt import attempt
from hooks.connectors.contract import Connector, ConnectorError

GROUP = "agentihooks.connectors"


def installed() -> dict[str, EntryPoint]:
    found: dict[str, EntryPoint] = {}
    for point in entry_points(group=GROUP):
        found.setdefault(point.name, point)
    return found


def spelled(name: str, named: Mapping[str, object]) -> str:
    """The name under which a home names this connector: a package may offer one connector under two names."""
    points = installed()
    if name in named or name not in points:
        return name
    return next((own for own in named if own in points and points[own].value == points[name].value), name)


@cache
def load(name: str) -> Connector:
    """The connector of this name, made once per process; ConnectorError says why there is none."""
    points = installed()
    if name not in points:
        raise ConnectorError(f"no connector {name!r} is installed; installed: {', '.join(sorted(points))}")

    def make() -> Connector:
        connector: Connector = points[name].load()()
        return connector

    made = attempt(make)
    if made.answer is None:
        log("connector did not load", {"connector": name, "fault": made.fault, "detail": made.detail})
        raise ConnectorError(f"connector {name!r} does not load: {made.fault or 'it returned nothing'}")
    if broken := contract.faults(name, made.answer):
        raise ConnectorError(f"connector {name!r} breaks the contract: {'; '.join(broken)}")
    return made.answer


def discover(profile_dirs: list[tuple[str, Path]], environ: Mapping[str, str] | None = None) -> dict[str, Connector]:
    from hooks.connectors.settings import selected
    from hooks.context.profile_chain import connectors

    found: dict[str, Connector] = {}
    for name in selected(connectors(profile_dirs), os.environ if environ is None else environ):
        try:
            found[name] = load(name)
        except ConnectorError as exc:
            log("connector left out", {"connector": name, "reason": str(exc)})
    return found
