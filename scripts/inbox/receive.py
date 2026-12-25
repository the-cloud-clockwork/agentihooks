from time import monotonic, sleep

from scripts.inbox.store import NOTIFY, InboxStore, Item

PAUSE_S = 1.0


def receive(store: InboxStore, me: str, timeout: float) -> list[Item]:
    deadline = monotonic() + timeout
    while (items := _listened(store, me, deadline)) is None:
        sleep(max(0.0, min(PAUSE_S, deadline - monotonic())))
    return items


def _listened(store: InboxStore, me: str, deadline: float) -> list[Item] | None:
    """The mail that came before deadline; None once the connection was cut, because what rang meanwhile is lost."""
    from scripts.inbox.cli import refuse_replaced
    from scripts.storage.errors import StoreGone, StoreSilent

    refuse_replaced(store, me)
    subscription = store.redis.pubsub()
    try:
        subscription.subscribe(NOTIFY)
        while True:
            if items := store.pending_mail(me):
                return items
            remaining = deadline - monotonic()
            if remaining <= 0:
                return []
            try:
                subscription.get_message(timeout=remaining)
            except (StoreGone, StoreSilent):
                return None
    finally:
        subscription.close()
