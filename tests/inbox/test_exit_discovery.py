import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox import exits
from scripts.inbox.seats import PREFIX as SEATS
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_historical_direct_and_taken_seat_mail_keep_their_settlement() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    old, successor, seat = "sw-eng-1", "sw-eng-2", "eng-1@sw"
    store.seats.occupy(seat, old, 1)
    pending = inbox.send("sender", old, "pending contract")
    read = inbox.send("sender", old, "read contract")
    inbox.read(read.id, old)
    closed = inbox.send("sender", old, "finished contract")
    inbox.close(closed.id, old, "done", "finished")
    closed_history = inbox.history(closed.id)
    taken = inbox.send("sender", seat, "old task contract", task="old-task")
    inbox.read(taken.id, old)
    store.put_agent("sw", AgentRecord(successor, "eng", "new-task", seat=seat))
    store.seats.occupy(seat, successor, taken.created_at + 1)

    exits.sweep(inbox, "sw", store, dict)

    assert [(inbox.get(item.id).address, inbox.get(item.id).state) for item in (pending, read)] == [
        (seat, "pending"),
        (seat, "pending"),
    ]
    assert inbox.get(taken.id).state == "cancelled"
    assert inbox.get(taken.id).reason == "cancelled: sw-eng-1 left its seat and task old-task before closing it"
    assert inbox.get(closed.id).state == "done"
    assert inbox.history(closed.id) == closed_history
    exits.sweep(inbox, "sw", store, dict)
    late = inbox.send("sender", old, "late contract")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(late.id).address, inbox.get(late.id).state) == (seat, "pending")
    assert store.seats.exit_of(old)["seat"] == seat


def measured_sweep(redis: Any, store: RedisStore, inbox: InboxStore, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    commands: Counter[str] = Counter()
    direct = redis.execute_command
    pipeline_type = type(redis.pipeline())
    execute = pipeline_type.execute

    def record(args: tuple[Any, ...]) -> None:
        commands[str(args[0]).lower()] += 1
        if str(args[0]).lower() == "mget":
            commands["mget-arguments"] += len(args) - 1

    def counted(*args: Any, **kwargs: Any) -> Any:
        record(args)
        return direct(*args, **kwargs)

    def batched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        for command, _ in pipe.command_stack:
            record(command)
        return execute(pipe, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(redis, "execute_command", counted)
        patch.setattr(pipeline_type, "execute", batched)
        exits.sweep(inbox, "sw", store, dict)
    return dict(commands)


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_history_growth_does_not_expand_a_steady_sweep(
    monkeypatch: pytest.MonkeyPatch, record_property: Callable[[str, object], None]
) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "task", seat="eng-1@sw"))
    inbox.send("sender", "eng-1@sw", "live contract")
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    from scripts.inbox import open_mailboxes

    while not redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED)):
        open_mailboxes.discover(inbox)
    before = measured_sweep(redis, store, inbox, monkeypatch)
    for index in range(1, 1001):
        store.next_name("sw", "eng")
        redis.set(f"{SEATS}-of:sw-ci-{index}", "ci-1@sw")
        redis.sadd(f"{SEATS}-legacy:sw", f"sw-ci-{index}")
    after = measured_sweep(redis, store, inbox, monkeypatch)
    report = {
        "history": [0, 1000],
        "before": before,
        "after": after,
        "totals": [
            sum(value for key, value in counts.items() if key != "mget-arguments") for counts in (before, after)
        ],
        "excludes": ["MULTI", "EXEC"],
    }
    record_property("exit_sweep_redis_commands", json.dumps(report, sort_keys=True))
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        destination = Path(folder)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "exit-sweep-redis-commands.json").write_text(json.dumps(report, sort_keys=True))
    print(report)
    assert after == before


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_legacy_read_mail_is_bootstrapped_once_and_late_mail_is_rediscovered(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    item = inbox.send("sender", "old-life", "read contract")
    inbox.read(item.id, "old-life")
    closed = inbox.send("sender", "closed-life", "finished contract")
    inbox.close(closed.id, "closed-life", "done", "finished")
    redis.delete(inbox.key(open_mailboxes.ADDRESSES), inbox.key("open", "old-life"))
    redis.srem(inbox.key("open-indexed"), "old-life")
    while not redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED)):
        open_mailboxes.discover(inbox)
    assert open_mailboxes.discover(inbox) == {"old-life"}

    def no_scan(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a warm discovery must not scan historical keys")

    monkeypatch.setattr(redis, "scan", no_scan)
    inbox.close(item.id, "old-life", "done", "finished")
    assert open_mailboxes.discover(inbox) == set()
    late = inbox.send("sender", "old-life", "late contract")
    assert open_mailboxes.discover(inbox) == {"old-life"}
    assert inbox.get(late.id).state == "pending"


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_a_send_during_quiet_pruning_keeps_the_mailbox(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    item = inbox.send("sender", "old-life", "contract")
    assert open_mailboxes.discover(inbox) == {"old-life"}
    inbox.close(item.id, "old-life", "done", "finished")
    evaluate = redis.eval

    def send_first(script: str, *args: Any) -> Any:
        monkeypatch.setattr(redis, "eval", evaluate)
        inbox.send("sender", "old-life", "concurrent contract")
        return evaluate(script, *args)

    monkeypatch.setattr(redis, "eval", send_first)
    assert open_mailboxes.discover(inbox) == {"old-life"}
    assert open_mailboxes.discover(inbox) == {"old-life"}


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_redirect_reopen_and_world_moves_keep_open_mailboxes_discoverable() -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    member = InboxStore(redis, world="member")
    assert open_mailboxes.discover(inbox) == set()
    assert open_mailboxes.discover(member) == set()
    item = inbox.send("sender", "first-life", "contract")
    assert open_mailboxes.discover(inbox) == {"first-life"}
    inbox.redirect(item.id, "sender", "second-life", "handed over")
    assert open_mailboxes.discover(inbox) == {"second-life"}
    answer = inbox.reply(item.id, "second-life", "answer")
    assert open_mailboxes.discover(inbox) == {"sender"}
    inbox.reopen(answer, "swarm", "work continues")
    assert open_mailboxes.discover(inbox) == {"sender", "second-life"}
    moved = inbox.move_world(item.id, member, "swarm", "host changed")
    assert moved is not None
    assert open_mailboxes.discover(inbox) == {"sender"}
    assert open_mailboxes.discover(member) == {"second-life"}
    _, shared = member.keys_at(["second-life"])
    assert shared[member.key(open_mailboxes.ADDRESSES)] == ["second-life"]


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_a_vanished_live_agent_is_discovered_without_an_exit_record() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    name = store.next_name("sw", "eng")
    store.seats.occupy("eng-1@sw", name, 1)
    store.put_agent("sw", AgentRecord(name, "eng", "task", seat="eng-1@sw"))
    exits.sweep(inbox, "sw", store, dict)
    store.drop_agent("sw", name)
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.exit_of(name)["reason"] == "exited"
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.pending_exits("sw") == {}


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_pruning_an_old_exit_candidate_preserves_a_new_occupancy() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    earlier = store.seats.pending_exits("sw")
    store.seats.occupy("eng-1@sw", "sw-eng-1", 2)
    store.seats.forget_exits("sw", earlier)
    assert store.seats.pending_exits("sw") == {"sw-eng-1": "2"}
    store.seats.forget_exits("sw", {"sw-eng-1": "2"})
    assert store.seats.pending_exits("sw") == {}


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_a_stale_exit_read_cannot_replace_a_new_occupancy_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    earlier = store.seats.pending_exits("sw")
    original = store.seats.occupant

    def reoccupy(address: str) -> Any:
        snapshot = original(address)
        monkeypatch.setattr(store.seats, "occupant", original)
        store.seats.occupy(address, "sw-eng-1", 2)
        return snapshot

    monkeypatch.setattr(store.seats, "occupant", reoccupy)
    store.seats.record_exit("sw-eng-1", "eng-1@sw", "exited")
    store.seats.forget_exits("sw", earlier)
    assert store.seats.pending_exits("sw") == {"sw-eng-1": "2"}


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_legacy_bootstrap_rebuilds_at_most_sixteen_mailboxes_per_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    for index in range(20):
        item = inbox.send("sender", f"old-{index}", "contract")
        inbox.close(item.id, f"old-{index}", "done", "finished")
    reads: list[str] = []
    original = inbox.open_items

    def counted(address: str) -> Any:
        reads.append(address)
        return original(address)

    monkeypatch.setattr(inbox, "open_items", counted)
    assert open_mailboxes.discover(inbox) == set()
    assert len(reads) == 16
    assert not redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
    assert open_mailboxes.discover(inbox) == set()
    assert len(reads) == 20
    assert redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
    assert open_mailboxes.discover(inbox) == set()
    assert len(reads) == 20


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_open_mailbox_pruning_batches_fixed_work(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    addresses = {f"open-{index}" for index in range(300)}
    for address in addresses:
        inbox.send("sender", address, "contract")
    batches: list[int] = []
    evaluate = redis.eval

    def counted(script: str, keys: int, *args: Any) -> Any:
        batches.append(keys - 1)
        return evaluate(script, keys, *args)

    monkeypatch.setattr(redis, "eval", counted)
    assert open_mailboxes.discover(inbox) == addresses
    assert batches == [256, 44]


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_a_persisted_bootstrap_checkpoint_prevents_a_new_history_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    redis.set(inbox.key("open-addresses-bootstrapped"), 1)

    def no_scan(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("an existing bootstrap checkpoint must be reused")

    monkeypatch.setattr(redis, "scan", no_scan)
    assert open_mailboxes.discover(inbox) == set()
