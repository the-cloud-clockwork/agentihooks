"""Fresh session check that phases closed in one pass reach the master in one message once ten minutes are over."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.swarm import phases

SLUG, PHASES = "probe", 30


class _Hashes:
    """The hash calls the phase notice makes, kept in this process."""

    def __init__(self) -> None:
        self.kept: dict[str, dict[str, str]] = {}

    def hset(self, key: str, field: str, value: str) -> None:
        """Keep one field."""
        self.kept.setdefault(key, {})[field] = value

    def hdel(self, key: str, *fields: str) -> None:
        """Drop the fields."""
        for field in fields:
            self.kept.get(key, {}).pop(field, None)

    def hgetall(self, key: str) -> dict[str, str]:
        """Answer every field."""
        return dict(self.kept.get(key, {}))


def once() -> bool:
    """Whether thirty phases and one made to plan a thin task, closed in one pass, send nothing at once and one
    message that counts thirty after ten minutes."""
    ids = [*(f"p{n}" for n in range(PHASES)), "enhance-t"]
    doc: dict[str, Any] = {
        "phases": [{"id": name, "title": "Old work"} for name in ids],
        "tasks": [{"id": name.removeprefix("enhance-"), "phase": name, "state": "done"} for name in ids],
    }
    sent: list[str] = []
    clock = [0]
    inbox = SimpleNamespace(send=lambda _by, _to, text, **_: sent.append(text))
    store = SimpleNamespace(redis=_Hashes(), key=lambda *parts: ":".join(parts))
    ledger = SimpleNamespace(set_phase=lambda *_: None)
    mail = SimpleNamespace(inbox=inbox, master=f"master@{SLUG}")
    with patch.object(phases, "Mail", return_value=mail), patch.object(phases, "now_ms", lambda: clock[0]):
        for change in phases.phase_changes(doc):
            if isinstance(change, phases.PhaseChange):
                phases.apply_change(inbox, store, SLUG, ledger, change)
        phases.tell_done(inbox, store, SLUG)
        early = list(sent)
        clock[0] = phases.COLLECT_MS
        phases.tell_done(inbox, store, SLUG)
        phases.tell_done(inbox, store, SLUG)
    return not early and len(sent) == 1 and f"{PHASES} phases are done" in sent[0]
