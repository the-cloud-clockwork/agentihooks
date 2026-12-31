"""The live check of the combined landing proof answers no once a landing reads the type job or one fixed answer."""

import pytest

from scripts.ci_prepush import type_proof
from scripts.feature_checks import landing_aggregate_proof
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "landing-asks-aggregate-proof"


@pytest.mark.feature("landing-proof")
def test_the_registered_check_sees_both_questions_read_the_combined_proof() -> None:
    assert fresh_proof.CHECKS[CHECK] is landing_aggregate_proof.asks
    assert landing_aggregate_proof.asks()


@pytest.mark.feature("landing-proof")
def test_the_registered_check_fails_once_a_landing_asks_for_the_type_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(type_proof, "landing_kind", lambda: "type-gate")
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("landing-proof")
@pytest.mark.parametrize("state", ["red", "green"])
def test_the_registered_check_fails_once_the_answer_never_changes(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    monkeypatch.setattr(type_proof, "newest", lambda *_: (state, "probe"))
    assert not fresh_proof.CHECKS[CHECK]()
