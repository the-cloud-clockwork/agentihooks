from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts.swarm_ledger.storage import read_prompt

Focus = tuple[Path, str, tuple[str, ...]]


@dataclass
class PromptRead:
    pending: Callable[[], Focus | None]
    binding: tuple[Path, str, str] | None = None
    focus: Focus | None = None
    state: dict[str, Any] | None = None
    intent: dict[str, Any] | Exception | None = None

    def gate(self, directory: Path, slug: str, name: str) -> dict[str, Any] | None:
        binding = directory, slug, name
        if self.binding != binding:
            focus = self.pending()
            self.focus = focus if focus and focus[:2] == (directory, slug) else None
            self.state, self.intent = read_prompt(directory, slug, name, self.focus[2] if self.focus else ())
            self.binding = binding
        return self.state

    def refocus(self, directory: Path, slug: str, keys: tuple[str, ...]) -> tuple[bool, dict[str, Any] | None]:
        shared = self.focus == (directory, slug, keys)
        if isinstance(self.intent, Exception):
            if shared:
                raise self.intent
            return False, None
        return shared, self.intent


CURRENT: ContextVar[PromptRead | None] = ContextVar("prompt_ledger_read", default=None)


@contextmanager
def one_prompt(pending: Callable[[], Focus | None]) -> Generator[None]:
    token = CURRENT.set(PromptRead(pending))
    try:
        yield
    finally:
        CURRENT.reset(token)
