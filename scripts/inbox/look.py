"""What an inbox reader knows between two looks, so that a look with no news asks the records one question.

A full look claims the mail that waits. Until something it depends on changes, a message for the reader rings, an item
falls due for redelivery or FULL_EVERY_S end, no other full look can find more.
"""

import math
import time
from collections.abc import Iterable
from typing import Any

from scripts.inbox.seats import is_seat
from scripts.inbox.store import InboxStore, now_ms, redelivery_ms  # pyright: ignore[reportUnknownVariableType]
from scripts.storage.errors import StoreError
from scripts.swarm import naming
from scripts.swarm.store import MASTER

FULL_EVERY_S = 60.0


class Look:
    def __init__(self, store: InboxStore, me: str) -> None:
        self._store, self._me = store, me
        self._keys: list[str] = []
        self._addresses = {me}
        self._after, self._due = 0, -math.inf
        self._quiet = False

    def news(self) -> bool:
        """Whether a full look is due. The question comes before that look reads, so the next one names every change that
        look came too early for. A timed one asks from the start again, for records that were put back from a copy."""
        if time.monotonic() >= self._due:
            self._quiet, self._after = False, 0
        moved, self._after = self._store.redis.moved(self._keys, self._after)
        self._quiet = self._quiet and not moved
        return not self._quiet

    def rung(self) -> None:
        """Have the next look be a full one."""
        self._quiet = False

    def follow(self, held: Iterable[str], pause_s: float, keys: Iterable[str] = ()) -> list[str]:
        store = self._store
        addresses = store.reached([self._me])[self._me]
        name, seat = addresses[0], next((address for address in addresses if is_seat(address)), "")
        pools = [store.pool.key(seat.partition("@")[2])] if seat and naming.lane_of(name) == MASTER else []
        self._addresses = {self._me, *addresses}
        self._keys = [
            *(store.key("pending", address) for address in addresses),
            *store.seats.keys_of(name, seat),
            *store.names.watched("alias", self._me),
            *store.names.watched("aliases-of", name),
            *(store.key("item", item_id) for item_id in held),
            *pools,
            *keys,
        ]
        self._due = time.monotonic() + FULL_EVERY_S - pause_s
        self._quiet = True
        return pools

    def read(self, waited: bool, held: Iterable[str], pause_s: float) -> None:
        """Take over from a full look that ended. While mail still waited in it, or the pool of a master holds items, time
        alone can free some, so the next look is a full one too. held names the items whose state the reader follows,
        and pause_s is how long it waits between two looks.
        """
        if waited:
            return
        pools = self.follow(held, pause_s)
        if any(self._store.redis.zcard(pool) for pool in pools):
            self.rung()
            return
        now, window = now_ms(), redelivery_ms()
        due_ms = min(self._store.oldest_delivered() or now, now) + window - now
        self._due = min(self._due, time.monotonic() + due_ms / 1000)

    def wait(self, bell: Any, pause_s: float) -> None:
        """Listen for at most pause_s; a ring for one of the reader's addresses ends the wait and asks for a full
        look. So does a cut, which loses the rings that come before the next subscription."""
        ends = time.monotonic() + pause_s
        while (left := ends - time.monotonic()) > 0:
            try:
                heard = bell.get_message(timeout=left)
            except StoreError:
                self.rung()
                raise
            if heard is None:
                return
            if heard["type"] == "message" and (not self._quiet or heard["data"] in self._addresses):
                return self.rung()


def look_for(store: InboxStore, me: str) -> Look | None:
    """None for a login that may not ask what moved: its reader looks at everything each time."""
    try:
        from scripts.inbox.record_client import StoreClient
    except ModuleNotFoundError:
        return None
    client = store.redis
    return Look(store, me) if isinstance(client, StoreClient) and client.tells_moves else None
