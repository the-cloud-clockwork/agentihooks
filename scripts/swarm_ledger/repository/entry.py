import json
import threading
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from typing import Any, cast

from .fragments import Fragment, encoded, pieces
from .rows import encode
from .tracked import DICTS, LISTS, SCALARS, copied


def thawed(value: object) -> object:
    """A fresh copy of value with the containers and keys a JSON round trip would give, sharing immutable scalars."""
    kind = type(value)
    if kind in LISTS:
        return [thawed(item) for item in cast(list[object], value)]
    if kind in DICTS and all(type(key) is str for key in cast(dict[object, object], value)):
        return {key: thawed(item) for key, item in cast(dict[str, object], value).items()}
    if kind in SCALARS:
        return value
    return json.loads(encode(value))


def writing(document: Fragment, earlier: dict[str, Any] | None = None) -> dict[str, Any]:
    """A private copy of the stored ledger for one write, keeping what no write changed in an earlier copy."""
    parts = cast(dict[str, Fragment], document.parts)
    known: dict[str, Any] = earlier or {"_meta": {}}
    meta = {
        key: dict(cast(dict[str, object], part.value)) if key == "stamps" else copied(part, known["_meta"].get(key))
        for key, part in cast(dict[str, Fragment], parts["_meta"].parts).items()
    }
    return {key: meta if key == "_meta" else copied(part, known.get(key)) for key, part in parts.items()}


class Entry:
    """One ledger as last stored: its generation, canonical text, a parsed copy callers only read, views of it and
    the private copy the write that stored it left for the next write."""

    def __init__(
        self,
        generation: int,
        text: str | None,
        state: Any,
        fragments: Any = None,
        writer: dict[str, Any] | None = None,
        bindings: list[Callable[[], None]] | None = None,
        relations: tuple[dict[str, Any], set[Any]] | None = None,
    ) -> None:
        self.generation, self._text, self.state = generation, text, state
        self.views: dict[Any, Any] = {}
        self.fragments, self.writer, self.relations = fragments, writer, relations
        self.bindings = [] if bindings is None else bindings
        self.making, self.out = threading.Lock(), False

    @property
    def text(self) -> str:
        return encoded(self.fragments) if self._text is None else self._text

    @property
    def pieces(self) -> Iterable[str]:
        """The canonical text in pieces: one per stored part, or the one text the entry was made with."""
        return pieces(self.fragments) if self._text is None else (self._text,)

    def mutable(self) -> dict:
        return thawed(self.state)

    def fresh(self) -> dict[str, Any]:
        """A private copy of the stored ledger sharing stamp records."""
        if self.fragments is not None:
            return writing(cast(Fragment, self.fragments))
        meta = {key: value.copy() if key == "stamps" else thawed(value) for key, value in self.state["_meta"].items()}
        return {key: meta if key == "_meta" else thawed(value) for key, value in self.state.items()}

    @property
    def unready(self) -> bool:
        """Whether the next write finds no writer copy here and none is out that comes back or has a successor."""
        return self.writer is None and not self.out

    def prepare(self) -> None:
        """Make the writer copy ahead of the next write when this entry is unready."""
        with self.making:
            for binding in self.bindings:
                binding()
            self.bindings.clear()
            if self.unready:
                self.writer = self.fresh()

    def take(self) -> dict[str, Any] | None:
        """The writer copy, once, waiting for one in the making."""
        with self.making:
            self.out = True
            writer, self.writer = self.writer, None
        return writer

    def for_write(self) -> dict[str, Any]:
        """The writer copy this entry holds, once; otherwise a fresh copy."""
        writer = self.take()
        return self.fresh() if writer is None else writer

    @contextmanager
    def lent(self) -> Generator[dict[str, Any]]:
        """The writer copy for one write; a write that raises gives it back equal to the stored ledger."""
        state = self.for_write()
        meta = state["_meta"]
        try:
            yield state
        except BaseException:
            self.writer = writing(cast(Fragment, self.fragments), {**state, "_meta": meta})
            self.out = False
            raise
