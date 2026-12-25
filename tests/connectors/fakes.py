"""A connector for tests: it says what the test gives it and remembers what it was asked."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from hooks.connectors.contract import Block, Event


@dataclass
class Fake:
    every: int = 3
    says: dict[str, Sequence[Block]] = field(default_factory=dict[str, Sequence[Block]])
    does: dict[str, Callable[[Event], Any]] = field(default_factory=dict[str, Callable[[Event], Any]])
    events: list[Event] = field(default_factory=list[Event])

    def _answer(self, event: Event) -> Any:
        self.events.append(event)
        step = self.does.get(event.name)
        return step(event) if step else self.says.get(event.name, [])

    def start(self, event: Event) -> Sequence[Block]:
        return self._answer(event)

    def prompt(self, event: Event) -> Sequence[Block]:
        return self._answer(event)

    def refresh(self, event: Event) -> Sequence[Block]:
        return self._answer(event)

    def compact(self, event: Event) -> None:
        self._answer(event)

    def status(self, event: Event) -> Mapping[str, Any]:
        return self._answer(event) or {"asked": len(self.events)}

    def asked(self, session: str = "") -> list[str]:
        return [event.name for event in self.events if session in ("", event.session)]
