"""The fresh session check of the admission ceiling answers no once the hub stops sending it or the hive ignores it."""

import os

import pytest

from scripts import session_bands
from scripts.feature_checks import admission_brings_ceiling
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("launch-slot-refusals")
def test_the_registered_ceiling_check_passes_on_this_build_and_leaves_the_environment_alone() -> None:
    before = os.environ.get(session_bands.HIVE_CEILING_ENV)
    assert fresh_proof.CHECKS["admission-brings-ceiling"] is admission_brings_ceiling.taken_over
    assert admission_brings_ceiling.taken_over() is True
    assert os.environ.get(session_bands.HIVE_CEILING_ENV) == before


@pytest.mark.feature("launch-slot-refusals")
def test_the_ceiling_check_fails_once_the_hub_sends_no_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(_environ: object) -> dict[str, int]:
        return {}

    monkeypatch.setattr(session_bands, "ceiling_answer", nothing)
    assert admission_brings_ceiling.taken_over() is False


@pytest.mark.feature("launch-slot-refusals")
def test_the_ceiling_check_fails_once_the_hive_ignores_the_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    def ignored(_environ: object, _answer: object) -> None:
        return None

    monkeypatch.setattr(session_bands, "adopt_ceiling", ignored)
    assert admission_brings_ceiling.taken_over() is False
