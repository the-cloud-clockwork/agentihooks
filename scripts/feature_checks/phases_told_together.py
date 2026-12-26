"""Fresh session check that phases closed in one pass reach the master in one message once ten minutes are over."""

from typing import Any
from unittest.mock import Mock, patch

from scripts.swarm import phases

SLUG, PHASES = "probe", 30


class _Values:
    """The value calls the phase notice makes, kept in this process."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.held.get(key)

    def set(self, key: str, value: str) -> None:
        self.held[key] = value

    def delete(self, key: str) -> None:
        self.held.pop(key, None)


def once() -> bool:
    """Whether thirty phases and one made to plan a thin task, closed in one pass, send nothing at once and one
    message that counts thirty after ten minutes."""
    ids = [*(f"p{n}" for n in range(PHASES)), "enhance-t"]
    doc: dict[str, Any] = {
        "phases": [{"id": name, "title": "Old work"} for name in ids],
        "tasks": [{"id": name.removeprefix("enhance-"), "phase": name, "state": "done"} for name in ids],
    }
    inbox, clock = Mock(), Mock(return_value=0)
    store = Mock(redis=_Values(), key=Mock(return_value="kept"))
    mail = Mock(inbox=inbox, master=f"master@{SLUG}")
    with patch.object(phases, "Mail", return_value=mail), patch.object(phases, "now_ms", clock):
        for change in phases.phase_changes(doc):
            if isinstance(change, phases.PhaseChange):
                phases.apply_change(inbox, store, SLUG, Mock(), change)
        phases.tell_done(inbox, store, SLUG)
        early = inbox.send.call_count
        clock.return_value = phases.COLLECT_MS
        phases.tell_done(inbox, store, SLUG)
        phases.tell_done(inbox, store, SLUG)
    sent = [str(call.args[2]) for call in inbox.send.call_args_list]
    return not early and len(sent) == 1 and f"{PHASES} phases are done" in sent[0]
