"""Hub admission judged by the asking hive's pod, with the pod identity switch on and off."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import updater
from scripts.hive import pod_identity, registry
from tests.hub.test_admission import LAUNCH, SLUG, ask
from tests.hub.test_admission import rig as rig

OLD, NEW = "2.17.825", "2.17.843"
HANDED_AT = 7_000


@pytest.fixture(autouse=True)
def _redis_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")


def two_releases(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, last: str) -> None:
    """Hive hive-a mid update: pod-0 on the old release, pod-1 on the hub's, ``last`` the release beaten last."""
    monkeypatch.setattr(updater, "installed_version", lambda: NEW)
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000, "version": last})
    registry.join(rig.store.redis, "hive-a", "pod-0", 6_000, version=OLD)
    registry.join(rig.store.redis, "hive-a", "pod-1", 6_000, version=NEW)


@pytest.mark.feature("hive-pod-identity")
def test_the_agent_record_names_the_asking_pod(rig: SimpleNamespace) -> None:
    admitted = rig.admitter.admit(SLUG, ask(member="pod-1"))

    assert rig.store.execution(SLUG, admitted["task"]["execution_id"]).member == "pod-1"


@pytest.mark.feature("hive-pod-identity")
def test_a_record_names_no_pod_when_the_ask_names_none_or_the_switch_is_off(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    unnamed = rig.admitter.admit(SLUG, ask())
    assert "member" not in rig.store.execution(SLUG, unnamed["task"]["execution_id"]).row()

    monkeypatch.setenv(pod_identity.SETTING, "false")
    off = rig.admitter.admit(SLUG, ask(task="t2", lane="ci", member="pod-1"))
    assert "member" not in rig.store.execution(SLUG, off["task"]["execution_id"]).row()
    assert rig.admitter.launched(SLUG, ask(task="t2", lane="ci", member="pod-1", launch=LAUNCH)) is True
    assert "member" not in rig.store.execution(SLUG, off["task"]["execution_id"]).row()


@pytest.mark.feature("hive-pod-identity")
def test_the_launch_report_names_the_pod_that_launched_the_agent(rig: SimpleNamespace) -> None:
    admitted = rig.admitter.admit(SLUG, ask(member="pod-0"))

    assert rig.admitter.launched(SLUG, ask(member="pod-1", launch=LAUNCH)) is True

    launched = rig.store.execution(SLUG, admitted["task"]["execution_id"])
    assert (launched.member, launched.harness) == ("pod-1", "codex")


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("last", [OLD, NEW])
def test_only_the_pod_older_than_the_hub_is_refused(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], last: str
) -> None:
    two_releases(rig, monkeypatch, last)
    older = f"release {OLD} of pod pod-0 below hub release {NEW}"

    assert rig.admitter.admit(SLUG, ask(member="pod-0")) == {"held": older}
    assert rig.store.agents(SLUG) == []
    assert capsys.readouterr().err == f"hub: events admission swarm={SLUG} task=t1 hive=hive-a refused: {older}\n"

    admitted = rig.admitter.admit(SLUG, ask(member="pod-1"))
    assert (admitted["hive"], rig.store.claimant(SLUG, "t1")) == ("hive-a", admitted["name"])


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize(("switch", "member"), [("true", ""), ("false", "pod-1")])
@pytest.mark.parametrize("last", [OLD, NEW])
def test_an_ask_without_a_pod_or_with_the_switch_off_is_judged_by_the_release_of_the_hive(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, member: str, last: str
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    two_releases(rig, monkeypatch, last)

    admitted = rig.admitter.admit(SLUG, ask(**({"member": member} if member else {})))

    if last == OLD:
        assert admitted == {"held": f"release {OLD} below hub release {NEW}"}
    else:
        assert admitted["hive"] == "hive-a"


@pytest.mark.feature("hive-pod-identity")
def test_a_pod_whose_release_is_unknown_is_judged_by_the_release_of_its_hive(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_releases(rig, monkeypatch, OLD)

    held = rig.admitter.admit(SLUG, ask(member="pod-2"))

    assert held == {"held": f"release {OLD} below hub release {NEW}"}


@pytest.mark.feature("hive-pod-identity")
def test_a_pinned_hive_keeps_its_older_pod(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    two_releases(rig, monkeypatch, OLD)
    registry.beat(rig.store.redis, "hive-a", {"pinned": "yes"})

    assert rig.admitter.admit(SLUG, ask(member="pod-0"))["hive"] == "hive-a"


def handed_off(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, *, leaves: bool = True) -> dict[str, Any]:
    """Task t1 back in the queue after its agent on pod-0 of hive-a handed off, with pod-1 still beating; the ask a
    hive then makes for it."""
    redis = rig.store.redis
    registry.beat(redis, "hive-a", {"heartbeat_at": HANDED_AT})
    registry.join(redis, "hive-a", "pod-0", HANDED_AT)
    registry.join(redis, "hive-a", "pod-1", HANDED_AT)
    first = rig.admitter.admit(SLUG, ask(member="pod-0"))
    handed_at = datetime.fromtimestamp(HANDED_AT / 1000, UTC).isoformat()
    rig.store.put_handoff(SLUG, "t1", "carry on", envelope={"agent": first["name"], "time": handed_at})
    assert rig.admitter.reopen(SLUG, ask(member="pod-0")) is True
    redis.delete(rig.store.key(SLUG, "history"))
    if leaves:
        monkeypatch.setattr(registry, "wall_ms", lambda: HANDED_AT)
        assert registry.leave(redis, "hive-a", "pod-0", registry.Drain("pod-0", "the hive is stopping")) is True
    return ask(generation=rig.rows["t1"]["claim_generation"])


def at(rig: SimpleNamespace, now: int) -> None:
    rig.admitter.clock = lambda: now


KEPT = "the task is workstation off the root hive, pinned to another hive or needs what the hive lacks"


@pytest.mark.feature("hive-pod-identity")
def test_a_task_a_stopping_pod_handed_off_is_kept_for_its_sibling_for_a_minute(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    again = handed_off(rig, monkeypatch)

    at(rig, HANDED_AT)
    assert rig.admitter.admit(SLUG, {**again, "hive": "hive-b"}) == {"held": KEPT, "wait_ms": 60_000}
    at(rig, HANDED_AT + 59_999)
    assert rig.admitter.admit(SLUG, {**again, "hive": "hive-b"}) == {"held": KEPT, "wait_ms": 1}
    assert rig.store.claimant(SLUG, "t1") is None

    at(rig, HANDED_AT + 60_000)
    assert rig.admitter.admit(SLUG, {**again, "hive": "hive-b"})["hive"] == "hive-b"


@pytest.mark.feature("hive-pod-identity")
def test_the_sibling_takes_the_handed_off_task_at_once(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    again = handed_off(rig, monkeypatch)

    assert rig.admitter.admit(SLUG, {**again, "member": "pod-1"})["hive"] == "hive-a"


@pytest.mark.feature("hive-pod-identity")
def test_the_stopping_pod_cannot_take_its_own_task_back(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    again = handed_off(rig, monkeypatch)

    assert rig.admitter.admit(SLUG, {**again, "member": "pod-0"}) == {"held": "the hive is draining"}


@pytest.mark.feature("hive-pod-identity")
def test_the_minute_starts_when_the_agent_ended_if_that_came_after_its_handoff(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    again = handed_off(rig, monkeypatch)
    name = rig.store.handoff_envelope(SLUG, "t1")["agent"]
    ended = {"name": name, "task": "t1", "lane": "eng", "state": "finished", "ended_at": 20_000}
    rig.store.redis.rpush(rig.store.key(SLUG, "history"), json.dumps(ended))

    at(rig, 79_999)
    assert rig.admitter.admit(SLUG, {**again, "hive": "hive-b"}) == {"held": KEPT, "wait_ms": 1}


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("why", ["switch off", "pod stays", "no sibling", "hive drains"])
def test_any_hive_takes_a_handed_off_task_at_once_without_a_stopping_pod_and_a_sibling(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    again = handed_off(rig, monkeypatch, leaves=why != "pod stays")
    if why == "switch off":
        monkeypatch.setenv(pod_identity.SETTING, "false")
    if why == "no sibling":
        registry.leave(rig.store.redis, "hive-a", "pod-1", registry.Drain("pod-1", "the hive is stopping"))
    if why == "hive drains":
        registry.update(rig.store.redis, "hive-a", ["draining=yes"])

    assert rig.admitter.admit(SLUG, {**again, "hive": "hive-b"})["hive"] == "hive-b"
