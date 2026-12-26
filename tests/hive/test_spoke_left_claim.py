"""A claim whose owner holds no reservation for the offer ends at the next take; one with a reservation holds."""

import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import left_claim_ends
from scripts.hive import pod_identity, presence, registry
from scripts.hive.spoke import Spoke, claim_key, reservation_key
from scripts.swarm import fresh_proof
from tests.hive.test_spoke import claim, reading
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import rig as rig

pytestmark = pytest.mark.unit
OWNER = "hive-owner"


def spoke_of(rig: SimpleNamespace, hive: str = "hive-a") -> Spoke:
    config = replace(rig.config, hive=hive)
    return Spoke(config, rig.bus, rig.runtime, rig.tasks, reading, clock=lambda: rig.clock.now)


def beating(rig: SimpleNamespace, hive: str = OWNER, pod: str = "") -> None:
    rig.clock.now = rig.config.policy.ack_wait_ms
    named = {pod_identity.FIELD: pod} if pod else {}
    value = {"heartbeat_ms": rig.clock.now, "expires_ms": rig.clock.now + 10 * presence.TTL_MS, **named}
    rig.bus.state(presence.BUCKET).create(hive, json.dumps(value).encode())


def marked(rig: SimpleNamespace, state: str, **fields: Any) -> int:
    value = json.dumps({"owner": OWNER, "state": state, **fields}).encode()
    return rig.bus.state("spoke-work").create(claim_key(rig.event), value)


def reserved(rig: SimpleNamespace, pod: str, event: Any) -> None:
    value = json.dumps({"event": event.to_dict(), "attempt": 1}).encode()
    rig.bus.state("spoke-pending").create(reservation_key(["rig", "eng", OWNER], pod), value)


@pytest.mark.feature("hive-claim-without-reservation-ends")
@pytest.mark.parametrize("state", ["claimed", "asked"])
def test_a_claim_a_beating_hive_left_with_no_reservation_goes_to_the_next_hive(
    rig: SimpleNamespace, state: str
) -> None:
    beating(rig)
    left = marked(rig, state)

    assert spoke_of(rig).poll() == "started"

    assert rig.runtime.spawn.call_args.args[0].task["claim_fence"]["revision"] > left
    assert claim(rig)["event"]["data"]["hive"] == "hive-a"
    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_a_claim_whose_owner_reserved_another_offer_goes_to_the_next_hive(rig: SimpleNamespace) -> None:
    beating(rig)
    marked(rig, "claimed")
    reserved(rig, "", replace(rig.event, key="task-b"))

    assert spoke_of(rig).poll() == "started"


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_a_claim_write_whose_answer_was_lost_ends_one_ack_wait_later(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = spoke_of(rig, OWNER)
    claims = type(rig.bus.state("spoke-work"))
    create: Callable[..., int] = claims.create

    def unanswered(store: Any, key: str, value: bytes) -> int:
        revision = create(store, key, value)
        if key == claim_key(rig.event):
            raise TimeoutError("no answer")
        return revision

    with monkeypatch.context() as patched:
        patched.setattr(claims, "create", unanswered)
        assert owner.poll() == "retry"
    assert claim(rig)["state"] == "claimed"
    rig.tasks.request.assert_not_called()

    other = spoke_of(rig)
    rig.clock.now = rig.config.policy.ack_wait_ms - 1
    assert other.poll() == "busy"
    rig.runtime.spawn.assert_not_called()

    rig.clock.now += rig.config.policy.ack_wait_ms
    presence.beat(rig.bus, OWNER, rig.clock.now)
    assert other.poll() == "started"
    rig.runtime.spawn.assert_called_once()


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_an_owner_that_stalls_between_its_two_writes_never_starts_the_task_a_second_time(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = spoke_of(rig, OWNER)
    tasks, runtime = Mock(), Mock()
    tasks.request.return_value = rig.request
    runtime.spawn.return_value = rig.runtime.spawn.return_value
    config = replace(rig.config, hive="hive-a")
    other = Spoke(config, rig.bus, runtime, tasks, reading, clock=lambda: rig.clock.now)
    reserve = owner._reserve
    raced: list[str] = []

    def stalled(delivery: Any) -> int:
        rig.clock.now += rig.config.policy.ack_wait_ms
        raced.append(other.poll())
        return reserve(delivery)

    monkeypatch.setattr(owner, "_reserve", stalled)

    assert owner.poll() == "retry"
    assert raced == ["started"]
    owner.poll()

    runtime.spawn.assert_called_once()
    rig.runtime.spawn.assert_not_called()
    assert claim(rig)["event"]["data"]["hive"] == "hive-a"
    assert len(rig.bus.events.consumer("stall-audit", "swarm.rig.execution.started").fetch(5, 0)) == 1


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_a_hive_takes_back_the_claim_it_left_itself(rig: SimpleNamespace) -> None:
    beating(rig)
    marked(rig, "claimed")

    assert spoke_of(rig, OWNER).poll() == "started"


@pytest.mark.feature("hive-claim-without-reservation-ends")
@pytest.mark.parametrize("state", ["claimed", "asked"])
@pytest.mark.parametrize(
    ("on_claim", "on_beat", "on_reservation"),
    [("", "", ""), ("pod-0", "pod-1", "pod-0"), ("", "pod-0", "pod-0")],
    ids=["hive-names-no-pod", "pod-that-claimed", "pod-that-adopted-it"],
)
def test_a_claim_with_its_reservation_holds_however_old_it_is(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    on_claim: str,
    on_beat: str,
    on_reservation: str,
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: "pod-9")
    beating(rig, pod=on_beat)
    revision = marked(rig, state, **({pod_identity.FIELD: on_claim} if on_claim else {}))
    reserved(rig, on_reservation, rig.event)
    rig.clock.now = 3 * presence.TTL_MS

    assert spoke_of(rig).poll() == "busy"

    assert rig.bus.state("spoke-work").get(claim_key(rig.event)).revision == revision
    rig.tasks.request.assert_not_called()
    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_a_launching_claim_with_no_reservation_is_left_alone(rig: SimpleNamespace) -> None:
    beating(rig)
    marked(rig, "launching", name="agent-z")

    assert spoke_of(rig).poll() == "uncertain"

    rig.runtime.spawn.assert_not_called()


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_the_fresh_session_check_plays_a_left_claim_and_a_held_one(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["left-claim-ends"] is left_claim_ends.ends
    assert left_claim_ends.ends()
    monkeypatch.setattr(Spoke, "_waiting", Mock(return_value="busy"))
    assert not left_claim_ends.ends()


@pytest.mark.feature("hive-claim-without-reservation-ends")
def test_the_fresh_session_check_fails_when_a_held_claim_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Spoke, "_waiting", Mock(return_value=None))
    assert not left_claim_ends.ends()
