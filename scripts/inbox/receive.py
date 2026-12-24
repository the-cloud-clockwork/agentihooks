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
    from redis.exceptions import ConnectionError as RedisConnectionError
    from redis.exceptions import TimeoutError as RedisTimeout

    from scripts.inbox.cli import refuse_replaced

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
            except (RedisConnectionError, RedisTimeout):
                return None
    finally:
        subscription.close()
