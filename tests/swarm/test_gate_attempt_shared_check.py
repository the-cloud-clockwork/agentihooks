import pytest

from scripts import gate_attempt
from scripts.feature_checks import gate_attempt_shared
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("gate-readers-know-reservation")
def test_the_registered_check_passes_on_the_installed_readers() -> None:
    assert fresh_proof.CHECKS["gate-attempt-shared"] is gate_attempt_shared.agreed
    assert gate_attempt_shared.agreed() is True


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize("name", ["counts", "answered", "starts_gate", "follows_place"])
@pytest.mark.parametrize("answer", [True, False])
def test_the_check_fails_when_the_shared_helper_answers_alike_for_every_run(
    monkeypatch: pytest.MonkeyPatch, name: str, answer: bool
) -> None:
    monkeypatch.setattr(gate_attempt, name, lambda _run: answer)
    assert gate_attempt_shared.agreed() is False
