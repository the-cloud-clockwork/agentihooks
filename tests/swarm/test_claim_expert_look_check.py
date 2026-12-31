from typing import Any

import pytest

from scripts.feature_checks import claim_expert_look
from scripts.hub.admission import Admission
from scripts.swarm import expert_lineage, fresh_proof

CHECK = "claim-expert-look-few-reads"


@pytest.mark.feature("claim-waits-side-by-side")
def test_a_waiting_expert_costs_a_claim_no_request_for_each_hive_with_a_free_place() -> None:
    assert fresh_proof.CHECKS[CHECK] is claim_expert_look.steady
    assert claim_expert_look.steady() is True


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_fresh_check_rejects_a_read_for_each_hive_in_the_look(monkeypatch: pytest.MonkeyPatch) -> None:
    on_hive = expert_lineage.on_hive

    def reading(store: Any, lineages: Any, hive: str) -> Any:
        store.redis.get(f"probe:{hive}")
        return on_hive(store, lineages, hive)

    monkeypatch.setattr(expert_lineage, "on_hive", reading)
    assert claim_expert_look.steady() is False


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_fresh_check_rejects_a_hive_count_that_looks_for_waiting_experts(monkeypatch: pytest.MonkeyPatch) -> None:
    full = Admission._full

    def looking(hub: Any, hive: str, reserved: int, *args: Any, **kwargs: Any) -> str:
        for row in hub._seat_eligibility().hives:
            hub.store.redis.get(f"probe:{row['id']}")
        return full(hub, hive, reserved, *args, **kwargs)

    monkeypatch.setattr(Admission, "_full", looking)
    assert claim_expert_look.steady() is False


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_fresh_check_rejects_a_look_that_finds_no_hive_for_the_expert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Admission, "_expert_waiting", lambda *_: {})
    assert claim_expert_look.steady() is False
