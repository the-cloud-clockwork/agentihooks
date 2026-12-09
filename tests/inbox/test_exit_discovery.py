import json
import os
from collections import Counter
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
def test_history_growth_does_not_expand_a_steady_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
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

    open_mailboxes.discover(inbox)
    assert redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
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
    open_mailboxes.discover(inbox)
    assert redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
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
def test_redirect_reopen_and_world_moves_keep_open_mailboxes_discoverable(monkeypatch: pytest.MonkeyPatch) -> None:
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
    redirected = inbox.send("sender", "relocate-first", "redirect contract")
    monkeypatch.setattr(inbox, "home_store", lambda address: member)
    relocated = inbox.redirect(redirected.id, "sender", "relocated-mailbox", "host changed")
    assert relocated is not None
    assert open_mailboxes.discover(member) == {"second-life", "relocated-mailbox"}
    assert member.get(redirected.id).address == "relocated-mailbox"


@pytest.mark.feature("inbox-exits-bounded-discovery")
@pytest.mark.parametrize("legacy", [False, True])
def test_a_vanished_live_agent_is_discovered_without_an_exit_record(legacy: bool) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    name = "sw-eng-1" if legacy else store.next_name("sw", "eng")
    store.seats.occupy("eng-1@sw", name, 1)
    store.put_agent("sw", AgentRecord(name, "eng", "task", seat="eng-1@sw"))
    redis.delete(store.seats.key("exit-candidates@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.pending_exits("sw") == {name: "live"}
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
@pytest.mark.parametrize("total", [16, 17, 20])
def test_legacy_bootstrap_rebuilds_at_most_sixteen_mailboxes_per_pass(
    monkeypatch: pytest.MonkeyPatch, total: int
) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    for index in range(total):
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
    assert bool(redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))) == (total == 16)
    assert open_mailboxes.discover(inbox) == set()
    assert len(reads) == total
    assert redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
    assert open_mailboxes.discover(inbox) == set()
    assert len(reads) == total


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


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_legacy_bootstrap_resumes_its_cursor_and_restores_indexed_open_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    first = inbox.send("sender", "old-first", "first contract")
    second = inbox.send("sender", "old-second", "second contract")
    redis.delete(inbox.key(open_mailboxes.ADDRESSES))
    scans: list[int] = []
    connection = redis.connection_pool.get_connection()
    redis.connection_pool.release(connection)
    send = type(connection).send_packed_command
    wire: list[bytes] = []

    def sent(connection: Any, commands: list[bytes], *args: Any, **kwargs: Any) -> Any:
        wire.extend(commands)
        return send(connection, commands, *args, **kwargs)

    def no_rebuild(address: str) -> list[Any]:
        raise AssertionError(f"an indexed mailbox must not be rebuilt: {address}")

    monkeypatch.setattr(type(connection), "send_packed_command", sent)
    monkeypatch.setattr(inbox, "open_items", no_rebuild)

    def page(*, cursor: int, match: str, count: int) -> tuple[int, list[str]]:
        assert match == inbox.key("address", "") + "*"
        assert 0 < count <= 4096
        scans.append(cursor)
        return {0: (37, [inbox.key("address", first.address)]), 37: (0, [inbox.key("address", second.address)])}[cursor]

    monkeypatch.setattr(redis, "scan", page)
    assert open_mailboxes.discover(inbox) == {first.address}
    assert redis.get(inbox.key("open-addresses-cursor")) == "37"
    assert not redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))
    assert open_mailboxes.discover(InboxStore(redis)) == {first.address, second.address}
    assert scans == [0, 37]
    assert b"$5\r\nMULTI\r\n" not in b"".join(wire)
    assert redis.get(inbox.key("open-addresses-cursor")) == "0"
    assert redis.exists(inbox.key(open_mailboxes.BOOTSTRAPPED))


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_rebuilding_a_legacy_open_index_restores_discovery_membership() -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    inbox = InboxStore(redis)
    item = inbox.send("sender", "old-mailbox", "contract")
    redis.delete(inbox.key("open", item.address), inbox.key("open-size", item.address), inbox.key("open-addresses"))
    redis.srem(inbox.key("open-indexed"), item.address)
    assert [row.id for row in inbox.open_items(item.address)] == [item.id]
    assert redis.smembers(inbox.key("open-addresses")) == {item.address}


@pytest.mark.feature("inbox-exits-bounded-discovery")
@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_recording_an_exit_restores_its_pending_candidate(held: bool, legacy: bool) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    name = "sw-eng-1" if legacy else store.next_name("sw", "eng")
    seat = "eng-1@sw"
    if held:
        store.seats.occupy(seat, name, 7)
        redis.delete(store.seats.key("exit-candidates@sw"))
    store.seats.record_exit(name, seat, "exited")
    assert store.seats.pending_exits("sw") == {name: "1" if held else "0"}
    assert store.seats.exit_of(name)["seat"] == seat


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_an_unreachable_world_keeps_a_settled_exit_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis
    from redis.exceptions import TimeoutError as RedisTimeoutError

    from scripts.inbox import open_mailboxes

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    remote = InboxStore(redis, world="offline")
    monkeypatch.setattr(inbox, "worlds", lambda: [inbox, remote])
    original = open_mailboxes.discover

    def reachable(world: InboxStore) -> set[str]:
        if world is remote:
            raise RedisTimeoutError("unreachable world")
        return original(world)

    monkeypatch.setattr(open_mailboxes, "discover", reachable)
    for _ in range(3):
        assert exits.sweep(inbox, "sw", store, dict)
    assert store.seats.pending_exits("sw") == {"sw-eng-1": "1"}
    monkeypatch.setattr(inbox, "worlds", lambda: [inbox])
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert store.seats.pending_exits("sw") == {}


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_open_seat_notices_are_settled_without_historical_occupants() -> None:
    import fakeredis

    from scripts.gates.push_stop import TEMPLATE

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    notice = inbox.send("swarm", "eng-1@sw", TEMPLATE)
    foreign = inbox.send("swarm", "eng-1@other", TEMPLATE)
    assert store.seats.pending_exits("sw") == {}
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert inbox.get(notice.id).reason == f"done: {exits.UNKNOWN_OWNER}"
    assert inbox.get(foreign.id).state == "pending"


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_settlement_reads_return_only_current_exit_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    name = "sw-eng-1"
    store.seats.occupy("eng-1@sw", name, 1)
    inbox.mark_exits_settled([name, *(f"historical-{index}" for index in range(1000))])
    returned: list[set[str]] = []
    original = inbox.settled_exits

    def measured(names: list[str] | None = None) -> set[str]:
        rows = original(names)
        returned.append(rows)
        return rows

    monkeypatch.setattr(inbox, "settled_exits", measured)
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert returned == [{name}]
    assert store.seats.pending_exits("sw") == {}


@pytest.fixture
def exit_registry() -> Any:
    import fakeredis

    from scripts.inbox.seats import SeatRegistry

    return SeatRegistry(fakeredis.FakeRedis(decode_responses=True))


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_live_tracking_preserves_generations_and_rejects_foreign_legacy_names(exit_registry: Any) -> None:
    exit_registry.occupy("eng-1@sw", "sw-eng-1", 1)
    exit_registry.track_live("sw", ["sw-eng-1", "sw-eng-2", "other-eng-1", "sender"])
    assert exit_registry.pending_exits("sw") == {"sw-eng-1": "1", "sw-eng-2": "live"}
    exit_registry.track_live("sw", ["sw-eng-1", "sw-eng-2"])
    exit_registry.track_live("sw", [])
    assert exit_registry.pending_exits("sw") == {"sw-eng-1": "1", "sw-eng-2": "live"}
