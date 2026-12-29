import importlib
from typing import Any

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-run-order-identity-refusal")
def test_the_registered_check_reads_the_identity_refusal() -> None:
    check = importlib.import_module("scripts.feature_checks.run_order_identity_refusal")
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["run-order-identity-refusal"] is check.refused
    assert check.refused() is True


@pytest.mark.feature("hive-run-order-identity-refusal")
@pytest.mark.parametrize("failure", [None, "invalid"])
def test_the_check_rejects_missing_or_incorrect_refusals(monkeypatch: pytest.MonkeyPatch, failure: str | None) -> None:
    check = importlib.import_module("scripts.feature_checks.run_order_identity_refusal")
    from scripts.hive.run_orders import RunOrders

    original = RunOrders.refuse

    def broken(self: Any, hive: str, item: str, _failure: str) -> None:
        if failure is not None:
            original(self, hive, item, failure)

    monkeypatch.setattr(RunOrders, "refuse", broken)
    assert check.refused() is False
