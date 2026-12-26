import pytest

from scripts import sonar_findings
from scripts.feature_checks import sonar_findings_named
from scripts.swarm import fresh_proof


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_the_registered_check_passes_on_the_reader_as_it_is() -> None:
    assert fresh_proof.CHECKS["sonar-findings-named"] is sonar_findings_named.named
    assert sonar_findings_named.named() is True


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_the_check_fails_once_a_blocking_file_call_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sonar_findings, "BLOCKING_CALLS", frozenset[str]())
    assert sonar_findings_named.named() is False


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_the_check_fails_once_a_slow_pattern_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sonar_findings, "MAX_LENGTH", 1)
    assert sonar_findings_named.named() is False
