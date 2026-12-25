"""The order of the head events of a lane, by the time GitHub states for a push to dev or a pull request and the time the
receiver recorded a rerequested check. The newest one taken in is kept per repository, lane and pull request number at
`agentihooks-ci:order:<repository>|<lane>|<number>`, so a late repeat of an older event changes nothing."""

from typing import Any

from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.webhooks import RERUN, HeadEvent

__all__ = ["KEPT_MS", "ORDER", "late", "left_out", "taken"]

ORDER = f"{PREFIX}order:"
KEPT_MS = 7 * 86_400_000


def _key(event: HeadEvent, lane: str) -> str:
    return f"{ORDER}{event.repo}|{lane}|{event.pull_number}"


def late(client: Any, event: HeadEvent, lane: str) -> bool:
    """Return whether a newer event of the lane was taken in, or this same rerequest already was, which would grade its
    head again; an event with no time is never late."""
    if not event.sent_ms:
        return False
    newest = int(client.get(_key(event, lane)) or 0)
    return event.sent_ms < newest or (event.action == RERUN and event.sent_ms == newest)


def left_out(event: HeadEvent, lane: str) -> str:
    """Return the line a pass prints for a late event."""
    return f"left out {event.head} on {lane}: a newer event of its lane came before it"


def taken(client: Any, event: HeadEvent, lane: str) -> None:
    """Remember the time of an event the intake stored or closed, for as long as GitHub can send an older one again."""
    if event.sent_ms:
        client.set(_key(event, lane), event.sent_ms, px=KEPT_MS)
