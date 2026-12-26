import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from scripts.inbox import receive as inbox_wait
from scripts.inbox.store import InboxError, InboxStore, Item
from scripts.storage.errors import NotPermitted, StoreError, StoreGone, StoreSilent

RECEIVE = inbox_wait.receive


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    return InboxStore(StoreDouble())


def test_existing_mail_returns_without_claiming_it(store):
    from scripts.inbox.receive import receive

    item = store.send("sender", "master", "review work")
    assert receive(store, "master", 1) == [item]
    assert store.get(item.id).state == "pending"


def test_late_seat_mail_wakes_the_waiting_master(store, monkeypatch):
    from scripts.inbox.receive import receive

    store.seats.occupy("master@sw", "master", at=1)
    subscribed = threading.Event()
    subscription = store.redis.pubsub()
    original = subscription.subscribe

    def subscribe(*args):
        original(*args)
        subscribed.set()

    monkeypatch.setattr(subscription, "subscribe", subscribe)
    monkeypatch.setattr(store.redis, "pubsub", lambda: subscription)
    with ThreadPoolExecutor() as pool:
        waiting = pool.submit(receive, store, "master", 2)
        assert subscribed.wait(1)
        assert not waiting.done()
        store.send("sender", "another", "ignore me")
        item = store.send("sender", "master@sw", "please read this")
        assert waiting.result(timeout=2) == [item]
    assert not subscription.subscribed


def test_timeout_returns_no_mail_and_closes_subscription(store, monkeypatch):
    from scripts.inbox import receive

    subscription = store.redis.pubsub()
    monkeypatch.setattr(store.redis, "pubsub", lambda: subscription)
    times = iter([10, 10.5, 11])
    monkeypatch.setattr(receive, "monotonic", lambda: next(times))
    blocked = []

    def get_message(timeout):
        assert timeout == 0.5
        blocked.append(timeout)

    monkeypatch.setattr(subscription, "get_message", get_message)
    assert receive.receive(store, "master", 1) == []
    assert blocked == [0.5]
    assert not subscription.subscribed


def test_mail_arriving_during_subscribe_is_not_missed(store, monkeypatch):
    from scripts.inbox.receive import receive

    subscription = store.redis.pubsub()
    original = subscription.subscribe
    items = []

    def subscribe(*args):
        original(*args)
        items.append(store.send("sender", "master", "racing arrival"))

    monkeypatch.setattr(subscription, "subscribe", subscribe)
    monkeypatch.setattr(store.redis, "pubsub", lambda: subscription)
    assert receive(store, "master", 1) == items


def test_failed_subscription_is_closed(store, monkeypatch):
    from scripts.inbox.receive import receive

    subscription = store.redis.pubsub()
    closed = []

    def subscribe(*args):
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(subscription, "subscribe", subscribe)
    monkeypatch.setattr(subscription, "close", lambda: closed.append(True))
    monkeypatch.setattr(store.redis, "pubsub", lambda: subscription)
    with pytest.raises(RuntimeError, match="store unavailable"):
        receive(store, "master", 1)
    assert closed == [True]


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def broken(store, monkeypatch):
    """Every subscription runs act instead of waiting, on a clock that only a pause moves."""
    from scripts.inbox import receive

    clock, opened, pubsub = Clock(), [], store.redis.pubsub
    monkeypatch.setattr(receive, "monotonic", clock.monotonic)
    monkeypatch.setattr(receive, "sleep", clock.sleep)

    def running(act):
        def open_one():
            subscription = pubsub()
            opened.append(subscription)
            monkeypatch.setattr(subscription, "get_message", lambda timeout: act())
            return subscription

        monkeypatch.setattr(store.redis, "pubsub", open_one)
        return clock, opened

    return running


def test_a_wait_whose_subscription_was_cut_subscribes_again_and_reads_the_mailbox_again(store, broken):
    from scripts.inbox.receive import receive
    from scripts.storage.errors import StoreGone as RedisConnectionError

    items = []

    def cut():
        items.append(store.send("sender", "master", "sent while nobody listened"))
        raise RedisConnectionError("cut")

    clock, opened = broken(cut)
    assert receive(store, "master", 60) == items and len(items) == 1
    assert clock.slept == [1.0]
    assert [subscription.subscribed for subscription in opened] == [False, False]


@pytest.mark.parametrize("error", ["StoreGone", "StoreSilent"])
def test_a_connection_that_keeps_breaking_is_tried_once_a_second_until_the_deadline(store, broken, error):
    from scripts.inbox.receive import receive
    from scripts.storage import errors as exceptions

    def cut():
        raise getattr(exceptions, error)("cut")

    clock, opened = broken(cut)
    assert receive(store, "master", 3.5) == []
    assert clock.slept == [1.0, 1.0, 1.0, 0.5]
    assert len(opened) == 5


def test_a_refused_channel_reaches_the_caller_at_once(store, broken):
    from scripts.inbox.receive import receive
    from scripts.storage.errors import NotPermitted

    def refused():
        raise NotPermitted("this user has no permissions to access the channel")

    clock, opened = broken(refused)
    with pytest.raises(NotPermitted):
        receive(store, "master", 60)
    assert clock.slept == [] and [subscription.subscribed for subscription in opened] == [False]


@pytest.mark.parametrize("remaining", [0, -1])
def test_an_expired_wait_returns_an_empty_list_without_blocking(store, monkeypatch, remaining):
    from scripts.inbox import receive

    times = iter([0, 1 - remaining])
    monkeypatch.setattr(receive, "monotonic", lambda: next(times))
    subscription = store.redis.pubsub()
    monkeypatch.setattr(store.redis, "pubsub", lambda: subscription)
    blocked = []
    monkeypatch.setattr(subscription, "get_message", lambda **kw: blocked.append(kw))
    assert receive.receive(store, "master", 1) == []
    assert blocked == []


STEPS = ("refuse_replaced", "pubsub", "subscribe", "pending_mail")
Miss = Callable[[str, Callable[[int], None]], tuple[Clock, list[Any]]]


@pytest.fixture
def missed(store: InboxStore, monkeypatch: pytest.MonkeyPatch) -> Miss:
    """Runs act with the number of the try before one step of every try, on a clock that only a pause moves."""
    from scripts.inbox import cli, receive

    clock = Clock()
    opened: list[Any] = []
    pubsub = store.redis.pubsub
    holders: dict[str, Any] = {"refuse_replaced": cli, "pubsub": store.redis, "pending_mail": store}
    monkeypatch.setattr(receive, "monotonic", clock.monotonic)
    monkeypatch.setattr(receive, "sleep", clock.sleep)

    def running(step: str, act: Callable[[int], None]) -> tuple[Clock, list[Any]]:
        tries = iter(range(1, 100))

        def acting(real: Callable[..., Any]) -> Callable[..., Any]:
            def call(*args: Any) -> Any:
                act(next(tries))
                return real(*args)

            return call

        def open_one() -> Any:
            subscription = pubsub()
            opened.append(subscription)
            if step == "subscribe":
                monkeypatch.setattr(subscription, "subscribe", acting(subscription.subscribe))
            return subscription

        monkeypatch.setattr(store.redis, "pubsub", open_one)
        if step in holders:
            monkeypatch.setattr(holders[step], step, acting(getattr(holders[step], step)))
        return clock, opened

    return running


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("error", [StoreGone, StoreSilent])
@pytest.mark.parametrize("step", STEPS)
def test_a_step_the_store_missed_once_is_tried_again_and_its_mail_is_given_once(
    store: InboxStore, missed: Miss, step: str, error: type[StoreError]
) -> None:
    from scripts.inbox.receive import receive

    sent: list[Item] = []

    def miss(number: int) -> None:
        if number == 1:
            sent.append(store.send("sender", "master", "sent while the store was silent"))
            raise error("no answer")

    clock, opened = missed(step, miss)
    assert receive(store, "master", 60) == sent and len(sent) == 1
    assert store.get(sent[0].id).state == "pending"
    assert clock.slept == [1.0]
    assert not any(subscription.subscribed for subscription in opened)


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("error", [StoreGone, StoreSilent])
@pytest.mark.parametrize("step", STEPS)
def test_a_store_silent_to_the_end_is_named_at_the_deadline_and_never_read_as_no_mail(
    store: InboxStore, missed: Miss, step: str, error: type[StoreError]
) -> None:
    from scripts.inbox.receive import receive

    def miss(number: int) -> None:
        raise error(f"no answer to try {number}")

    clock, opened = missed(step, miss)
    with pytest.raises(error, match="no answer to try 5"):
        receive(store, "master", 3.5)
    assert clock.slept == [1.0, 1.0, 1.0, 0.5]
    assert not any(subscription.subscribed for subscription in opened)


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("step", STEPS)
def test_a_step_that_goes_unanswered_past_the_deadline_is_the_last_try(
    store: InboxStore, missed: Miss, step: str
) -> None:
    from scripts.inbox.receive import receive

    def outlast(number: int) -> None:
        clock.now += 61
        raise StoreSilent(f"no answer to try {number}")

    clock, _ = missed(step, outlast)
    with pytest.raises(StoreSilent, match="no answer to try 1"):
        receive(store, "master", 60)
    assert clock.slept == []


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("error", [InboxError, NotPermitted, RuntimeError])
@pytest.mark.parametrize("step", STEPS)
def test_any_other_error_of_a_step_reaches_the_caller_at_once_also_after_a_missed_answer(
    store: InboxStore, missed: Miss, step: str, error: type[Exception]
) -> None:
    from scripts.inbox.receive import receive

    def refuse(number: int) -> None:
        raise StoreSilent("no answer") if number == 1 else error("refused")

    clock, opened = missed(step, refuse)
    with pytest.raises(error, match="refused"):
        receive(store, "master", 60)
    assert clock.slept == [1.0]
    assert not any(subscription.subscribed for subscription in opened)


def ends_at_the_first_miss(store: InboxStore, me: str, timeout: float) -> list[Item]:
    return RECEIVE(store, me, 0)


def reads_a_silent_store_as_no_mail(store: InboxStore, me: str, timeout: float) -> list[Item]:
    try:
        return RECEIVE(store, me, timeout)
    except (StoreGone, StoreSilent):
        return []


@pytest.mark.feature("inbox-wait-tries-again")
@pytest.mark.parametrize("broken", [ends_at_the_first_miss, reads_a_silent_store_as_no_mail])
def test_the_check_fails_once_a_missed_answer_ends_the_wait_or_reads_as_no_mail(
    monkeypatch: pytest.MonkeyPatch, broken: Callable[[InboxStore, str, float], list[Item]]
) -> None:
    from scripts.feature_checks import inbox_wait_retry
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["inbox-wait-tries-again"] is inbox_wait_retry.goes_on
    assert inbox_wait_retry.goes_on() is True
    monkeypatch.setattr(inbox_wait, "receive", broken)
    assert inbox_wait_retry.goes_on() is False
