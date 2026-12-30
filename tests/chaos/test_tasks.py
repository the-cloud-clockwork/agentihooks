import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from tests.chaos import gate, tasks
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

CUT = 5_000


def _write(path: Path, *lines: dict[str, object]) -> None:
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")


def _launched(at: int, name: str, **said: object) -> dict[str, object]:
    return {"t": at, "kind": "launched", "task": "t1", "name": name, **said}


def _told(tmp_path: Path, *lines: dict[str, object]) -> dict[str, Any]:
    path = tmp_path / "tasks.jsonl"
    _write(path, *lines)
    return tasks.history(path, ["t1"], CUT)


def test_content_seeds_the_given_count_of_ready_tasks_in_the_eng_lane() -> None:
    seed = tasks.content(3)

    assert len(seed["tasks"]) == 3
    assert all(task["lane"] == tasks.LANE for task in seed["tasks"])
    assert seed["phases"] and seed["title"]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_an_agent_at_work_at_the_cut_ended_there_and_its_own_resume_is_the_one_successor(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(1_000, "a", conversation=True), _launched(7_000, "a", resumed=True))

    one = found["t1"]
    ends = [(window["reaped_at"], window["ended_by_the_cut"]) for window in one["owners"]]
    assert ends == [(CUT, True), (None, False)]
    assert (one["interrupted"], one["successors_after_the_cut"], one["resumed"]) == (True, 1, True)
    assert (one["one_owner_at_every_moment"], one["working_at_the_end"]) == (True, True)
    assert tasks.misses(found) == []
    assert tasks.way(one) == "resumed by its own agent"


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_an_agent_that_recorded_no_conversation_is_followed_by_one_fresh_agent(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(1_000, "a"), _launched(7_000, "b"))

    assert tasks.misses(found) == []
    assert tasks.way(found["t1"]) == "taken by a fresh agent"


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_a_task_first_launched_after_the_cut_was_never_interrupted_and_is_a_miss(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(7_000, "a"))

    assert found["t1"]["interrupted"] is False
    assert tasks.misses(found) == ["task t1 was held by no agent when the power was cut"]
    assert tasks.way(found["t1"]) == "held by no agent at the cut"


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_a_task_with_no_successor_after_the_cut_is_a_miss(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(1_000, "a"))

    assert found["t1"]["working_at_the_end"] is False
    assert tasks.misses(found) == ["task t1 had 0 successors after the cut, not one"]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_a_task_with_two_successors_after_the_cut_is_a_miss(tmp_path: Path) -> None:
    found = _told(
        tmp_path,
        _launched(1_000, "a"),
        _launched(6_000, "b"),
        {"t": 6_500, "kind": "reaped", "task": "t1", "name": "b"},
        _launched(7_000, "c"),
    )

    assert found["t1"]["one_owner_at_every_moment"] is True
    assert tasks.misses(found) == ["task t1 had 2 successors after the cut, not one"]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_two_agents_that_hold_one_task_at_the_same_moment_are_a_miss(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(1_000, "a"), _launched(6_000, "b"), _launched(7_000, "c"))

    assert found["t1"]["one_owner_at_every_moment"] is False
    assert tasks.misses(found) == [
        "task t1 had 2 successors after the cut, not one",
        "task t1 had two owners holding it at the same time",
    ]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
def test_a_successor_that_ended_before_the_play_did_is_a_miss(tmp_path: Path) -> None:
    found = _told(
        tmp_path,
        _launched(1_000, "a"),
        _launched(7_000, "b"),
        {"t": 8_000, "kind": "reaped", "task": "t1", "name": "b"},
    )

    assert tasks.misses(found) == ["task t1 has no agent at work at the end of the play"]


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
@pytest.mark.parametrize(
    ("conversation", "resumed", "said"),
    [(True, False, "replaced by a fresh agent"), (False, True, "resumed")],
)
def test_a_successor_that_came_the_other_way_than_its_agents_conversation_asks_is_a_miss(
    tmp_path: Path, conversation: bool, resumed: bool, said: str
) -> None:
    found = _told(tmp_path, _launched(1_000, "a", conversation=conversation), _launched(7_000, "b", resumed=resumed))

    assert tasks.misses(found) == [f"task t1 was {said}, against what its agent had recorded of a conversation"]


@pytest.mark.feature("late-resume-gives-way-within-the-aim")
def test_a_play_whose_seconds_and_the_wait_for_an_unanswered_resume_pass_the_aim_is_a_miss(tmp_path: Path) -> None:
    found = _told(tmp_path, _launched(1_000, "a"), _launched(7_000, "b"))
    wait_s = tasks.RESUME_DEADLINE_MS / 1000
    late = gate.AIM_S - wait_s + 0.5

    assert wait_s < gate.AIM_S
    assert tasks.misses(found, gate.AIM_S - wait_s, gate.AIM_S) == []
    assert tasks.misses(found, late, gate.AIM_S) == [
        f"the agents were at work {late} s after the servers started; with the {wait_s:g} s the hub waits"
        f" for a resume order nobody answers that is past the aim of {gate.AIM_S:g} s"
    ]
    assert tasks.misses({}, gate.AIM_S, gate.AIM_S) == []


def test_history_reads_nothing_for_a_journal_that_was_never_written(tmp_path: Path) -> None:
    found = tasks.history(tmp_path / "missing.jsonl", ["t1"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 0
    assert found["t1"]["working_at_the_end"] is False


def test_history_skips_a_journal_line_cut_off_mid_write(tmp_path: Path) -> None:
    path = tmp_path / "tasks.jsonl"
    path.write_text(json.dumps(_launched(1_000, "a")) + '\n{"t": 2000, "ki')

    found = tasks.history(path, ["t1"], cut_at_ms=0)

    assert found["t1"]["successors_after_the_cut"] == 1


@pytest.mark.feature("power-cut-plays-interrupted-tasks")
@pytest.mark.parametrize("identity", [None, "false"])
def test_the_tasks_report_proves_its_own_agents_gone_after_the_cut(
    monkeypatch: pytest.MonkeyPatch, identity: str | None
) -> None:
    from scripts.hive import pod_identity, reports
    from scripts.swarm.store import AgentRecord

    if identity is None:
        monkeypatch.delenv(pod_identity.SETTING, raising=False)
    else:
        monkeypatch.setenv(pod_identity.SETTING, identity)
    monkeypatch.setattr(pod_identity.registry, "member_name", lambda: "chaos-pod")
    monkeypatch.setattr(tasks, "now_ms", lambda: CUT + 2_000)
    store = SimpleNamespace(redis=StoreDouble())
    runtime = Mock(spec=tasks.StandIn)
    runtime.names.return_value = ["original"]
    runtime.panes.return_value = ["original-pane"]
    runtime.admitted.return_value = {}
    agent = AgentRecord(
        "original",
        tasks.LANE,
        "t1",
        hive="chaos-hive",
        runtime_target={"host_id": "chaos-hive"},
        member=pod_identity.name(),
        pane_id="original-pane",
        launched_at=CUT - 1_000,
    )
    observed = reports.Reports(store.redis)

    def beat(started_at: int) -> None:
        stopping = Event()
        monkeypatch.setattr(stopping, "wait", lambda _: stopping.set())
        tasks._beat_report(store, "chaos-hive", runtime, started_at, stopping)

    beat(CUT - 2_000)
    assert not observed.gone(agent)

    runtime.names.return_value = []
    runtime.panes.return_value = []
    beat(CUT + 1_000)
    assert observed.gone(agent)
