"""Live check that a session gets a seat cron text whole once, then one line per firing, and whole again after a
compaction and in a new session, asked of the installed code over an inbox held in memory."""

from typing import Any
from unittest.mock import MagicMock

TEXT = "Probe check (seat cron): " + "read the live figures and act on what is stale. " * 10


def _inbox(held: dict[str, dict[str, str]], session: str) -> Any:
    """An inbox whose every item was delivered to the session and confirmed by it."""

    def key(*parts: str) -> str:
        return ":".join(parts)

    def read(name: str, field: str) -> str | None:
        return held.get(name, {}).get(field)

    def write(name: str, field: str, value: str) -> None:
        held.setdefault(name, {})[field] = value

    def drop(name: str) -> None:
        held.pop(name, None)

    inbox: Any = MagicMock()
    inbox.session_id = session
    inbox.key.side_effect = key
    inbox.history.return_value = [{"state": "delivered", "session_id": session}, {"state": "confirmed"}]
    inbox.redis.hget.side_effect = read
    inbox.redis.hset.side_effect = write
    inbox.redis.delete.side_effect = drop
    return inbox


def once() -> bool:
    """Whether the first firing is whole and the second a shorter line naming the cron and the command for its text."""
    from scripts.inbox import cron_text
    from scripts.inbox.store import Item

    held: dict[str, dict[str, str]] = {}
    first, later = _inbox(held, "first"), _inbox(held, "later")

    def fired(inbox: Any, number: int, cron: bool = True) -> str:
        item = Item(f"m{number}", "probe", "slave@probe", TEXT, "delivered", 1, 1, scheduler_cron=cron)
        return cron_text.shown(inbox, item).text

    whole, line, mail = fired(first, 1), fired(first, 2), fired(first, 3, cron=False)
    occupant = fired(later, 4)
    cron_text.forget(first)
    again = fired(first, 5)
    named = "Probe check" in line and "agentihooks msg read m2" in line and len(line) < len(TEXT)
    return named and whole == mail == occupant == again == TEXT
