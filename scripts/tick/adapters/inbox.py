"""Inbox port adapter: the tick's inbox tools over the durable inbox store, each call admitted only while its deadline holds."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts.tick.deadline import Deadline

if TYPE_CHECKING:
    from scripts.inbox.store import InboxStore

__all__ = ["StoreInbox"]


def notify_pass_budget(redis: Any, slug: str, text: str, notice: str) -> None:
    from scripts.inbox.store import DuplicateItem, InboxStore

    try:
        InboxStore(redis).send("swarm", f"master@{slug}", text, fyi=True, item_id=notice)
    except DuplicateItem:
        pass


@dataclass(frozen=True)
class StoreInbox:
    store: "InboxStore"
    sender: str

    def read(self, address: str, *, deadline: Deadline) -> object:
        deadline.live()
        return self.store.inbox(address)

    def send(
        self, address: str, body: str, *, deadline: Deadline, ref: str = "", fyi: bool = False, item_id: str = ""
    ) -> object:
        """Send ``body`` to ``address`` as the tick, under ``ref`` and marked information only when ``fyi``; a given
        ``item_id`` writes the item at most once, a repeat answering the item the store already holds."""
        deadline.live()
        if not item_id:
            return self.store.send(self.sender, address, body, ref=ref, fyi=fyi)
        from scripts.inbox.store import DuplicateItem

        try:
            return self.store.send(self.sender, address, body, ref=ref, fyi=fyi, item_id=item_id)
        except DuplicateItem:
            return self.store.locate(item_id)

    def close(self, item_id: str, outcome: str, detail: str = "", *, deadline: Deadline) -> object:
        """Close an item with the outcome kind and its detail; the store refuses a bare done on a work item."""
        deadline.live()
        return self.store.close(item_id, self.sender, outcome, detail)

    def settle_exit(self, name: str, seat: str, exit_text: str, *, deadline: Deadline) -> object:
        """Settle the open items of the agent ``name`` leaving, moving them to ``seat`` when it goes on."""
        from scripts.inbox.exits import settle  # pyright: ignore[reportUnknownVariableType]

        deadline.live()
        return settle(self.store, name, seat, exit_text)
