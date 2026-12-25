"""The brain among the connectors: today's adapter in agentihooks answers for it until a connector of that name serves
a home. What is here goes with that adapter."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hooks.connectors.settings import settings

if TYPE_CHECKING:
    from hooks.connectors.host import Caller

NAME = "brain"


def served(caller: Caller | None = None) -> bool:
    """Whether a brain connector that loads serves this home, by default the home of the running session."""
    from hooks.context.doctrine_triggers import session_home

    if NAME not in settings(caller.home if caller else session_home()):
        return False
    from hooks.connectors import host

    return host.loads(NAME)


def status(caller: Caller) -> dict[str, Any]:
    if served(caller):
        from hooks.connectors import host

        return host.status(caller, NAME)
    from hooks.context.brain_adapter import get_status  # pyright: ignore[reportUnknownVariableType]

    return get_status()  # pyright: ignore[reportUnknownVariableType]


def refresh(caller: Caller) -> bool:
    """Read the brain again; whether that published anything new."""
    if served(caller):
        from hooks.connectors import contract, host

        said = host.ask(caller, contract.REFRESH, [NAME])
        return bool(said.texts or said.created)
    from hooks.context.brain_adapter import force_refresh

    return force_refresh()
