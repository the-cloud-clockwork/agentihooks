import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hub import registry
from scripts.swarm import swarm_priority
from tests.hub.test_admission import SLUG, ask, rig, task
from tests.hub.test_admission_swarm_cap import refuse_long_replies, waiting_handoffs

pytestmark = pytest.mark.feature("hub-admission-swarm-max-agents")
_fixtures = rig


def ranker(rig: SimpleNamespace) -> Any:
    from scripts.hub.handoff_ranking import HandoffRanking

    return HandoffRanking(
        store=rig.store,
        ledger=rig.ledger,
        source=rig.admitter.source,
        clock=rig.admitter.clock,
        view=rig.admitter.view,
    )


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_admission_with_two_thousand_tasks_and_eighteen_hundred_handoffs_reads_only_kept_ranks(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1_800)
    rig.found["tasks"].extend(task(f"new{number}") for number in range(198))
    assert len(rig.found["tasks"]) == 2_000
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    select = Mock(wraps=rig.ledger.tasks_where)
    judge = Mock(wraps=rig.ledger.focus_verdicts)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)
    monkeypatch.setattr(rig.ledger, "focus_verdicts", judge)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}

    assert all(call.kwargs.get("states") == ("claimed", "pr") for call in select.call_args_list)
    assert all(call.args == (SLUG, "tasks/t1") for call in judge.call_args_list)
    assert "handoff ranking not read" not in capsys.readouterr().err


@pytest.mark.parametrize("age", [0, 60_001, 120_000])
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_kept_handoff_ranking_remains_usable_for_two_minutes(rig: SimpleNamespace, age: int) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000 - age)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}


@pytest.mark.parametrize(
    "saved",
    [
        None,
        "{",
        json.dumps({"at": -113_001, "tasks": []}),
        json.dumps({"at": 7_000, "tasks": [None]}),
        json.dumps({"at": 7_000, "tasks": [{"task": "h000"}]}),
    ],
)
@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_admission_continues_with_one_line_when_kept_ranks_are_missing_old_or_unreadable(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], saved: str | None
) -> None:
    rig.store.update(SLUG, max_agents=4)
    if saved is not None:
        rig.store.redis.set(rig.store.key(SLUG, swarm_priority.READY), saved)
    ranking = Mock(side_effect=AssertionError("admission performed ranking"))
    monkeypatch.setattr(rig.admitter.view, "handoffs", ranking)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"

    ranking.assert_not_called()
    logged = [line for line in capsys.readouterr().err.splitlines() if "handoff ranking not read" in line]
    assert len(logged) == 1
    assert "kept ranking" in logged[0]


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_background_ranking_is_bounded_and_admissions_do_not_refresh_it(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1_800)
    rig.found["tasks"].extend(task(f"new{number}") for number in range(198))
    refuse_long_replies(rig, monkeypatch, 100)
    refresh = ranker(rig)
    refresh.poll()
    saved = rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY))
    assert len(json.loads(saved)["tasks"]) == 1_800
    select = Mock(wraps=rig.ledger.tasks_where)
    monkeypatch.setattr(rig.ledger, "tasks_where", select)

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}
    refresh.poll()
    assert all(call.kwargs.get("states") == ("claimed", "pr") for call in select.call_args_list)


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_legacy_cleanup_only_removes_finished_handoffs_and_runs_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 320)
    for row in rig.found["tasks"]:
        if row["id"].startswith("h"):
            row["state"] = "done" if row["id"] != "h000" else "open"
    refuse_long_replies(rig, monkeypatch, 100)
    ranker(rig).poll()
    envelopes = rig.store.handoff_envelopes(SLUG, [f"h{number:03}" for number in range(320)])
    assert {task for task, envelope in envelopes.items() if envelope is not None} == {"h000"}
    assert rig.store.handoff(SLUG, "h001") == ""
    assert rig.store.handoff(SLUG, "h000") == "handoff"
    rig.store.put_handoff(SLUG, "h001", "late record", envelope={"reason": "quota"})

    ranker(rig).poll()

    assert rig.store.handoff(SLUG, "h001") == "late record"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_failed_background_read_keeps_the_last_successful_ranking(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 6_000)
    saved = rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY))
    monkeypatch.setattr(rig.admitter.view, "handoffs", Mock(side_effect=RuntimeError("ledger unavailable")))

    ranker(rig).poll()

    assert rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)) == saved
    assert capsys.readouterr().err.count("handoff ranking refresh failed") == 1


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_completed_handoff_in_kept_ranks_never_holds_new_work(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 1)
    swarm_priority.publish(rig.store, SLUG, [{"task": "h000", "lane": "eng", "at": 5_000}], 7_000)
    rig.store.clear_handoff(SLUG, "h000")

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_the_ranking_reactor_has_singleton_ownership() -> None:
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus

    bus: Any = open_bus(BusConfig())
    try:
        configured = registry.configured(bus)
        reactor = next(reactor for reactor in configured if reactor.name == "handoff-ranking")
        assert reactor.singleton
        assert reactor.poll is not None
        assert reactor.name in configured.detached
    finally:
        bus.close()
