"""The live check of the kept mutation results answers no once layout counts again, or once code no longer does."""

import pytest

from scripts.ci_mutation import kept
from scripts.feature_checks import kept_result_layout
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("mutation-gate-key-ignores-layout")
def test_the_registered_check_sees_a_result_outlive_a_change_of_layout() -> None:
    assert fresh_proof.CHECKS["kept-result-layout"] is kept_result_layout.outlives
    assert kept_result_layout.outlives()


@pytest.mark.feature("mutation-gate-key-ignores-layout")
@pytest.mark.parametrize("whole", [True, False], ids=["layout counts", "code does not count"])
def test_the_registered_check_fails_once_the_key_reads_the_text_otherwise(
    monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    def read(text: str) -> kept.Code:
        return kept.Code([text] if whole else [], [6])

    monkeypatch.setattr(kept, "code_of", read)
    assert not kept_result_layout.outlives()
