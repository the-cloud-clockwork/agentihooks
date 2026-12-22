from time import monotonic

from scripts.inbox.store import NOTIFY, InboxStore, Item


def receive(store: InboxStore, me: str, timeout: float) -> list[Item]:
    deadline = monotonic() + timeout
    while (items := _listened(store, me, deadline)) is None:
        pass
    return items


def _listened(store: InboxStore, me: str, deadline: float) -> list[Item] | None:
    """The mail that came before deadline; None once the subscription was cut, because what rang meanwhile is lost."""
    from redis.exceptions import RedisError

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
            except RedisError:
                return None
    finally:
        subscription.close()
