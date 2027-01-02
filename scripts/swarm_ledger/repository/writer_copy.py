from collections.abc import Callable
from functools import partial
from sqlite3 import Connection
from typing import Any, cast

from . import refresh, tracked
from .entry import Entry, thawed
from .events import read_events
from .fragments import Fragment, document, replaced

PENDING = object()


def written(
    state: dict, previous: Fragment | None, bindings: list[Callable[[], None]] | None = None
) -> tuple[Fragment, dict]:
    fragment, writer = detached(document(state, previous), previous, state, bindings)
    meta = fragment.parts.get("_meta")
    stamps = meta.parts.get("stamps") if meta is not None and isinstance(meta.parts, dict) else None
    if stamps is not None and isinstance(stamps.parts, dict):
        writer["_meta"]["stamps"] = dict(stamps.value)
    return fragment, writer


def refreshed(
    connection: Connection, slug: str, cached: Entry, paths: set[str]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    ahead = refresh.read_ahead(connection, slug, paths)
    state = refresh.refreshed(connection, slug, cached.state, paths, ahead)
    writer = cached.take()
    if state is None or writer is None:
        return state, None
    writer = refresh.refreshed(connection, slug, writer, paths, ahead)
    if writer is not None and "events" in writer["_meta"]:
        writer["_meta"]["events"] = read_events(connection, slug, writer["_meta"]["events"])
    return state, writer


def detached(
    fragment: Fragment, previous: Fragment | None, value: object, bindings: list[Callable[[], None]] | None = None
) -> tuple[Fragment, object]:
    if fragment is previous:
        return fragment, value
    if fragment.parts is None:
        if tracked.held(value) is fragment:
            return fragment, value
        stored = Fragment(thawed(fragment.value), signature=fragment.signature)
        return stored, tracked.bound(stored) if bindings is None else PENDING
    old = previous.parts if previous is not None and type(previous.parts) is type(fragment.parts) else None
    if isinstance(fragment.parts, dict):
        own = cast(dict[str, Fragment], fragment.parts)
        known = cast(dict[str, Fragment], old or {})
        held = cast(dict[str, object], value)
        changed = replaced(own, known)
        parts, values, writer = dict(own), dict(cast(dict[str, object], fragment.value)), dict(held)
        for key in list(own) if changed is None else changed:
            part, writer[key] = detached(parts[key], known.get(key), held[key], bindings)
            queue_binding(writer, key, part, bindings)
            parts[key], values[key] = part, part.value
        return Fragment(values, parts), writer
    known = old or ()
    pairs = [
        detached(part, known[index] if index < len(known) else None, item, bindings)
        for index, (part, item) in enumerate(zip(fragment.parts, value))
    ]
    parts = tuple(pair[0] for pair in pairs)
    items = [pair[1] for pair in pairs]
    for index, part in enumerate(parts):
        queue_binding(items, index, part, bindings)
    return Fragment([part.value for part in parts], parts), items


def bind(writer: Any, key: Any, fragment: Fragment) -> None:
    writer[key] = tracked.bound(fragment)


def queue_binding(writer: Any, key: Any, fragment: Fragment, bindings: list[Callable[[], None]] | None) -> None:
    if writer[key] is PENDING:
        assert bindings is not None
        bindings.append(partial(bind, writer, key, fragment))
