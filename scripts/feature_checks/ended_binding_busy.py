"""Live check that a sweep of ended Codex launches leaves the one row whose claim is busy for the next pass and removes
the others, played by the installed code over rows held in memory."""

import json
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG = "probe"
ROWS = ("first", "busy", "last")


def deferred() -> bool:
    """Whether the first sweep removes two of three rows past the busy one and the next sweep removes that one."""
    from scripts.codex_session.binding import ENDPOINTS, EXITED, RECORDS, BindingStore, TransportRecord
    from scripts.inbox.receipts import InboxContention

    rows = {
        name: json.dumps(
            asdict(TransportRecord(name, 1, f"{name}@{SLUG}", name, SLUG, f"unix:///{name}", state=EXITED))
        )
        for name in ROWS
    }
    busy = {"busy"}

    def key(_: str, part: str) -> str:
        return part

    def stored(part: str) -> list[str]:
        tables: dict[str, list[str]] = {RECORDS: list(rows.values()), ENDPOINTS: list(ROWS)}
        return tables.get(part, [])

    def delete(_: str, *names: str) -> None:
        for name in names:
            del rows[name]

    def release(_: BindingStore, slug: str, record: TransportRecord) -> None:
        if record.execution_id in busy:
            raise InboxContention("busy")

    client = Mock(hvals=Mock(side_effect=stored), hdel=Mock(side_effect=delete))
    bindings = BindingStore(cast(Any, SimpleNamespace(redis=client, key=key, listed=Mock(return_value=set[str]()))))
    with patch.object(BindingStore, "release", release):
        try:
            removed, left = bindings.sweep_ended(SLUG, 1), set(rows)
        except InboxContention:
            return False
        busy.clear()
        return (removed, left) == (2, {"busy"}) and bindings.sweep_ended(SLUG, 2) == 1 and not rows
