import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, replace
from itertools import repeat
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.hub import admission
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from scripts.swarm.tick import tick
from tests.helpers.seat import seat_owner
from tests.swarm.test_tick import FakeLedger, FakeRuntime

pytestmark = pytest.mark.unit
DOC = "# Handoff v2\n## Next\nCheck the saved proof and verify it passed.\n## Read first\nNone\n"


@pytest.fixture
def setup():
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    old = AgentRecord("sw-eng-1", "eng", "t1", seat="eng-1@sw", state="finished")
    store.put_agent("sw", old)
    store.seats.occupy(old.seat, old.name, 1)
    return store, old


def admitted(store: RedisStore) -> dict[str, Any]:
    """The task hub admission handed the hive for the first claim of t1, its attached transfer included."""
    return json.loads(store.redis.get(store.key("sw", admission.ADMITTED, "t1", "0")))["task"]


@pytest.mark.feature("swarm-handoff-binding")
def test_tick_binds_a_successor_without_claiming_continuity(setup: tuple[RedisStore, AgentRecord]) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    store.put_handoff("sw", "t1", DOC, seat=old.seat)
    ledger, runtime = FakeLedger([{"id": "t1"}]), FakeRuntime()
    successor = seat_owner(store, ledger, runtime, "t1", 10)
    tick("sw", store, ledger, runtime, 10)
    result = transfers.get(store, "sw", transfer["id"])
    assert result["successor"] == successor.name
    assert result["binding"]["state"] == "live"
    assert result["continuity"]["state"] == "pending"
    assert admitted(store)["transfer"]["id"] == transfer["id"]


@pytest.mark.parametrize("lane", ["eng", "master"])
@pytest.mark.feature("swarm-handoff-binding")
def test_binding_is_stamped_when_the_successor_attaches_not_at_tick_start(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    store, old = setup
    store.drop_agent("sw", old.name)
    old = replace(old, lane=lane, task="master" if lane == "master" else "t1")
    store.put_agent("sw", old)
    store.put_handoff("sw", old.task, DOC, seat=old.seat)
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    clock = iter(range(100, 200))
    monkeypatch.setattr(transfers, "now_ms", lambda: next(clock))
    ledger, runtime = FakeLedger([] if lane == "master" else [{"id": "t1"}]), FakeRuntime()
    if lane != "master":
        seat_owner(store, ledger, runtime, "t1", 10)
    tick("sw", store, ledger, runtime, 10)
    result = transfers.get(store, "sw", transfer["id"])
    assert (result["at"], result["attached_at"]) == (30, 100)
    assert result["binding"] == {"state": "live", "at": 101, "session": result["successor"]}
    assert result["successor"]


def test_a_failed_launch_stamps_its_absent_binding_when_it_fails(setup, monkeypatch):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name="sw-eng-2")
    store.seats.occupy(new.seat, new.name, 3)
    clock = iter(range(100, 200))
    monkeypatch.setattr(transfers, "now_ms", lambda: next(clock))
    transfers.attach(store, "sw", new)
    transfers.failed(store, "sw", new)
    result = transfers.get(store, "sw", transfer["id"])
    assert result["binding"] == {"state": "absent", "at": 101, "session": "sw-eng-2", "reason": "Launch failed"}
    retry = next(r for r in transfers.list_transfers(store, "sw") if r.get("retry_of") == transfer["id"])
    assert retry["at"] == 101


@pytest.mark.feature("expert-launch-failure-reason")
def test_a_failed_launch_keeps_the_reason_it_is_given_in_place_of_the_fixed_words(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name="sw-eng-2")
    store.seats.occupy(new.seat, new.name, 3)
    monkeypatch.setattr(transfers, "now_ms", lambda: 101)
    transfers.attach(store, "sw", new)
    transfers.failed(store, "sw", new, "herdr refused the pane: exit 3")
    result = transfers.get(store, "sw", transfer["id"])
    assert result["binding"] == {
        "state": "absent",
        "at": 101,
        "session": "sw-eng-2",
        "reason": "herdr refused the pane: exit 3",
    }
    retry = next(row for row in transfers.list_transfers(store, "sw") if row.get("retry_of") == transfer["id"])
    assert retry["binding"] == {"state": "pending"}


@pytest.mark.parametrize("state", ["starting", "launching"])
@pytest.mark.parametrize("lane", ["eng", "ci", "master"])
def test_a_successor_whose_launch_is_unrecorded_keeps_a_pending_binding(setup, state, lane):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name="sw-eng-2", lane=lane, state=state)
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    runtime = FakeRuntime()
    transfers.observe(store, "sw", runtime.live_names())
    assert transfers.get(store, "sw", transfer["id"])["binding"] == {"state": "pending"}
    store.put_agent("sw", replace(new, state="working", launched_at=40))
    runtime.live.add(new.name)
    transfers.observe(store, "sw", runtime.live_names())
    assert transfers.get(store, "sw", transfer["id"])["binding"]["state"] == "live"


def test_a_launched_successor_missing_from_the_live_names_is_absent(setup):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name="sw-eng-2", state="working", launched_at=40)
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    transfers.observe(store, "sw", set())
    assert transfers.get(store, "sw", transfer["id"])["binding"]["state"] == "absent"


@pytest.mark.feature("swarm-handoff-hive-binding")
@pytest.mark.parametrize(
    ("generation", "listed", "state"), [(3, True, "live"), (2, True, "absent"), (3, False, "absent")]
)
def test_a_hive_successor_is_bound_by_its_hive_execution_report(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, generation: int, listed: bool, state: str
) -> None:
    from scripts.hive import reports

    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "workstation")
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(
        old,
        name="sw-eng-2",
        state="working",
        launched_at=40,
        runtime_target={"host_id": "hive-b"},
        execution_id="x2",
        generation=3,
    )
    store.redis.hset(store.key("sw", "executions"), new.execution_id, json.dumps(asdict(new)))
    store.redis.hset(store.key("sw", "agents"), new.name, json.dumps(asdict(new)))
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    names = [new.name] if listed else []
    report = {"names": names, "panes": {}, "executions": {"x2": {"name": new.name, "generation": generation}}}
    store.redis.set(reports.key("hive-b"), json.dumps(report))
    transfers.observe(store, "sw", set())
    assert transfers.get(store, "sw", transfer["id"])["binding"]["state"] == state


def test_a_live_binding_is_kept_when_the_successor_later_leaves_the_live_names(setup):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 30)
    new = replace(old, name="sw-eng-2", state="working", launched_at=40)
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    runtime = FakeRuntime()
    runtime.live.add(new.name)
    transfers.observe(store, "sw", runtime.live_names())
    bound = transfers.get(store, "sw", transfer["id"])["binding"]
    runtime.live.discard(new.name)
    transfers.observe(store, "sw", runtime.live_names())
    assert transfers.get(store, "sw", transfer["id"])["binding"] == bound
    assert bound["state"] == "live"


def test_detach_frees_only_the_waiting_spawns_unbound_transfers(setup):
    store, old = setup
    other = transfers.record(store, "sw", old, "recycle", DOC, 10)
    live = transfers.record(store, "sw", old, "recycle", DOC, 20)
    waiting = transfers.record(store, "sw", old, "recycle", DOC, 30)
    rows = {
        other["id"]: {**other, "successor": "sw-eng-9"},
        live["id"]: {**live, "successor": "sw-eng-2", "binding": {"state": "live"}},
        waiting["id"]: {**waiting, "successor": "sw-eng-2"},
    }
    for row in rows.values():
        store.redis.hset(store.key("sw", "transfers"), row["id"], json.dumps(row))
    store.redis.delete(store.key("sw", "at", "transfers"))
    transfers.detach(store, "sw", replace(old, name="sw-eng-2"))
    assert transfers.list_transfers(store, "sw") == [
        rows[other["id"]],
        rows[live["id"]],
        {**rows[waiting["id"]], "successor": ""},
    ]


def test_now_ms_reads_the_wall_clock_in_milliseconds(monkeypatch):
    monkeypatch.setattr(transfers.time, "time", lambda: 12.3456)
    assert transfers.now_ms() == 12345


def test_successor_confirms_reading_and_the_first_next_action(setup):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    new = replace(old, name="sw-eng-2", state="working", pane_id="pane")
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    result = transfers.confirm(store, "sw", transfer["id"], new, "Check the saved proof and verify it passed.", 4)
    assert result["continuity"] == {
        "state": "confirmed",
        "at": 4,
        "by": "sw-eng-2",
        "next": "Check the saved proof and verify it passed.",
    }
    assert result["binding"]["state"] == "pending"
    assert transfers.get(store, "sw", transfer["id"]) == result


def test_a_different_next_action_or_an_old_occupant_cannot_confirm(setup):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    new = replace(old, name="sw-eng-2", state="working")
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    with pytest.raises(SwarmError, match="first Next action"):
        transfers.confirm(store, "sw", transfer["id"], new, "Build something else", 4)
    store.seats.occupy(new.seat, "sw-eng-3", 5)
    with pytest.raises(SwarmError, match="occupant"):
        transfers.confirm(store, "sw", transfer["id"], new, transfer["next"], 6)


def test_a_missing_handoff_is_an_explicit_continuity_gap(setup):
    store, old = setup
    transfer = transfers.record(store, "sw", old, "restore", "", 2)
    assert transfer["continuity"]["state"] == "unknown"
    assert transfer["continuity"]["gap"] == "No handoff document"


@pytest.mark.parametrize("lane", ["master"])
def test_a_failed_successor_keeps_its_outcome_and_a_retry_can_confirm(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    store, old = setup
    store.drop_agent("sw", old.name)
    old = replace(old, lane=lane, task="master" if lane == "master" else "t1")
    store.put_agent("sw", old)
    store.update("sw", max_eng=int(lane == "eng"), max_ci=int(lane == "ci"))
    original = transfers.record(store, "sw", old, "recycle", DOC, 2)
    store.put_handoff("sw", old.task, DOC, seat=old.seat)
    runtime = FakeRuntime()
    spawn = runtime.spawn

    def fail(config, target_lane, *args, **kwargs):
        if target_lane == lane:
            raise RuntimeError("launch failed")
        return spawn(config, target_lane, *args, **kwargs)

    monkeypatch.setattr(runtime, "spawn", fail)
    ledger = FakeLedger([] if lane == "master" else [{"id": "t1", "lane": lane}])
    tick("sw", store, ledger, runtime, 10)
    assert transfers.get(store, "sw", original["id"])["binding"]["state"] == "absent"
    monkeypatch.setattr(runtime, "spawn", spawn)
    tick("sw", store, ledger, runtime, 20)
    task = runtime.masters[-1][1] if lane == "master" else runtime.tasks[-1]
    retry = task["transfer"]
    assert retry is not None
    assert retry["id"] != original["id"]
    successor = next(a for a in store.agents("sw") if a.name == retry["successor"])
    result = transfers.confirm(store, "sw", retry["id"], successor, retry["next"], 21)
    assert result["binding"]["state"] == "live"
    assert result["continuity"]["state"] == "confirmed"


def test_codex_master_confirms_the_adapted_next_without_changing_the_record(setup):
    from scripts.profiles.codex_master import next_action

    store, old = setup
    old = replace(old, lane="master", task="master", seat="master@sw")
    store.seats.occupy(old.seat, old.name, 1)
    action = "Rearm a Monitor on the ledger."
    document = "# Handoff v2\n## Next\n" + action + "\n## Read first\nNone\n"
    transfer = transfers.record(store, "sw", old, "recycle", document, 2)
    new = replace(old, name="master-new", harness="codex", state="working")
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)

    result = transfers.confirm(store, "sw", transfer["id"], new, next_action(action, "sw"), 4)
    assert result["continuity"]["state"] == "confirmed"
    assert result["continuity"]["next"] == next_action(action, "sw")
    assert result["next"] == action
    assert result["handoff"] == document
    with pytest.raises(SwarmError, match="exactly"):
        transfers.confirm(store, "sw", transfer["id"], new, "some other action", 5)


@pytest.mark.parametrize(("lane", "harness"), [("master", "claude"), ("eng", "codex")])
def test_other_successors_keep_the_original_monitor_next(setup, lane, harness):
    from scripts.profiles.codex_master import next_action

    store, old = setup
    old = replace(old, lane=lane, task="master" if lane == "master" else "t1", seat=f"{lane}@sw")
    store.seats.occupy(old.seat, old.name, 1)
    action = "Rearm a Monitor on the ledger."
    transfer = transfers.record(store, "sw", old, "recycle", "# Handoff v2\n## Next\n" + action, 2)
    new = replace(old, name="successor", harness=harness, state="working")
    store.seats.occupy(new.seat, new.name, 3)
    transfers.attach(store, "sw", new)
    with pytest.raises(SwarmError, match="exactly"):
        transfers.confirm(store, "sw", transfer["id"], new, next_action(action, "sw"), 4)
    assert transfers.confirm(store, "sw", transfer["id"], new, action, 5)["continuity"]["state"] == "confirmed"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_transfer_next_uses_valid_heading_whitespace(newline):
    action = "Read the inbox."
    assert transfers.first_next(newline.join(["## Next   ", "- " + action, "## Read first", "None"])) == action


@pytest.mark.parametrize("text", ["", "# Handoff v2\n## Intent\nNone\n", "## Next\n\n"])
def test_a_handoff_without_a_next_action_has_an_empty_confirmation(text):
    assert transfers.first_next(text) == ""


def test_next_action_keeps_leading_letters_and_removes_only_bullet_spacing():
    assert transfers.first_next("## Next\n- Xray the saved proof.\n## Read first\nNone\n") == "Xray the saved proof."


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits asked for between two tries, none of them slept."""
    asked: list[float] = []
    monkeypatch.setattr(transfers.time, "sleep", asked.append)
    return asked


def write_between(monkeypatch: pytest.MonkeyPatch, writes: Iterable[Callable[[], object]]) -> list[str]:
    """Runs the next of writes after each read of a row and before its write; returns the rows read."""
    read, left, seen = transfers.get, iter(writes), []

    def get(store: RedisStore, slug: str, transfer: str) -> dict[str, Any]:
        row = read(store, slug, transfer)
        seen.append(transfer)
        next(left, lambda: None)()
        return row

    monkeypatch.setattr(transfers, "get", get)
    return seen


def stored(store: RedisStore, transfer: dict[str, Any]) -> dict[str, Any]:
    redis: Any = store.redis
    return json.loads(redis.hget(store.key("sw", "transfers"), transfer["id"]))


@pytest.mark.feature("handoff-transfer-write-retries")
def test_an_attach_is_written_when_another_transfer_was_written_between(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, pauses: list[float]
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    other = replace(old, name="sw-eng-9", task="t9", seat="eng-9@sw")
    reads = write_between(monkeypatch, [lambda: transfers.record(store, "sw", other, "recycle", DOC, 3)])

    attached = transfers.attach(store, "sw", replace(old, name="sw-eng-2"))

    assert attached is not None and attached["successor"] == "sw-eng-2"
    assert reads == [transfer["id"]] * 2
    assert len(pauses) == 1 and 0 <= pauses[0] <= 0.05
    rows = {row["id"]: row["successor"] for row in transfers.list_transfers(store, "sw")}
    assert rows.pop(transfer["id"]) == "sw-eng-2"
    assert list(rows.values()) == [""]


@pytest.mark.feature("handoff-transfer-write-retries")
def test_a_change_is_made_on_the_row_as_the_write_between_left_it(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, pauses: list[float]
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    key = store.key("sw", "transfers")
    newer = json.dumps({**transfer, "continuity": {"state": "confirmed"}})
    write_between(monkeypatch, [lambda: store.redis.hset(key, transfer["id"], newer)])

    transfers.fresh(store, "sw", transfer["id"], 5)

    row = stored(store, transfer)
    assert row["continuity"] == {"state": "confirmed"}
    assert row["decision"] == {"choice": "fresh", "at": 5}


@pytest.mark.feature("handoff-transfer-write-retries")
def test_a_transfer_write_that_always_conflicts_is_refused_after_the_last_try(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, pauses: list[float]
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    key = store.key("sw", "transfers")
    reads = write_between(monkeypatch, repeat(lambda: store.redis.hincrby(key, "writes", 1)))

    with pytest.raises(SwarmError, match="^The transfer changed; retry the command$"):
        transfers.fresh(store, "sw", transfer["id"], 5)

    assert len(reads) == 5
    assert len(pauses) == 4
    assert stored(store, transfer) == transfer


@pytest.mark.feature("handoff-transfer-write-retries")
def test_a_change_that_refuses_the_row_is_not_tried_again(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, pauses: list[float]
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    key = store.key("sw", "transfers")
    reads = write_between(monkeypatch, repeat(lambda: store.redis.hincrby(key, "writes", 1)))

    with pytest.raises(SwarmError, match="^Only the current successor occupant"):
        transfers.confirm(store, "sw", transfer["id"], old, "Check the saved proof and verify it passed.", 5)

    assert len(reads) == 1
    assert pauses == []


@pytest.mark.feature("handoff-transfer-write-retries")
def test_a_row_another_successor_took_between_is_not_written_over(
    setup: tuple[RedisStore, AgentRecord], monkeypatch: pytest.MonkeyPatch, pauses: list[float]
) -> None:
    store, old = setup
    transfer = transfers.record(store, "sw", old, "recycle", DOC, 2)
    key = store.key("sw", "transfers")
    taken = json.dumps({**transfer, "successor": "sw-eng-3"})
    reads = write_between(monkeypatch, [lambda: store.redis.hset(key, transfer["id"], taken)])

    with pytest.raises(SwarmError, match="^The transfer changed; retry the command$"):
        transfers.attach(store, "sw", replace(old, name="sw-eng-2"))

    assert len(reads) == 2
    assert stored(store, transfer)["successor"] == "sw-eng-3"
