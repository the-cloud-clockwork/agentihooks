"""What a connector is: five methods that each take one event, and a number of tool calls between refreshes.

A connector returns blocks and never prints. It reads its own settings under its own names: agentihooks owns which
connectors a profile turns on, how often each refreshes and how much it may say.

Two methods are optional, and the shared MCP server asks for them: ``provider`` returns a FastMCP provider or server,
``proxy`` returns the url or the client configuration of a server to forward to.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

START, PROMPT, REFRESH, COMPACT, STATUS = METHODS = ("start", "prompt", "refresh", "compact", "status")
PROVIDER, PROXY = FACETS = ("provider", "proxy")
SEVERITIES = ("info", "alert", "critical")
NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")


class ConnectorError(ValueError):
    """A connector that cannot be used, or an answer that breaks the contract."""


@dataclass(frozen=True)
class Event:
    """One moment of one session.

    ``state`` is what this connector kept for this session: JSON values it may change, saved after the call.
    """

    name: str
    session: str
    cwd: str
    target: str
    prompt: str = ""
    state: dict[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class Block:
    """Text for the session itself, or, with a channel, for every session subscribed to that channel.

    The blocks one event returns for a channel replace what the connector published there before, and an empty text
    clears it. An event that returns none for a channel leaves it as it is.
    """

    text: str
    title: str = ""
    severity: str = "info"
    channel: str = ""
    ttl: int = 0

    def __post_init__(self) -> None:
        for part in (self.text, self.title, self.channel):
            if not isinstance(part, str):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ConnectorError("text, title and channel of a block are strings")
            part.encode()
        if type(self.ttl) is not int or self.ttl < 0:
            raise ConnectorError("ttl of a block is a number of seconds")
        if self.severity not in SEVERITIES:
            raise ConnectorError(f"severity {self.severity!r} is not one of {', '.join(SEVERITIES)}")

    @property
    def message(self) -> str:
        return f"[{self.title}]\n{self.text}" if self.title and self.text else self.text


class Connector(Protocol):
    every: int

    def start(self, event: Event) -> Sequence[Block]: ...

    def prompt(self, event: Event) -> Sequence[Block]: ...

    def refresh(self, event: Event) -> Sequence[Block]: ...

    def compact(self, event: Event) -> None: ...

    def status(self, event: Event) -> Mapping[str, Any]: ...


def _takes(method: object, *given: object) -> bool:
    if not callable(method) or inspect.iscoroutinefunction(method):
        return False
    try:
        inspect.signature(method).bind(*given)
    except (TypeError, ValueError):
        return False
    return True


def faults(name: str, connector: object) -> list[str]:
    """Every way the object breaks the contract, none when it is a connector."""
    found = [] if NAME.fullmatch(name) else [f"name {name!r} is not lower case words joined by a dash"]
    every: object = getattr(connector, "every", None)
    if not isinstance(every, int) or isinstance(every, bool) or every < 0:
        found.append("every is not a number of tool calls, 0 for never")
    event = Event(START, "", "", "")
    found += [
        f"{method} is not a method that takes one event"
        for method in METHODS
        if not _takes(getattr(connector, method, None), event)
    ]
    offered = [facet for facet in FACETS if getattr(connector, facet, None) is not None]
    return found + [
        f"{facet} is not a method without arguments" for facet in offered if not _takes(getattr(connector, facet))
    ]


def blocks(answer: object) -> list[Block]:
    """The blocks of an answer, refusing one that is not a sequence of them."""
    if isinstance(answer, (list, tuple)):
        given = cast("Sequence[object]", answer)
        found = [block for block in given if isinstance(block, Block)]
        if len(found) == len(given):
            return found
    raise ConnectorError("the answer is not a sequence of blocks")
