"""Which connectors are installed, and the one behind a name once it passed the contract.

A package offers a connector as an entry point of the group ``agentihooks.connectors``: its name is the connector's
name and its value a class or a function that returns the connector when called with no argument.
"""

from __future__ import annotations

from functools import cache
from importlib.metadata import EntryPoint, entry_points

from hooks.common import log  # pyright: ignore[reportUnknownVariableType]
from hooks.connectors import contract
from hooks.connectors.attempt import attempt
from hooks.connectors.contract import Connector, ConnectorError
from hooks.connectors.project_rules import ProjectRules

GROUP = "agentihooks.connectors"
FIRST_PARTY = {"project-rules": f"{ProjectRules.__module__}:{ProjectRules.__qualname__}"}


def installed() -> dict[str, EntryPoint]:
    """Every connector by name; the package's own keep their names, and of two packages the first found keeps its."""
    found = {name: EntryPoint(name, value, GROUP) for name, value in FIRST_PARTY.items()}
    for point in entry_points(group=GROUP):
        found.setdefault(point.name, point)
    return found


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
