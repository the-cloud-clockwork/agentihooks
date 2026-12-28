from typing import Any

import pytest

from scripts.feature_checks import op_context_typed
from scripts.swarm import fresh_proof, naming

CHECK = "claimed-lane-change-refused"


@pytest.mark.feature("claimed-lane-change-refused")
def test_the_registered_check_proves_the_task_update_api() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("claimed-lane-change-refused")
def test_the_check_rejects_an_unclassified_lane_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    op_context_typed.importable()
    from scripts.swarm_ledger.api import routes

    monkeypatch.setattr(routes, "TaskUpdateRefusal", type("Unclassified", (ValueError,), {}))
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("claimed-lane-change-refused")
@pytest.mark.parametrize("missing", ["only a slave agent claims it", naming.build("engineer", "a1b2c3", 1)])
def test_the_check_rejects_missing_rule_or_holder(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    from scripts.swarm_ledger.api.errors import APIError

    envelope = APIError.envelope

    def incomplete(error: APIError) -> dict[str, Any]:
        answer = envelope(error)
        if error.code == "operation_refused":
            answer["error"]["message"] = answer["error"]["message"].replace(missing, "")
        return answer

    monkeypatch.setattr(APIError, "envelope", incomplete)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("claimed-lane-change-refused")
def test_the_check_rejects_a_disguised_store_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger.api.errors import APIError

    envelope = APIError.envelope

    def disguised(error: APIError) -> dict[str, Any]:
        answer = envelope(error)
        if error.code == "storage_error":
            answer["error"]["code"] = "operation_refused"
        return answer

    monkeypatch.setattr(APIError, "envelope", disguised)
    assert not fresh_proof.CHECKS[CHECK]()
