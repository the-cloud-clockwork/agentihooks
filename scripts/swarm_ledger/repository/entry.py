import json
from collections.abc import Iterable
from typing import cast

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


def writing(document: Fragment) -> dict[str, object]:
    parts = cast(dict[str, Fragment], document.parts)
    meta = {
        key: dict(cast(dict[str, object], part.value)) if key == "stamps" else copied(part)
        for key, part in cast(dict[str, Fragment], parts["_meta"].parts).items()
    }
    return {key: meta if key == "_meta" else copied(part) for key, part in parts.items()}


class Entry:
    """One ledger as last stored: its generation, canonical text, a parsed copy callers only read, views of it and
    the private copy the write that stored it left for the next write."""

    def __init__(self, generation, text, state, fragments=None, writer=None):
        self.generation, self._text, self.state, self.views = generation, text, state, {}
        self.fragments, self.writer = fragments, writer

    @property
    def text(self) -> str:
        return encoded(self.fragments) if self._text is None else self._text

    @property
    def pieces(self) -> Iterable[str]:
        """The canonical text in pieces: one per stored part, or the one text the entry was made with."""
        return pieces(self.fragments) if self._text is None else (self._text,)

    def mutable(self) -> dict:
        return thawed(self.state)

    def for_write(self) -> dict:
        """The writer copy the write that stored this entry left, once; otherwise a fresh copy sharing stamp records."""
        writer, self.writer = self.writer, None
        if writer is not None:
            return writer
        if self.fragments is not None:
            return writing(cast(Fragment, self.fragments))
        meta = {key: value.copy() if key == "stamps" else thawed(value) for key, value in self.state["_meta"].items()}
        return {key: meta if key == "_meta" else thawed(value) for key, value in self.state.items()}
