"""What a session is shown of a seat cron: the whole text once, then one line per firing that names it.

The stored item keeps its whole text. A record per session names the item that gave each text whole, and that item's
history says whether the session confirmed it, so a text that never arrived is given whole again.
"""

import hashlib
import textwrap
from dataclasses import replace

from scripts.inbox.store import CLOSED_LIFE_S, InboxStore, Item

NAME_CHARS = 80
LINE = (
    "Seat cron due now: {name}. This session already holds its text, which is unchanged: do now what it says. "
    "Whole text: agentihooks msg read {id}"
)


def _key(store: InboxStore) -> str:
    return store.key("cron-texts", store.session_id)


def _name(text: str) -> str:
    first = text.strip().splitlines()[0]
    return textwrap.shorten(first.partition(" (seat cron)")[0].partition(":")[0], NAME_CHARS, placeholder=" ...")


def _confirmed(store: InboxStore, item_id: str) -> bool:
    ours = False
    for entry in store.history(item_id):  # pyright: ignore[reportUnknownMemberType]
        state = entry.get("state")
        if state in ("pending", "delivered"):
            ours = entry.get("session_id") == store.session_id
        elif ours and state in ("confirmed", "read"):
            return True
    return False


def shown(store: InboxStore, item: Item) -> Item:
    """The item as the session of store sees it: a repeated seat cron text as one line, everything else as it is."""
    from scripts.storage.errors import StoreError

    if not (item.scheduler_cron and store.session_id):
        return item
    line = LINE.format(name=_name(item.text), id=item.id)
    if len(line) >= len(item.text):
        return item
    key, digest = _key(store), hashlib.sha256(item.text.encode()).hexdigest()
    try:
        whole = store.redis.hget(key, digest)
        if whole and whole != item.id and _confirmed(store, whole):
            return replace(item, text=line)
        store.redis.hset(key, digest, item.id)
        store.redis.expire(key, CLOSED_LIFE_S)
    except StoreError:
        return item
    return item


def forget(store: InboxStore) -> None:
    """Give the session of store every seat cron text whole once more, as after a compaction."""
    store.redis.delete(_key(store))
