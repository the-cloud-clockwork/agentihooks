"""Which mail ends with the holder of its seat: a notice whose next one comes by itself, and an item of a cron once that
cron sent a newer one. Everything else asks something of the seat and waits for its next holder."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from scripts.inbox.seats import is_seat

if TYPE_CHECKING:
    from scripts.inbox.store import InboxStore, Item

CODE = frozenset({"swarm", "ledger", "doctor-timer"})
SENDERS = CODE | {"tick", "dispatcher"}
HANDOFF_REF = "master-handoff:"


def repeats(item: "Item") -> bool:
    """Whether the item is a notice of the swarm's own code, its tick or its dispatcher. The handoff of a retired master
    travels in a code item and is none: its text lives nowhere else."""
    code = not item.scheduler_cron and item.sender.partition("@")[0] in SENDERS
    return code and not item.ref.startswith(HANDOFF_REF)


def _cron(item: "Item") -> tuple[str, str] | None:
    """The owner and text a cron repeats at every firing, None for any other item."""
    return (item.sender, item.text) if item.scheduler_cron else None


def replaced(items: Iterable["Item"]) -> list["Item"]:
    """The cron items that a newer item of the same cron follows."""
    crons = sorted((item for item in items if _cron(item)), key=lambda item: (item.created_at, item.sequence))
    newest = {_cron(item): item.id for item in crons}
    return [item for item in crons if newest[_cron(item)] != item.id]


def replace_older(inbox: "InboxStore", sent: "Item") -> None:
    """Close the open items the cron of ``sent`` left at the seat that now holds it, in every world."""
    held = inbox.find(sent.id, "the scheduler")
    if held is None or not is_seat(held.address):
        return
    for world in inbox.worlds():
        for item in world.open_items(held.address):
            if item.id != sent.id and _cron(item) == _cron(sent):
                world.settle(item.id, item.sender, "done", f"replaced by {sent.id}, the newer item of the same cron")
