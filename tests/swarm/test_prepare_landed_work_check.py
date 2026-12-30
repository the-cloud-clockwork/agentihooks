import pytest

from hooks.lifecycle import landed
from scripts.feature_checks import prepare_landed_work
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepare-landed-branch-starts-from-dev")
def test_the_registered_check_passes() -> None:
    assert fresh_proof.CHECKS["prepare-landed-work"] is prepare_landed_work.judged
    assert prepare_landed_work.judged()


@pytest.mark.feature("prepare-landed-branch-starts-from-dev")
@pytest.mark.parametrize("answer", [landed.LANDED, "kept: it holds work that is not on dev"])
def test_the_registered_check_fails_on_a_judgement_that_never_differs(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(landed, "judge", lambda *_: answer)

    assert not prepare_landed_work.judged()
