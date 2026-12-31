"""What a connector is: five methods that each take one event, and a number of tool calls between refreshes.

A connector returns blocks and never prints. It reads its own settings under its own names: agentihooks owns which
connectors a profile turns on, how often each refreshes and how much it may say.

Three methods are optional. ``stop`` takes the event of a turn that ended, in a job of its own, and answers nothing.
The shared MCP server asks for the other two: ``provider`` returns a FastMCP provider or server, ``proxy`` returns the
url or the client configuration of a server to forward to.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

START, PROMPT, REFRESH, COMPACT, STATUS = METHODS = ("start", "prompt", "refresh", "compact", "status")
STOP = "stop"
PROXY = "proxy"
FACETS = ("provider", PROXY)
SEVERITIES = ("info", "alert", "critical")
NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")


class ConnectorError(ValueError):
    """A connector that cannot be used, or an answer that breaks the contract."""


@dataclass(frozen=True)
class Cadence:
    every: int | None = None
    on_compact: bool = True
    max_chars: int = 4096

    def __post_init__(self) -> None:
        if self.every is not None and (type(self.every) is not int or self.every < 0):
            raise ConnectorError("every is a nonnegative integer or None")
        if type(self.on_compact) is not bool:
            raise ConnectorError("on_compact is a boolean")
        if type(self.max_chars) is not int or self.max_chars < 0:
            raise ConnectorError("max_chars is a nonnegative integer")


@dataclass(frozen=True)
class Event:
    """One moment of one session.

    ``state`` is what this connector kept for this session: JSON values it may change, saved after the call.
    ``transcript`` and ``message``, the file of the conversation and its last words, come with a stop alone; a stop
    gets no state.
    """

    name: str
    session: str
    cwd: str
    target: str
    prompt: str = ""
    state: dict[str, Any] = field(default_factory=dict[str, Any])
    transcript: str = ""
    message: str = ""


@dataclass(frozen=True)
class Block:
    """Text for the session itself."""

    text: str
    title: str = ""
    severity: str = "info"
    channel: str = ""

    def __post_init__(self) -> None:
        for part in (self.text, self.title):
            if not isinstance(part, str):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ConnectorError("text and title of a block are strings")
            part.encode()
        if self.channel and (not NAME.fullmatch(self.channel)):
            raise ConnectorError("channel is lower case words joined by a dash")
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


def cadence(connector: object) -> Cadence:
    from hooks.connectors.attempt import attempt

    offered = getattr(connector, "cadence", None)
    if offered is None:
        every = cast(int, getattr(connector, "every", 0))
        return Cadence(every=every, on_compact=every > 0)
    outcome = attempt(offered)
    if outcome.fault or not isinstance(outcome.answer, Cadence):
        raise ConnectorError(f"cadence does not return Cadence: {outcome.fault or 'wrong value'}")
    return outcome.answer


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
    if getattr(connector, "cadence", None) is None and (
        not isinstance(every, int) or isinstance(every, bool) or every < 0
    ):
        found.append("every is not a number of tool calls, 0 for never")
    event = Event(START, "", "", "")
    found += [
        f"{method} is not a method that takes one event"
        for method in (*METHODS, *([STOP] if getattr(connector, STOP, None) is not None else []))
        if not _takes(getattr(connector, method, None), event)
    ]
    offered = [facet for facet in (*FACETS, "cadence") if getattr(connector, facet, None) is not None]
    found += [
        f"{facet} is not a method without arguments" for facet in offered if not _takes(getattr(connector, facet))
    ]
    if "cadence" in offered and _takes(getattr(connector, "cadence")):
        try:
            cadence(connector)
        except ConnectorError as exc:
            found.append(str(exc))
    return found


def blocks(answer: object) -> list[Block]:
    """The blocks of an answer, refusing one that is not a sequence of them."""
    if isinstance(answer, (list, tuple)):
        given = cast("Sequence[object]", answer)
        found = [block for block in given if isinstance(block, Block)]
        if len(found) == len(given):
            return found
    raise ConnectorError("the answer is not a sequence of blocks")
