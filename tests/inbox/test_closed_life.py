import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import auth
from scripts.inbox import closed_life, relay
from scripts.inbox import store as inbox_store
from scripts.inbox.store import (
    CLOSED_LIFE_S,
    ENDING,
    ITEM_KEYS,
    SWEEP_EVERY_MS,
    DuplicateItem,
    Gone,
    InboxStore,
    now_ms,
)
from scripts.swarm.sooner import Sooner

pytestmark = pytest.mark.unit

WINDOW = 300_000


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture(autouse=True)
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(closed_life, "PAUSE_S", 0, raising=False)


@pytest.fixture
def store(redis: Any) -> InboxStore:
    return InboxStore(redis)


def lives(store: InboxStore, item_id: str) -> list[int]:
    return [store.redis.ttl(store.key(kind, item_id)) for kind in ITEM_KEYS]


def whole(life: int) -> bool:
    return CLOSED_LIFE_S - 60 < life <= CLOSED_LIFE_S


def ended(store: InboxStore, *item_ids: str) -> None:
    """The life of these closed items ran out: Redis removed their keys and the sweep is due."""
    for item_id in item_ids:
        store.redis.delete(*(store.key(kind, item_id) for kind in ITEM_KEYS))


def after_life() -> int:
    return now_ms() + CLOSED_LIFE_S * 1000 + 1


def close(store: InboxStore, address: str = "bob", item_id: str = "") -> str:
    item = store.send("alice", address, "hi", item_id=item_id)
    store.close(item.id, address, "done", "it is merged")
    return item.id


@pytest.mark.feature("inbox-closed-life")
@pytest.mark.parametrize(
    "finish",
    [
        lambda s, i: s.close(i, "bob", "done", "it is merged"),
        lambda s, i: s.close(i, "bob", "handoff", "carol"),
        lambda s, i: s.withdraw(i, "swarm", "the agent left"),
    ],
)
def test_a_closed_item_its_history_and_its_entry_live_seven_days(store: InboxStore, finish: Any) -> None:
    item = store.send("alice", "bob", "hi")
    store.about(item.id, "tasks/t-1")
    assert lives(store, item.id) == [-1, -1, -1]
    store.read(item.id, "bob")
    assert lives(store, item.id) == [-1, -1, -1]
    finish(store, item.id)
    assert all(whole(life) for life in lives(store, item.id))


@pytest.mark.feature("inbox-closed-life")
def test_the_sweep_empties_the_indexes_of_a_mailbox_nobody_reads(store: InboxStore, capsys: Any) -> None:
    gone = [close(store) for _ in range(3)]
    kept = store.send("alice", "bob", "still open")
    store.open_items("bob")
    ended(store, *gone)
    store.redeliver(after_life(), WINDOW)
    assert store.redis.zrange(store.key("address", "bob"), 0, -1) == [kept.id]
    assert store.redis.get(store.key("open-size", "bob")) == "1"
    assert store.redis.zcard(store.key(ENDING)) == 0
    assert [item.id for item in store.open_items("bob")] == [kept.id]
    assert capsys.readouterr().err == ""


@pytest.mark.feature("inbox-closed-life")
def test_the_sweep_keeps_an_item_that_still_has_a_record(store: InboxStore) -> None:
    item_id = close(store)
    store.redeliver(after_life(), WINDOW)
    assert store.redis.zrange(store.key("address", "bob"), 0, -1) == [item_id]
    assert store.redis.zscore(store.key(ENDING), f"{item_id}\nbob") > after_life()


@pytest.mark.feature("inbox-closed-life")
def test_a_pass_within_ten_minutes_of_a_sweep_reads_no_ending_index(store: InboxStore) -> None:
    from scripts.storage.errors import StoreRefused

    swept_at = now_ms()
    store.redeliver(swept_at, WINDOW)
    item = store.send("alice", "bob", "never confirmed")
    store.deliver(item.id, "bob")
    store.redis.set(store.key(ENDING), "a read of this as an index is refused")
    before_the_end = swept_at + SWEEP_EVERY_MS - 1
    assert [moved.id for moved in store.redeliver(before_the_end, WINDOW)] == [item.id]
    with pytest.raises(StoreRefused):
        store.redeliver(before_the_end + 1, WINDOW)


@pytest.mark.feature("inbox-closed-life")
def test_a_sweep_that_took_a_full_page_goes_on_in_the_next_pass(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inbox_store, "SWEEP_ROWS", 2)
    ended(store, *(close(store) for _ in range(3)))
    at = after_life()
    left: list[int] = []
    for later in (0, 1):
        store.redeliver(at + later, WINDOW)
        left.append(store.redis.zcard(store.key("address", "bob")))
    assert left == [1, 0]


@pytest.mark.feature("inbox-closed-life")
def test_a_sweep_that_failed_is_tried_again_in_the_next_pass(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    ended(store, close(store))
    at = after_life()
    with monkeypatch.context() as patch:
        patch.setattr(store, "_drop_missing", Mock(side_effect=RedisConnectionError("cut off")))
        with pytest.raises(RedisConnectionError):
            store.redeliver(at, WINDOW)
    store.redeliver(at + 1, WINDOW)
    assert store.redis.zcard(store.key("address", "bob")) == 0


@pytest.mark.feature("inbox-closed-life")
def test_a_reader_before_the_sweep_drops_an_ended_item_without_a_report(store: InboxStore, capsys: Any) -> None:
    item_id, kept = close(store), store.send("alice", "bob", "still open")
    ended(store, item_id)
    assert [item.id for item in store.inbox("bob")] == [kept.id]
    store.redeliver(after_life(), WINDOW)
    assert store.redis.get(store.key("open-size", "bob")) == "1"
    assert capsys.readouterr().err == ""


@pytest.mark.feature("inbox-closed-life")
def test_an_id_sent_again_before_the_drop_stays_listed(store: InboxStore) -> None:
    item_id = close(store, item_id="fixed")
    ended(store, item_id)
    store.send("alice", "bob", "again", item_id="fixed")
    store.drop_gone("bob", ["fixed"])
    store.redeliver(after_life(), WINDOW)
    assert [item.id for item in store.open_items("bob")] == ["fixed"]
    assert [item.id for item in store.pending_items("bob")] == ["fixed"]


@pytest.mark.feature("inbox-closed-life")
def test_an_item_a_refused_answer_reopens_outlives_its_closed_life(store: InboxStore) -> None:
    item = store.send("alice", "bob", "a question")
    answer = store.reply(item.id, "bob", "an answer")
    assert whole(lives(store, item.id)[0])
    reopened = store.reopen(answer, "swarm", "reopened: refused")
    assert reopened is not None and reopened.state == "read"
    assert all(life > 100 * CLOSED_LIFE_S for life in lives(store, item.id)[:2])
    assert store.redis.zcard(store.key(ENDING)) == 0


@pytest.mark.feature("inbox-closed-life")
def test_an_open_item_moved_onto_the_closed_copy_a_member_kept_outlives_it(redis: Any) -> None:
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    central, member = InboxStore(redis, world=""), InboxStore(redis, world="m1")
    item = central.send("alice", "bob", "hi")
    redis.hset(member.key("item", item.id), mapping={**redis.hgetall(central.key("item", item.id)), "state": "pending"})
    redis.rpush(member.key("history", item.id), '{"state": "pending", "by": "alice", "reason": "", "at": 1}')
    member.withdraw(item.id, relay.RELAYER, relay.RELAYED)
    assert whole(lives(member, item.id)[0])
    assert central.move_world(item.id, member, "swarm", "it runs there") is not None
    assert member.get(item.id).state == "pending"
    assert all(life > 100 * CLOSED_LIFE_S for life in lives(member, item.id)[:2])


@pytest.mark.feature("inbox-closed-life")
def test_a_fixed_id_stays_refused_while_its_sender_keeps_asking(store: InboxStore) -> None:
    item_id = close(store, item_id="notice")
    for kind in ITEM_KEYS:
        store.redis.expire(store.key(kind, item_id), 5)
    with pytest.raises(DuplicateItem):
        store.send("alice", "bob", "hi", item_id="notice")
    assert all(whole(life) for life in lives(store, item_id)[:2])


@pytest.mark.feature("inbox-closed-life")
def test_a_refused_fixed_id_gives_an_open_item_no_end(store: InboxStore) -> None:
    store.send("alice", "bob", "hi", item_id="notice")
    with pytest.raises(DuplicateItem):
        store.send("alice", "bob", "hi", item_id="notice")
    assert lives(store, "notice")[:2] == [-1, -1]


@pytest.mark.feature("inbox-closed-life")
def test_a_reply_that_meets_the_end_of_its_message_leaves_no_broken_record(store: InboxStore) -> None:
    item_id = close(store)
    ended(store, item_id)
    with pytest.raises(Gone):
        store._reply_slot(item_id, "bob", "answer")
    assert not store.redis.exists(store.key("item", item_id))


def _old(store: InboxStore, item_id: str) -> None:
    """An item an older release closed eight days ago: no life and no place in the ending index."""
    at = now_ms() - 8 * 86_400_000
    fields = store.redis.hgetall(store.key("item", item_id))
    entries = store.redis.lrange(store.key("history", item_id), 0, -1)
    store.redis.delete(store.key("item", item_id), store.key("history", item_id))
    store.redis.hset(store.key("item", item_id), mapping={**fields, "updated_at": at})
    store.redis.rpush(store.key("history", item_id), *entries)
    store.redis.zrem(store.key(ENDING), f"{item_id}\n{fields['address']}")


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_counts_then_gives_only_old_closed_items_a_life(redis: Any) -> None:
    central, member = InboxStore(redis, world=""), InboxStore(redis, world="m1")
    old = close(central)
    _old(central, old)
    away = "relayed"
    redis.hset(member.key("item", away), mapping=redis.hgetall(central.key("item", old)))
    fresh = close(central)
    waiting = central.send("alice", "bob", "still open")
    expected = {closed_life.OLD: 2, closed_life.RECENT: 0, closed_life.ENDS: 1, closed_life.OPEN: 1}
    before = {key: redis.ttl(key) for key in redis.keys("*")}
    assert closed_life.run(redis, False, now_ms()) == expected
    assert {key: redis.ttl(key) for key in redis.keys("*")} == before
    assert closed_life.run(redis, True, now_ms()) == {**expected, closed_life.SET: 2, closed_life.CHANGED: 0}
    assert whole(lives(central, old)[0]) and whole(lives(central, old)[1]) and whole(lives(member, away)[0])
    assert whole(lives(central, fresh)[0]) and lives(central, waiting.id)[0] == -1
    assert closed_life.run(redis, True, now_ms())[closed_life.OLD] == 0
    ended(central, old)
    central.redeliver(after_life(), WINDOW)
    assert old not in central.redis.zrange(central.key("address", "bob"), 0, -1)
    with pytest.raises(Gone):
        central.get(old)


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_takes_the_life_off_again(store: InboxStore) -> None:
    old = close(store)
    _old(store, old)
    store.redis.hset(store.key("item", old), "text", "kept as it was")
    closed_life.run(store.redis, True, now_ms())
    counted = closed_life.run(store.redis, False, now_ms(), undo=True)
    assert counted[closed_life.ENDS] == 1 and whole(lives(store, old)[0])
    assert closed_life.run(store.redis, True, now_ms(), undo=True)[closed_life.TAKEN] == 1
    assert all(life > 100 * CLOSED_LIFE_S for life in lives(store, old)[:2])
    assert store.redis.zcard(store.key(ENDING)) == 0
    assert store.get(old).text == "kept as it was"
    assert closed_life.run(store.redis, False, now_ms())[closed_life.OLD] == 1


def _older_release(redis: Any, world: str, count: int) -> list[str]:
    """count items an older release closed eight days ago in world, written without their closing."""
    inbox, at = InboxStore(redis, world=world), now_ms() - 8 * 86_400_000
    ids = [f"{world or 'own'}:{number}" for number in range(count)]
    fields = {"id": "", "sender": "alice", "address": "bob", "text": "hi", "created_at": at, "updated_at": at}
    with redis.pipeline(transaction=False) as pipe:
        for item_id in ids:
            pipe.hset(inbox.key("item", item_id), mapping={**fields, "id": item_id, "state": "done"})
            pipe.rpush(
                inbox.key("history", item_id), json.dumps({"state": "done", "by": "bob", "reason": "", "at": at})
            )
        pipe.execute()
    return ids


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_gives_more_old_items_an_end_than_one_step_may_change(redis: Any) -> None:
    ids, central = _older_release(redis, "", 501), InboxStore(redis, world="")
    done = closed_life.run(redis, True, now_ms())
    assert (done[closed_life.OLD], done[closed_life.SET], done[closed_life.CHANGED]) == (501, 501, 0)
    assert all(whole(life) for item_id in (ids[0], ids[-1]) for life in lives(central, item_id)[:2])
    assert closed_life.run(redis, False, now_ms())[closed_life.ENDS] == 501


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_reads_the_names_of_inbox_items_and_no_headers(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.record_store import Answering

    _older_release(redis, "", 1)
    _older_release(redis, "left", 2)
    redis.set(InboxStore(redis, world="").key("entry", "own:0"), "tasks/t-1")
    monkeypatch.setattr(Answering, "notes", Mock(side_effect=AssertionError("the headers of the keys were read")))
    assert closed_life.run(redis, True, now_ms())[closed_life.SET] == 3


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_pauses_between_its_pages(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    pauses: list[float] = []
    monkeypatch.setattr(closed_life, "PAUSE_S", 0.25, raising=False)
    monkeypatch.setattr(closed_life, "time", SimpleNamespace(sleep=pauses.append), raising=False)
    _older_release(redis, "", 201)
    _older_release(redis, "m1", 1)
    closed_life.run(redis, False, now_ms())
    assert pauses == [0.25] * 3


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_counts_an_item_that_ended_meanwhile_as_nothing(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    central = InboxStore(redis, world="")
    [ended_id, _] = _older_release(redis, "", 2)
    listed = redis.key_names(central.key("item", "*"))
    redis.delete(central.key("item", ended_id))
    monkeypatch.setattr(redis, "key_names", lambda pattern: listed if pattern == central.key("item", "*") else [])
    assert closed_life.run(redis, True, now_ms())[closed_life.SET] == 1
    assert not redis.exists(central.key("item", ended_id))


def _given(first: int, last: int) -> Sooner:
    return Sooner(first, last, 600)


_KIND_READ: dict[str, Any] = {
    "string": lambda redis, key: redis.get(key),
    "hash": lambda redis, key: redis.hgetall(key),
    "list": lambda redis, key: redis.lrange(key, 0, -1),
    "set": lambda redis, key: sorted(redis.smembers(key)),
    "zset": lambda redis, key: redis.zrange(key, 0, -1, withscores=True),
    "stream": lambda redis, key: redis.xrange(key),
}


def _all(redis: Any) -> dict[str, tuple[str, Any, int]]:
    """Every key's type, value and expiry, for before and after comparisons that must see a TTL move as a change."""
    found: dict[str, tuple[str, Any, int]] = {}
    for key in redis.keys("*"):
        kind = redis.type(key)
        if kind != "none":
            found[key] = (kind, _KIND_READ[kind](redis, key), max(redis.pexpiretime(key), 0))
    return found


@pytest.mark.feature("inbox-closed-life")
def test_the_one_time_command_without_options_counts_and_writes_nothing(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _old(store, close(store))
    before = _all(store.redis)
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: store.redis)
    assert closed_life.main([]) == 0
    counted = json.loads(capsys.readouterr().out)
    assert counted == {closed_life.OLD: 1, closed_life.RECENT: 0, closed_life.ENDS: 0, closed_life.OPEN: 0}
    assert _all(store.redis) == before


@pytest.mark.feature("inbox-closed-life")
def test_the_messages_given_seven_days_then_end_in_ten_minutes_and_no_other(redis: Any) -> None:
    central, member = InboxStore(redis, world=""), InboxStore(redis, world="m1")
    old, renewed, late = close(central), close(central, item_id="notice"), close(central)
    central.about(old, "tasks/t-1")
    for item_id in (old, renewed):
        _old(central, item_id)
    redis.hset(member.key("item", "relayed"), mapping=redis.hgetall(central.key("item", old)))
    first = now_ms()
    closed_life.run(redis, True, first)
    last = now_ms() + 1
    fresh, waiting = close(central), central.send("alice", "bob", "still open")
    for kind in ITEM_KEYS:
        redis.pexpireat(central.key(kind, renewed), last + 60_000 + CLOSED_LIFE_S * 1000)
    _old(central, late)
    given, before = _given(first, last), _all(redis)
    counted = closed_life.run(redis, False, now_ms(), sooner=given)
    assert counted[closed_life.MARKED] == 2 and closed_life.SOONER not in counted
    assert _all(redis) == before
    begun = now_ms()
    done = closed_life.run(redis, True, now_ms(), sooner=given)
    assert (done[closed_life.SOONER], done[closed_life.CHANGED]) == (2, 0)
    ending = [*(central.key(kind, old) for kind in ITEM_KEYS), member.key("item", "relayed")]
    assert all(begun + 600_000 <= redis.pexpiretime(key) <= now_ms() + 600_000 for key in ending)
    indexes = {central.key(ENDING), member.key(ENDING)}
    after = _all(redis)
    assert {key for key in before if after[key] != before[key]} == {*ending, *indexes}
    assert closed_life.run(redis, True, now_ms(), sooner=given)[closed_life.SOONER] == 0
    assert _all(redis) == after
    ended(central, old)
    central.redeliver(begun + 600_000, WINDOW)
    redis.delete(central.key(ENDING, "after"))
    assert old in redis.zrange(central.key("address", "bob"), 0, -1)
    central.redeliver(now_ms() + 600_000 + closed_life.SWEEP_AFTER_MS, WINDOW)
    assert {*redis.zrange(central.key("address", "bob"), 0, -1)} == {renewed, late, fresh, waiting.id}
    closed_life.run(redis, True, now_ms(), undo=True)
    assert not redis.exists(*(central.key(kind, old) for kind in ITEM_KEYS))


@pytest.mark.feature("inbox-closed-life")
def test_an_open_or_recently_closed_message_never_ends_sooner(store: InboxStore) -> None:
    recent, waiting = close(store), store.send("alice", "bob", "still open").id
    ends = now_ms() + CLOSED_LIFE_S * 1000
    for item_id in (recent, waiting):
        store.redis.pexpireat(store.key("item", item_id), ends)
    before = _all(store.redis)
    counted = closed_life.run(store.redis, True, now_ms(), sooner=_given(0, now_ms() + 1000))
    assert (counted[closed_life.MARKED], counted[closed_life.SOONER]) == (0, 0)
    assert _all(store.redis) == before


@pytest.mark.feature("inbox-closed-life")
def test_a_message_its_sender_renewed_before_it_was_seven_days_old_never_ends_sooner(store: InboxStore) -> None:
    item_id, hour = close(store), 3_600_000
    given = now_ms() - 2 * hour
    store.redis.hset(store.key("item", item_id), "updated_at", given - CLOSED_LIFE_S * 1000 + hour)
    store.redis.pexpireat(store.key("item", item_id), given + CLOSED_LIFE_S * 1000)
    counted = closed_life.run(store.redis, True, now_ms(), sooner=_given(given - hour, given + hour))
    assert (counted[closed_life.MARKED], counted[closed_life.SOONER]) == (0, 0)


@pytest.mark.feature("inbox-closed-life")
@pytest.mark.parametrize(
    ("argv", "words"),
    [
        (["--end-in", "600"], "go together"),
        (["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z"], "go together"),
        (["--given", "2026-12-22T14:30Z", "2026-12-22T14:28Z", "--end-in", "600"], "earlier time first"),
        (["--given", "2026-12-22T14:28", "2026-12-22T14:30Z", "--end-in", "600"], "names no time zone"),
        (["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z", "--end-in", "59"], "60 seconds or more"),
        (["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z", "--end-in", "604800"], "less than 7 days"),
        (["--given", "2026-12-22T14:28Z", "2026-12-22T14:30Z", "--end-in", "600", "--undo"], "--undo does not go"),
    ],
)
def test_the_sooner_end_refuses_half_or_wrong_options(argv: list[str], words: str, capsys: Any) -> None:
    with pytest.raises(SystemExit) as refused:
        closed_life.main([*argv, "--apply"])
    assert refused.value.code == 2
    assert words in capsys.readouterr().err
