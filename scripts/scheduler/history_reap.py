from __future__ import annotations

import json
import logging
import math
import re
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from scripts.events.bus import StateConflict, StateEntry
from scripts.scheduler.model import FINISHED

if TYPE_CHECKING:
    from scripts.events.redis_state import RedisStateStore

_log = logging.getLogger(__name__)
BATCH_SIZE = 100
INTERVAL_S = 3600
UNSERVED_S = 7 * 86400
DELIVERY = re.compile(r"([0-9a-f]{32}):[0-9a-f]{32}")


def _rows(document: dict[str, Any]) -> list[dict[str, Any]]:
    return list(document.get("entries", {}).values())


def unserved(document: dict[str, Any], now: float) -> bool:
    """Whether no scheduler served the document for UNSERVED_S: one that did would have fired its overdue rows."""
    rows = _rows(document)
    states = {row["state"] for row in rows} - set(FINISHED)
    if states and not states & {"active", "pending"}:
        return False
    signs = [math.inf if row.get("due") is None else row["due"] for row in rows]
    signs += [document[key][at] for key, at in (("lease", "expires"), ("last_lease", "at")) if document.get(key)]
    return now - max(signs, default=0) >= UNSERVED_S


class HistoryReaper:
    """``siblings`` starts the names of the documents whose machines never come back once gone; empty names none."""

    def __init__(self, state: RedisStateStore, own: str, siblings: str) -> None:
        self.state = state
        self.own = own
        self.siblings = siblings
        self.next_scan = 0.0

    def run(self, now: float) -> None:
        if now < self.next_scan:
            return
        self.next_scan = now + INTERVAL_S
        try:
            spent = self._spent(now)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            _log.warning("scheduler history kept: a stored document does not read: %r", exc)
            return
        for entry in spent[:BATCH_SIZE]:
            with suppress(StateConflict):
                self.state.delete(entry.key, entry.revision)
        if len(spent) > BATCH_SIZE:
            self.next_scan = now

    def _spent(self, now: float) -> list[StateEntry]:
        """The marks are listed before the documents: a delivery's pending row is always written before its mark."""
        marks = self.state.matching("delivered.*")
        documents = [(entry, json.loads(entry.value or b"{}")) for entry in self.state.matching("*.entries")]
        pending = {row["pending"]["id"] for _, document in documents for row in _rows(document) if row.get("pending")}
        gone = [entry for entry, document in documents if self._sibling(entry.key) and unserved(document, now)]
        found = [(entry, DELIVERY.fullmatch(entry.value.decode())) for entry in marks]
        return gone + [entry for entry, delivery in found if delivery and delivery[1] not in pending]

    def _sibling(self, key: str) -> bool:
        return bool(self.siblings) and key.startswith(self.siblings) and key != self.own
