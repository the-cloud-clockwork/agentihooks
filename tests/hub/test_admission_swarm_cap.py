import json
from dataclasses import replace
from email.message import Message
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError

import pytest

from scripts.hub import admission
from scripts.swarm.store import PREFIX, AgentRecord, SwarmConfig, SwarmError
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig
from tests.swarm.test_readiness import task

KEY = f"{PREFIX}:{SLUG}:admitting"


def execution(rig: SimpleNamespace, lane: str, state: str, hive: str, slug: str = SLUG) -> None:
    name = rig.store.next_name(slug, lane)
    record = AgentRecord(name, lane, "", seat=f"{name}@{slug}", started_at=1, hive=hive)
    agent = rig.store.start_execution(slug, record)
    rig.store.put_agent(slug, replace(agent, state=state))


def second_hub(rig: SimpleNamespace) -> admission.Admission:
    other = admission.Admission(rig.store, rig.ledger, rig.admitter.source, clock=lambda: 7_000)
    other.view = rig.admitter.view
    return other


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("state", ["working", "starting", "idle", "handoff"])
def test_an_offer_at_the_swarm_cap_is_held_before_the_claim_with_agents_of_every_hive_counted(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    rig.store.update(SLUG, max_agents=2)
    execution(rig, "eng", "working", "hive-b")
    execution(rig, "ci", state, "hive-c")

    assert rig.admitter.admit(SLUG, ask()) == {"held": "2 of 2 agents in the swarm"}
    assert "task=t1 hive=hive-a refused: 2 of 2 agents in the swarm" in capsys.readouterr().err
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"
    assert len(rig.store.agents(SLUG)) == 2
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_an_offer_below_the_swarm_cap_is_admitted_with_only_live_workers_of_that_swarm_counted(
    rig: SimpleNamespace,
) -> None:
    rig.store.update(SLUG, max_agents=4)
    execution(rig, "review", "starting", "hive-b")
    execution(rig, "master", "working", "hive-a")
    execution(rig, "slave", "working", "hive-a")
    execution(rig, "eng", "ended", "hive-b")
    execution(rig, "plan", "finished", "hive-c")
    rig.store.create(SwarmConfig("other", "/repo", 2, 2))
    execution(rig, "eng", "working", "hive-a", "other")

    first = rig.admitter.admit(SLUG, ask())

    assert first["hive"] == "hive-a"
    assert rig.store.claimant(SLUG, "t1") == first["name"]
    assert rig.admitter.admit(SLUG, ask()) == first
    assert rig.store.redis.get(KEY) is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_swarm_cap_of_zero_skips_the_count_and_the_lock(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_agents=0)
    execution(rig, "eng", "working", "hive-b")
    rig.store.redis.set(KEY, "another admission")

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert rig.store.redis.get(KEY) == "another admission"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_two_hubs_admitting_for_two_hives_never_both_claim_the_last_swarm_slot(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other, claim = second_hub(rig), rig.admitter._claim
    raced: list[dict[str, Any] | None] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        assert 0 < rig.store.redis.pttl(KEY) <= admission.SWARM_TURN_S * 1000
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return claim(*args)

    monkeypatch.setattr(rig.admitter, "_claim", racing)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    assert raced == [{"held": admission.SWARM_BUSY}]
    assert rig.store.claimant(SLUG, "t2") is None
    assert other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")) == {"held": "1 of 1 agents in the swarm"}


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_an_offer_is_held_once_the_wait_for_a_busy_swarm_turn_ends(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=2)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    rig.store.redis.set(KEY, "another admission", px=3000)

    assert rig.admitter.admit(SLUG, ask()) == {"held": admission.SWARM_BUSY}
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("cap", [1, 2])
def test_the_swarm_lock_is_let_go_once_the_claimed_agent_is_recorded_and_counted(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, cap: int
) -> None:
    rig.store.update(SLUG, max_agents=cap)
    monkeypatch.setattr(admission, "SWARM_WAIT_S", 0)
    other, mark = second_hub(rig), rig.admitter._mark
    raced: list[Any] = []

    def racing(*args: Any) -> dict[str, Any] | None:
        raced.append(other.admit(SLUG, ask(hive="hive-b", task="t2", lane="ci")))
        return mark(*args)

    monkeypatch.setattr(rig.admitter, "_mark", racing)

    assert rig.admitter.admit(SLUG, ask())["hive"] == "hive-a"
    [second] = raced
    if cap == 1:
        assert second == {"held": "1 of 1 agents in the swarm"}
    else:
        assert second["hive"] == "hive-b"


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_a_failed_start_lets_the_swarm_lock_go_and_a_lapsed_lock_undoes_the_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=1)
    start = rig.store.start_execution

    def broken(*args: Any) -> AgentRecord:
        raise RuntimeError("no execution")

    monkeypatch.setattr(rig.store, "start_execution", broken)
    with pytest.raises(RuntimeError, match="no execution"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(KEY) is None

    def lapsed(*args: Any) -> AgentRecord:
        rig.store.redis.set(KEY, "new owner")
        return start(*args)

    monkeypatch.setattr(rig.store, "start_execution", lapsed)
    with pytest.raises(SwarmError, match="lapsed before the agent was recorded"):
        rig.admitter.admit(SLUG, ask())
    assert rig.store.redis.get(KEY) == "new owner"
    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.store.agents(SLUG) == []
    assert rig.rows["t1"]["state"] == "open"


REPLY_ROWS = 150


def refuse_long_replies(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    select, judge = rig.ledger.tasks_where, rig.ledger.focus_verdicts

    def bounded(rows: list[Any]) -> None:
        if len(rows) > limit:
            raise HTTPError("tasks", 413, "ledger refused", Message(), None)

    def selected(slug: str, **filters: Any) -> list[dict[str, Any]]:
        rows = select(slug, **filters)
        bounded(rows)
        return rows

    def judged(slug: str, target: str) -> dict[str, Any] | None:
        found = judge(slug, target)
        bounded(found["tasks"] if found else [])
        return found

    monkeypatch.setattr(rig.ledger, "tasks_where", selected)
    monkeypatch.setattr(rig.ledger, "focus_verdicts", judged)


def waiting_handoffs(rig: SimpleNamespace, count: int) -> None:
    for number in range(count):
        row = task(f"h{number:03}")
        rig.found["tasks"].append(row)
        envelope = {"reason": "quota", "time": "1970-01-01T00:00:05+00:00"}
        rig.store.put_handoff(SLUG, row["id"], "handoff", envelope=envelope)


@pytest.mark.feature("hub-admission-swarm-max-agents")
def test_waiting_handoffs_are_ranked_when_no_ledger_reply_can_hold_every_open_task(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, max_agents=4)
    waiting_handoffs(rig, 320)
    refuse_long_replies(rig, monkeypatch, REPLY_ROWS)
    from tests.hub.test_handoff_ranking import ranker

    ranker(rig).poll()

    assert rig.admitter.admit(SLUG, ask()) == {"held": "place kept for waiting handoff h000"}
    assert len(json.loads(rig.store.redis.get(f"{PREFIX}:{SLUG}:ready-handoffs"))["tasks"]) == 320


@pytest.mark.feature("hub-admission-swarm-max-agents")
@pytest.mark.parametrize("live", [0, 2])
def test_an_unreadable_handoff_ranking_is_logged_once_and_the_cap_still_holds(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], live: int
) -> None:
    rig.store.update(SLUG, max_agents=2)
    for _ in range(live):
        execution(rig, "eng", "working", "hive-b")
    waiting_handoffs(rig, 1)
    select = rig.ledger.tasks_where

    def refused(slug: str, **filters: Any) -> list[dict[str, Any]]:
        if "open" in filters.get("states", ()):
            raise HTTPError("tasks", 413, "ledger refused", Message(), None)
        return select(slug, **filters)

    monkeypatch.setattr(rig.ledger, "tasks_where", refused)

    from tests.hub.test_handoff_ranking import ranker

    ranker(rig).poll()
    answer = rig.admitter.admit(SLUG, ask())

    if live:
        assert answer == {"held": "2 of 2 agents in the swarm"}
    else:
        assert answer["hive"] == "hive-a"
    logged = capsys.readouterr().err
    assert logged.count("handoff ranking refresh failed") == 1
    assert "HTTPError: HTTP Error 413: ledger refused" in logged
    assert logged.count("handoff ranking not read") == (0 if live else 1)
