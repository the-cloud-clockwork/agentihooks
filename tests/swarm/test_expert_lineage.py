"""Expert lineage records: starting one from a saved mission, the running ones, stopping one and reading its
mission."""

import json
from dataclasses import asdict, replace
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.handoff.resolve import Resolver
from scripts.swarm import dead_resume, expert_lineage, resume
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from tests.swarm.expert_fixture import (
    ADDRESS,
    DIGEST,
    EXPERT,
    MASTER,
    SECOND_EXPERT,
    TITLE,
    indexed,
    started,
    store,
    stored,
)
from tests.swarm.test_expert_mission import GOOD

pytestmark = pytest.mark.unit
_fixtures = (store,)


@pytest.mark.feature("expert-mission-and-lineage")
def test_start_saves_the_mission_and_records_a_running_lineage(store: RedisStore) -> None:
    lineage = started(store)
    assert lineage == expert_lineage.Lineage(
        id="expert-1",
        seat="expert-1@sw",
        mission=ADDRESS,
        title=TITLE,
        source="/missions/batch.md",
        effort="xhigh",
        state="running",
        started_by=MASTER,
        started_at=1_000,
    )
    assert (lineage.ended_by, lineage.ended_at, lineage.note) == ("", 0, "")
    assert expert_lineage.get(store, "sw", "expert-1") == lineage
    assert expert_lineage.running(store, "sw") == [lineage]
    assert expert_lineage.mission(store, "sw", lineage) == GOOD
    assert stored(store, "expert-missions") == {DIGEST: GOOD}
    assert {name: json.loads(raw) for name, raw in stored(store, "expert-lineages").items()} == {
        "expert-1": {
            key: value
            for key, value in asdict(lineage).items()
            if key not in {"ended_by", "ended_at", "note", "workstation", "hive"}
        }
    }
    assert indexed(store) == {"expert-1"}
    assert store.redis.hgetall(store.key("other", "expert-lineages")) == {}
    assert indexed(store, "other") == set()


@pytest.mark.feature("expert-mission-and-lineage")
def test_each_start_takes_the_next_lineage_and_the_same_text_keeps_one_address(store: RedisStore) -> None:
    ids = [started(store, at=5).id for _ in range(11)]
    assert ids == [f"expert-{number}" for number in range(1, 12)]
    assert [row.id for row in expert_lineage.running(store, "sw")] == ids
    assert {row.mission for row in expert_lineage.running(store, "sw")} == {ADDRESS}
    assert stored(store, "expert-missions") == {DIGEST: GOOD}
    assert expert_lineage.start(store, "other", GOOD, "", "xhigh", "operator", 1).id == "expert-1"
    assert [row.id for row in expert_lineage.running(store, "other")] == ["expert-1"]


def test_a_lineage_takes_its_number_from_the_expert_sequence_of_its_swarm(store: RedisStore) -> None:
    store.redis.set(store.key("sw", "expert-seq"), 41)
    assert started(store).id == "expert-42"
    assert store.redis.get(store.key("sw", "expert-seq")) == "42"


def test_the_running_lineages_list_in_the_order_started_whatever_their_ids(store: RedisStore) -> None:
    late, early = started(store, at=9), started(store, at=3)
    assert [row.id for row in expert_lineage.running(store, "sw")] == [early.id, late.id] == ["expert-2", "expert-1"]
    assert expert_lineage.running(store, "other") == []


def test_the_lineages_that_owe_their_closing_steps_list_in_the_order_of_their_ids(store: RedisStore) -> None:
    ids = [started(store, at=5).id for _ in range(10)]
    for name in (ids[9], ids[1]):
        expert_lineage.complete(store, "sw", name, EXPERT, "the mission proof", 9)
    assert [row.id for row in expert_lineage.closing(store, "sw")] == ["expert-2", "expert-10"]
    assert expert_lineage.closing(store, "other") == []


def test_a_malformed_mission_is_refused_with_every_fault_and_takes_no_lineage(store: RedisStore) -> None:
    text = GOOD.replace("# Mission: ", "# ").replace("## Evidence\n", "")
    with pytest.raises(SwarmError) as refused:
        expert_lineage.start(store, "sw", text, "", "xhigh", MASTER, 1)
    assert str(refused.value) == (
        "mission refused; fix the document and start again:\n"
        "- the first line must be # Mission: followed by the mission's title\n"
        "- ## Evidence must appear once and appears 0 times"
    )
    assert stored(store, "expert-missions") == stored(store, "expert-lineages") == {}
    assert indexed(store) == set()
    assert started(store).id == "expert-1"


@pytest.mark.parametrize("effort", ["low", "", "XHIGH", "maximum", "MAX", "max"])
def test_an_effort_other_than_xhigh_or_max_is_refused_and_takes_no_lineage(store: RedisStore, effort: str) -> None:
    with pytest.raises(SwarmError) as refused:
        started(store, effort=effort)
    assert str(refused.value) == f"an expert runs at effort medium or high or xhigh, not {effort}"
    assert stored(store, "expert-missions") == stored(store, "expert-lineages") == {}
    assert indexed(store) == set()
    assert started(store, effort="xhigh").id == "expert-1"


@pytest.mark.feature("expert-kind-and-launch-pin")
@pytest.mark.parametrize("effort", ["high", "xhigh"])
def test_a_lineage_started_at_its_requested_effort_is_saved_at_that_effort(store: RedisStore, effort: str) -> None:
    assert expert_lineage.get(store, "sw", started(store, effort=effort).id).effort == effort


def _legacy(store: RedisStore, lineage_id: str, effort: str) -> None:
    """Overwrite a stored lineage's raw effort directly, simulating a record saved before max was refused."""
    key = store.key("sw", expert_lineage.LINEAGES)
    row = json.loads(store.redis.hget(key, lineage_id))
    row["effort"] = effort
    store.redis.hset(key, lineage_id, json.dumps(row))


@pytest.mark.feature("expert-kind-and-launch-pin")
def test_a_legacy_lineage_saved_at_max_resumes_and_reads_at_xhigh(store: RedisStore) -> None:
    lineage = started(store, effort="xhigh")
    _legacy(store, lineage.id, "max")
    assert expert_lineage.get(store, "sw", lineage.id).effort == "xhigh"
    agent = AgentRecord("expert@a1b2c3-0001", "expert", lineage.id, effort="max")
    assert expert_lineage.resumed(store, "sw", agent).effort == "xhigh"


class Resumed(BaseException):
    """What a resume was asked to reopen, raised to end the caller there."""


def _resuming(*asked: Any, **_: Any) -> Any:
    raise Resumed(next(item for item in asked if isinstance(item, AgentRecord)))


def _reopen(store: RedisStore, agent: AgentRecord, runtime: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dead_resume, "_owns", lambda *_: True)
    monkeypatch.setattr(dead_resume, "_reason", lambda *_: "")
    dead_resume.reopen("sw", store, MagicMock(), runtime, agent, 1)


def _restore(store: RedisStore, agent: AgentRecord, runtime: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(resume, "blocker", lambda *_, **__: "")
    monkeypatch.setattr(resume, "continuity_text", lambda *_: "")
    resume._attempt(store, "sw", agent, "", MagicMock(runtime=runtime), {"id": "t"})


def _recover(store: RedisStore, agent: AgentRecord, runtime: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import snapshot

    monkeypatch.setattr(resume, "blocker", lambda *_, **__: "")
    monkeypatch.setattr(resume, "_recovery_current", lambda *_: True)
    monkeypatch.setattr(snapshot, "worktrees", lambda *_: {})
    resume._recover_process(store, "sw", agent, None, MagicMock(runtime=runtime), "go on")


def _on_a_hive(store: RedisStore, agent: AgentRecord, runtime: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import orders

    consumer: Any = object.__new__(orders.Consumer)
    consumer.runtime, consumer.store, consumer.hive = runtime, store, "m1"
    monkeypatch.setattr(orders.Consumer, "_holding", lambda *_: agent)
    consumer.resume(MagicMock(slug="sw", text="go on"))


@pytest.mark.feature("expert-kind-and-launch-pin")
@pytest.mark.parametrize("path", [_reopen, _restore, _recover, _on_a_hive])
@pytest.mark.parametrize(
    ("saved", "reported", "held"),
    [
        ("high", "xhigh", "high"),
        ("high", "max", "high"),
        ("max", "xhigh", "xhigh"),
        ("max", "", "xhigh"),
        ("xhigh", "max", "xhigh"),
    ],
)
def test_every_resume_of_an_expert_takes_its_lineages_effort_over_the_reported_one(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, path: Any, saved: str, reported: str, held: str
) -> None:
    lineage = started(store, effort="xhigh" if saved == "max" else saved)
    if saved == "max":
        _legacy(store, lineage.id, "max")
    agent = AgentRecord("expert@a1b2c3-0001", "expert", lineage.id, effort=reported)
    runtime = MagicMock(resume=_resuming, recover=_resuming)
    with pytest.raises(Resumed) as seen:
        path(store, agent, runtime, monkeypatch)
    assert seen.value.args[0] == replace(agent, effort=held)


def test_a_hive_reaps_no_expert_whose_lineage_the_swarm_does_not_hold(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = MagicMock()
    with pytest.raises(SwarmError, match="no expert lineage expert-9"):
        _on_a_hive(store, AgentRecord("expert@a1b2c3-0001", "expert", "expert-9"), runtime, monkeypatch)
    runtime.reap.assert_not_called()


def test_a_resume_of_another_lane_keeps_the_agents_own_effort(store: RedisStore) -> None:
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1", effort="high")
    assert expert_lineage.resumed(store, "sw", agent) is agent


def test_an_unknown_lineage_is_refused_by_name(store: RedisStore) -> None:
    started(store)
    for call in (
        lambda: expert_lineage.get(store, "sw", "expert-9"),
        lambda: expert_lineage.get(store, "other", "expert-1"),
        lambda: expert_lineage.stop(store, "sw", "expert-9", MASTER, "gone", 2),
    ):
        with pytest.raises(SwarmError) as refused:
            call()
        assert str(refused.value) in (
            "swarm sw has no expert lineage expert-9",
            "swarm other has no expert lineage expert-1",
        )


@pytest.mark.feature("expert-mission-and-lineage")
def test_stop_ends_a_running_lineage_with_its_note_and_only_once(store: RedisStore) -> None:
    lineage, other = started(store, at=1), started(store, at=2)
    ended = expert_lineage.stop(store, "sw", "expert-1", "operator", "the order changed", 2_000)
    assert ended == replace(lineage, state="stopped", ended_by="operator", ended_at=2_000, note="the order changed")
    assert expert_lineage.get(store, "sw", "expert-1") == ended
    assert expert_lineage.running(store, "sw") == [other]
    assert indexed(store) == {"expert-2"}
    with pytest.raises(SwarmError) as refused:
        expert_lineage.stop(store, "sw", "expert-1", MASTER, "again", 3_000)
    assert str(refused.value) == "expert lineage expert-1 is stopped, not running"
    assert expert_lineage.get(store, "sw", "expert-1") == ended
    assert expert_lineage.running(store, "sw") == [other]


@pytest.mark.parametrize("note", ["", "   ", "\n\t"])
def test_a_stop_without_a_note_is_refused_and_leaves_the_lineage_running(store: RedisStore, note: str) -> None:
    lineage = started(store)
    with pytest.raises(SwarmError) as refused:
        expert_lineage.stop(store, "sw", "expert-1", MASTER, note, 2)
    assert str(refused.value) == "stopping a lineage needs a note that says why"
    assert expert_lineage.get(store, "sw", "expert-1") == lineage
    assert expert_lineage.running(store, "sw") == [lineage]


def test_a_lineage_that_ends_while_a_stop_is_written_is_not_ended_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble, StoreServer

    server = StoreServer()
    store, rival = (RedisStore(StoreDouble(server)) for _ in range(2))
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    started(store)
    real = expert_lineage.replace
    raced: list[str] = []

    def racing(found: Any, **changes: Any) -> Any:
        if not raced:
            raced.append("rival")
            expert_lineage.stop(rival, "sw", "expert-1", "operator", "rival got there first", 7)
        return real(found, **changes)

    monkeypatch.setattr(expert_lineage, "replace", racing)
    with pytest.raises(SwarmError) as refused:
        expert_lineage.stop(store, "sw", "expert-1", MASTER, "mine", 8)
    assert str(refused.value) == "expert lineage expert-1 is stopped, not running"
    kept = expert_lineage.get(store, "sw", "expert-1")
    assert (kept.ended_by, kept.ended_at, kept.note) == ("operator", 7, "rival got there first")
    assert expert_lineage.running(store, "sw") == []


def test_a_saved_mission_that_is_gone_or_changed_is_refused(store: RedisStore) -> None:
    lineage = started(store)
    missing = f"the saved mission of lineage expert-1 is missing or does not match {ADDRESS}"
    store.redis.hset(store.key("sw", "expert-missions"), DIGEST, GOOD + "one more line\n")
    with pytest.raises(SwarmError) as changed:
        expert_lineage.mission(store, "sw", lineage)
    store.redis.hdel(store.key("sw", "expert-missions"), DIGEST)
    with pytest.raises(SwarmError) as gone:
        expert_lineage.mission(store, "sw", lineage)
    assert str(changed.value) == str(gone.value) == missing


@pytest.mark.feature("expert-mission-and-lineage")
def test_a_mission_address_resolves_while_the_swarm_holds_that_text(store: RedisStore) -> None:
    resolves = Resolver("sw", store.redis)
    assert not resolves(ADDRESS)
    assert not expert_lineage.saved(store, "sw", DIGEST)
    started(store)
    assert resolves(ADDRESS)
    assert expert_lineage.saved(store, "sw", DIGEST)
    assert not resolves(f"mission:other/{DIGEST}")
    assert not resolves(f"mission:sw/{'0' * 64}")
    assert not resolves("mission:sw")
    assert not Resolver("sw", None)(ADDRESS)


@pytest.mark.feature("expert-launch-failure-reason")
def test_the_last_failed_launch_is_kept_beside_a_running_lineage_and_beside_no_other(store: RedisStore) -> None:
    lineage = started(store)
    record = stored(store, "expert-lineages")
    assert expert_lineage.launch_failures(store, "sw") == {}
    expert_lineage.launch_failed(store, "sw", "expert-1", EXPERT, "herdr down", 5)
    expert_lineage.launch_failed(store, "sw", "expert-1", SECOND_EXPERT, "no pane", 6)
    kept = {"expert-1": {"at": 6, "agent": SECOND_EXPERT, "reason": "no pane"}}
    assert expert_lineage.launch_failures(store, "sw") == kept
    assert (stored(store, "expert-lineages"), indexed(store)) == (record, {"expert-1"})
    assert expert_lineage.get(store, "sw", "expert-1") == lineage
    expert_lineage.stop(store, "sw", "expert-1", MASTER, "superseded", 7)
    assert expert_lineage.launch_failures(store, "sw") == {}
    expert_lineage.launch_failed(store, "sw", "expert-1", EXPERT, "too late", 8)
    expert_lineage.launch_failed(store, "sw", "expert-9", EXPERT, "no such lineage", 9)
    assert expert_lineage.launch_failures(store, "sw") == {}
    assert json.loads(stored(store, "expert-launch-failures")["expert-1"])["reason"] == "no pane"
    assert set(stored(store, "expert-lineages")) == {"expert-1"}


@pytest.mark.feature("expert-launch-failure-reason")
def test_a_launch_that_succeeds_drops_the_failure_kept_before_it(store: RedisStore) -> None:
    started(store)
    second = started(store, at=2)
    expert_lineage.launch_recovered(store, "sw", "expert-1")
    expert_lineage.launch_failed(store, "sw", "expert-1", EXPERT, "herdr down", 5)
    expert_lineage.launch_failed(store, "sw", second.id, SECOND_EXPERT, "no pane", 6)
    expert_lineage.launch_recovered(store, "sw", "expert-1")
    assert expert_lineage.launch_failures(store, "sw") == {
        second.id: {"at": 6, "agent": SECOND_EXPERT, "reason": "no pane"}
    }


@pytest.mark.feature("hub-admission-expert-room-reserve")
def test_the_room_hold_of_a_lineage_ends_after_its_limit_on_each_hive_and_starts_fresh_for_its_next_expert(
    store: RedisStore,
) -> None:
    started(store)
    limit = expert_lineage.HOLD_MS

    def held(hive: str, now: int) -> bool:
        return expert_lineage.room_held(store, "sw", "expert-1", hive, now)

    assert held("hive-a", 1_000)
    assert held("hive-a", 1_000 + limit - 1)
    assert not held("hive-a", 1_000 + limit)
    assert held("hive-b", 1_000 + limit)
    [first] = [key for key in store.redis.keys("*expert-room-holds*") if key.endswith("hive-a")]
    assert limit < store.redis.pttl(first) <= limit + expert_lineage.OPEN_MS
    store.redis.delete(first)
    assert held("hive-a", 1_000 + limit + expert_lineage.OPEN_MS)
    expert_lineage.launched(store, "sw", "expert-1")
    assert held("hive-a", 1_000 + 3 * limit)


@pytest.mark.feature("expert-launch-wait-reason")
def test_the_reason_a_launch_waits_is_kept_for_a_running_lineage_until_a_launch_fails_or_succeeds(
    store: RedisStore,
) -> None:
    started(store)
    second = started(store, at=2)
    assert expert_lineage.launch_waits(store, "sw") == {}
    expert_lineage.launch_waited(store, "sw", "expert-1", "no room", 5)
    expert_lineage.launch_waited(store, "sw", "expert-1", "no slot", 6)
    expert_lineage.launch_waited(store, "sw", second.id, "no room", 7)
    waits = {"expert-1": {"at": 6, "reason": "no slot"}, second.id: {"at": 7, "reason": "no room"}}
    assert expert_lineage.launch_waits(store, "sw") == waits
    expert_lineage.launch_recovered(store, "sw", "expert-1")
    assert expert_lineage.launch_waits(store, "sw") == {second.id: waits[second.id]}
    expert_lineage.launch_failed(store, "sw", second.id, EXPERT, "herdr down", 8)
    assert expert_lineage.launch_waits(store, "sw") == {}
    expert_lineage.launch_waited(store, "sw", second.id, "no room", 9)
    expert_lineage.stop(store, "sw", second.id, MASTER, "superseded", 10)
    assert expert_lineage.launch_waits(store, "sw") == {}


@pytest.mark.feature("seat-priority-overdue")
def test_a_lineage_refusal_keeps_its_first_wait_time_across_refreshes(store: RedisStore) -> None:
    started(store)
    expert_lineage.launch_waited(store, "sw", "expert-1", "no account", 5)
    expert_lineage.launch_waited(store, "sw", "expert-1", "no slot", 100)
    raw = json.loads(store.redis.hget(store.key("sw", expert_lineage.WAITS), "expert-1"))
    assert raw["since"] == 5
    assert expert_lineage.launch_waits(store, "sw")["expert-1"] == {"at": 100, "reason": "no slot"}
