"""Which operator ledger writes each agent has been shown, shared by the ledger hook, the ledger watch and the inbox.

Whichever path shows a write first marks it; the others skip it, so each write reaches each agent once.
"""

import contextlib
import os
from collections.abc import Callable, Iterable

from scripts.inbox.store import (
    MOVE_ATTEMPTS,
    OPERATOR,
    InboxError,
    InboxStore,
    Item,
    now_ms,
    owner_key,
    prefix,
    redelivery_ms,
)
from scripts.swarm.naming import NameRegistry

TTL_S = 30 * 24 * 3600
CLAIM_BATCH = 5
SEEN_ON_LEDGER = "already shown through the ledger"
UNSETTLED = "returned to pending: its seen mark kept changing"
UNCHECKED = "returned to pending: its seen mark could not be checked"
CLAIM_FAILED = "returned to pending: its claim hit a Redis error before it finished"


def write_ref(slug, event):
    return f"{slug}:{event['rev']}:{event.get('id') or event['kind'] + ' ' + event.get('target', '')}"


class SeenMarks:
    def __init__(self, redis):
        self.redis = redis

    @staticmethod
    def key(name: str, world: str | None = None) -> str:
        from scripts.hive import scope

        return f"{prefix(scope.member() if world is None else world)}:seen:{name}"

    def mark(self, name: str, ref: str) -> bool:
        """True when this call is the first to show the write to name; False while a delivery owner holds name."""
        from scripts.storage.errors import Changed

        names = NameRegistry(self.redis)
        for _ in range(MOVE_ATTEMPTS):
            with self.redis.pipeline() as pipe:
                try:
                    before = names.revisions(("alias", name))
                    if watched := names.watched("alias", name):
                        pipe.watch(*watched)
                    resolved = NameRegistry(pipe).resolve(name)
                    pipe.watch(owner_key(resolved))
                    added = 0
                    if pipe.get(owner_key(resolved)) is None:
                        pipe.multi()
                        pipe.sadd(self.key(resolved), ref)
                        pipe.expire(self.key(resolved), TTL_S)
                        added, _ = pipe.execute()
                    if names.revisions(("alias", name)) != before:
                        if added:
                            self.redis.srem(self.key(resolved), ref)
                        continue
                    return added == 1
                except Changed:
                    continue
        raise InboxError(f"the delivery owner of {name} changed meanwhile; run it again")

    def seen(self, name, ref):
        return bool(self.redis.sismember(self.key(NameRegistry(self.redis).resolve(name)), ref))

    def forget(self, name: str, ref: str, worlds: Iterable[str]) -> None:
        """Drop the mark that name was shown the write, in each hive world that can hold it."""
        resolved = NameRegistry(self.redis).resolve(name)
        for world in worlds:
            self.redis.srem(self.key(resolved, world), ref)

    def seen_many(self, pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
        if not pairs:
            return set()
        resolved = NameRegistry(self.redis).resolve_many(list(dict.fromkeys(name for name, _ in pairs)))
        with self.redis.pipeline(transaction=False) as pipe:
            for name, ref in pairs:
                pipe.sismember(self.key(resolved[name]), ref)
            rows = pipe.execute()
        return {pair for pair, shown in zip(pairs, rows) if shown}


def marks_for(slug, environ=None):
    """The marks store for a session working this swarm ledger, None for any other session or without Redis."""
    env = os.environ if environ is None else environ
    if not slug or env.get("AGENTIHOOKS_SWARM") != slug:
        return None
    try:
        from scripts.swarm.store import redis_client

        return SeenMarks(redis_client(env))
    except Exception:
        return None


def first_showing(marks, name, slug, events):
    """The events not yet shown to name, now marked shown; every event when the marks are unreachable."""
    if marks is None:
        return list(events)
    try:
        return [event for event in events if marks.mark(name, write_ref(slug, event))]
    except Exception:
        return list(events)


def from_operator(item: Item) -> bool:
    """Whether item is a message of the operator, not a notice the swarm's own controls send under that name."""
    if item.sender != OPERATOR or not item.fyi:
        return item.sender == OPERATOR
    from scripts.swarm.control_notifications import CONTROL_REF

    return not item.ref.startswith(CONTROL_REF)


def operator_first(waiting: list[Item]) -> list[Item]:
    return sorted(waiting, key=lambda item: not from_operator(item))


def claim(
    store: InboxStore,
    me: str,
    limit: int = CLAIM_BATCH,
    skip: dict[str, int] | None = None,
    choose: Callable[[list[Item]], list[Item]] = operator_first,
) -> list[Item]:
    """Deliver at most limit of the pending items across me, my seat and aliases that choose picks from them all, oldest
    first behind the operator's when it is not given, leaving out the ids in skip.

    Close ledger writes already shown; an item whose seen check fails returns to pending and joins skip for one
    redelivery window plus one wake window, so the wake ladder can escalate it between retries. A Redis or store
    error ends the batch: the items already checked are returned for showing and the item in flight goes back to
    pending, or stays delivered until the next redelivery when Redis refuses that too. A master that another one
    replaced claims nothing.
    """
    from scripts.storage.errors import StoreError
    from scripts.swarm import seat_fence

    if seat_fence.refusal(store.redis, me):
        return []
    skip = {} if skip is None else skip
    now, window = now_ms(), redelivery_ms()
    store.redeliver(now, window)
    hold = window + _wake_window_ms()
    for item_id in [item_id for item_id, at in skip.items() if now - at >= hold]:
        del skip[item_id]
    waiting = choose([item for item in store.pending_mail(me) if item.id not in skip])[:limit]
    shown: list[Item] = []
    flight: list[Item] = []
    try:
        _check_batch(store, me, waiting, skip, shown, flight)
    except (StoreError, InboxError):
        _release(store, me, flight)
    return shown


def _wake_window_ms() -> int:
    from scripts.inbox import wake

    return wake.window_ms(os.environ)


def _check_batch(
    store: InboxStore, me: str, waiting: list[Item], skip: dict[str, int], shown: list[Item], flight: list[Item]
) -> None:
    from scripts.storage.errors import StoreError

    marks = SeenMarks(store.redis)
    for item in filter(None, (store.deliver(item.id, me) for item in waiting)):
        flight[:] = [item]
        try:
            elsewhere = item.ref and _shown_elsewhere(marks, store, item, me)
        except InboxError:
            store.requeue(item.id, me, UNSETTLED)
            flight.clear()
            continue
        except StoreError:
            raise
        except Exception:
            store.requeue(item.id, me, UNCHECKED)
            flight.clear()
            leave_out(skip, item.id)
            continue
        if elsewhere:
            store.close(item.id, me, "done", SEEN_ON_LEDGER)
        else:
            shown.append(item)
        flight.clear()


def leave_out(skip: dict[str, int], item_id: str) -> None:
    """Leave item_id out of the claims that pass skip for one redelivery window plus one wake window from now."""
    skip[item_id] = now_ms()


def _release(store: InboxStore, me: str, items: list[Item]) -> None:
    from scripts.storage.errors import StoreError

    for item in items:
        with contextlib.suppress(StoreError, InboxError):
            store.requeue(item.id, me, CLAIM_FAILED)


def _shown_elsewhere(marks, store, item, me):
    return not marks.mark(me, item.ref) and not _delivered_before(store, item.id, me)


def _delivered_before(store, item_id, me):
    return sum(e.get("state") == "delivered" and e.get("by") == me for e in store.history(item_id)) > 1


def receiving_session(environ=None):
    from hooks.context.account_sessions import agent_pid
    from hooks.context.broadcast import get_active_sessions

    env = os.environ if environ is None else environ
    session_id = env.get("CLAUDE_CODE_SESSION_ID", "") or env.get("CODEX_THREAD_ID", "")
    if session_id:
        return session_id
    pid = agent_pid()
    return next((sid for sid, row in get_active_sessions().items() if row.get("pid") == pid), "")
