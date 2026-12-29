from types import SimpleNamespace

import pytest

from tests.hub.test_admission import SLUG, _lineage_running, ask
from tests.hub.test_admission import rig as rig
from tests.hub.test_expert_room import _measured


@pytest.mark.feature("seat-priority-hive-order")
def test_a_waiting_master_prevents_the_hub_from_granting_a_worker_place(rig: SimpleNamespace) -> None:
    from scripts import seat_priority as p

    _measured(rig, "8", 3)
    p.remember(rig.store.redis, "hive:hive-a", p.Request("fixture/master", "master"), "full")
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None and "master" in answer.get("held", "")
    assert rig.store.claimant(SLUG, "t1") is None


@pytest.mark.feature("seat-priority-hive-order")
def test_an_eligible_waiting_expert_cannot_hold_a_master_place(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import seat_priority as p

    _lineage_running(rig, monkeypatch, SLUG, "")
    _measured(rig, "8", 3)
    assert rig.admitter._full("hive-a", 0, p.Request("fixture/master", "master")) == ""


@pytest.mark.feature("seat-priority-hive-order")
def test_a_real_hub_grant_asks_the_same_canonical_decision(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import seat_priority as p

    _measured(rig, "8", 3)
    original = p.decide
    judged: list[p.Request] = []

    def recorded(request: p.Request, room: p.Room) -> p.Decision:
        judged.append(request)
        return original(request, room)

    monkeypatch.setattr(p, "decide", recorded)
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None and "held" not in answer
    assert any(request.lane == "eng" and request.identity == f"{SLUG}/t1" for request in judged)


@pytest.mark.feature("seat-priority-hive-order")
def test_an_account_ineligible_request_cannot_enter_place_admission(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _measured(rig, "8", 3)
    monkeypatch.setattr(rig.admitter, "_account_hold", lambda *args: "no eligible account")

    def place(*args: object) -> str:
        raise AssertionError("an ineligible account cannot request a place")

    monkeypatch.setattr(rig.admitter, "_full", place)
    answer = rig.admitter.admit(SLUG, ask())
    assert answer is not None and answer.get("held") == "no eligible account"
    assert rig.store.claimant(SLUG, "t1") is None
