from types import SimpleNamespace

import pytest

from scripts.hive import admission as hive_admission
from scripts.hive import registry
from scripts.hub import admission
from scripts.swarm import readiness, swarm_priority
from scripts.swarm.health import spawn_stall
from tests.hub.test_admission import SLUG, ask, rig, task
from tests.hub.test_admission_lane_cap import agent
from tests.hub.test_handoff_ranking import ranker

FEATURE = "unplaceable-task-keeps-no-place"
KEPT = {"held": "place kept for ordered focused task t1"}
pytestmark = pytest.mark.feature("unplaceable-task-keeps-no-place")
_fixtures = rig


def fleet(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, **ordered: object) -> None:
    """A root hive that takes no engineer work, a live cluster hive and two ready tasks, the ordered one first."""
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    rig.store.update(SLUG, max_agents=4)
    for hive, excluded in ((readiness.ROOT, "eng"), ("hive-a", "master")):
        registry.beat(rig.store.redis, hive, {"heartbeat_at": 6_000})
        registry.update(rig.store.redis, hive, [f"excluded={excluded}"])
    rig.found["tasks"][0].update(ordered={"at": 6_000}, **ordered)
    rig.found["tasks"].append(task("next"))
    rig.rows["next"] = rig.found["tasks"][-1]
    rig.found["freezes"] = [{"verb": "focus", "target": "lane:eng", "by": "operator", "at": 1}]


@pytest.mark.parametrize("ordered", [{"workstation": True}, {"hive": "gone"}, {"needs": ["gpu"]}])
@pytest.mark.parametrize("producer", ["hub", "tick"])
@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_an_ordered_task_no_live_hive_may_take_leaves_the_place_to_the_next_task(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, producer: str, ordered: dict[str, object]
) -> None:
    fleet(rig, monkeypatch, **ordered)
    if producer == "hub":
        ranker(rig).poll()
    else:
        swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)

    admitted = rig.admitter.admit(SLUG, ask(task="next"))

    assert admitted["hive"] == "hive-a"
    assert rig.store.claimant(SLUG, "next") == admitted["name"]


@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_an_ordered_task_with_a_live_hive_keeps_its_place(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch)
    ranker(rig).poll()

    assert rig.admitter.admit(SLUG, ask(task="next")) == KEPT


@pytest.mark.parametrize("why", ["draining", "silent"])
@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_a_hive_that_drains_or_went_silent_takes_no_task(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    fleet(rig, monkeypatch, hive="hive-b")
    registry.beat(rig.store.redis, "hive-b", {"heartbeat_at": 6_000 if why == "draining" else -registry.LIVE_MS})
    if why == "draining":
        registry.update(rig.store.redis, "hive-b", ["draining=yes"])
    ranker(rig).poll()

    assert rig.admitter.admit(SLUG, ask(task="next"))["hive"] == "hive-a"


@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_the_stall_finding_names_the_task_that_keeps_the_place_and_its_last_refusal(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch)
    ranker(rig).poll()
    now = 5_000 + spawn_stall.STALL_MS
    spawn_stall.save(rig.store, SLUG, {"since": 5_000, "launch": 0, "at": now})
    kept = [{"task": "t1", "lane": "eng", "at": 6_000, "focused": True}]
    swarm_priority.publish(rig.store, SLUG, kept, now)

    [unasked] = spawn_stall.findings(rig.store, SLUG)
    monkeypatch.setattr(rig.admitter, "_account_hold", lambda *_: "no account has quota")
    assert rig.admitter.admit(SLUG, ask()) == {"held": "no account has quota"}
    [refused] = spawn_stall.findings(rig.store, SLUG)

    assert unasked.evidence[1] == "The next free place is kept for ordered focused task t1, which no hive asked for"
    assert refused.evidence[1] == (
        "The next free place is kept for ordered focused task t1, last refused on hive-a: no account has quota"
    )


@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_a_refusal_of_another_task_is_not_taken_for_that_of_the_kept_one(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch)
    ranker(rig).poll()
    assert rig.admitter.admit(SLUG, ask(task="next")) == KEPT

    assert [swarm_priority.refusal(rig.store, SLUG, name, 0) for name in ("t1", "next")] == ["", ""]


@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_the_refusal_is_kept_for_the_task_behind_a_leader_whose_lane_is_full(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch)
    for name in ("a", "b"):
        agent(rig, "ci", name)
    ranked = [{"task": name, "lane": lane, "at": 1, "focused": True} for name, lane in (("t2", "ci"), ("t1", "eng"))]
    swarm_priority.publish(rig.store, SLUG, ranked, 7_000)
    assert rig.admitter.admit(SLUG, ask(task="next")) == KEPT
    monkeypatch.setattr(rig.admitter, "_account_hold", lambda *_: "no account has quota")

    rig.admitter.admit(SLUG, ask())

    assert swarm_priority.refusal(rig.store, SLUG, "t1", 0) == "hive-a: no account has quota"


@pytest.mark.parametrize("busy", [hive_admission.ADMITTING, admission.BUSY, admission.SWARM_BUSY])
@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_an_admission_in_progress_is_no_refusal(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, busy: str
) -> None:
    fleet(rig, monkeypatch)
    ranker(rig).poll()
    monkeypatch.setattr(rig.admitter, "_account_hold", lambda *_: busy)

    assert rig.admitter.admit(SLUG, ask()) == {"held": busy}
    assert swarm_priority.refusal(rig.store, SLUG, "t1", 0) == ""


@pytest.mark.feature("unplaceable-task-keeps-no-place")
def test_the_fresh_check_is_registered_and_sees_a_lost_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS[FEATURE]() is True
    monkeypatch.setattr(readiness, "unplaceable", lambda *_: "")
    assert fresh_proof.CHECKS[FEATURE]() is False
