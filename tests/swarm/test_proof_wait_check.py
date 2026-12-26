"""The live check of the type proof wait answers no once a finding holds nothing or a broken job holds a landing."""

from typing import Any

import pytest

from scripts.feature_checks import proof_wait
from scripts.swarm import fresh_proof, run_wait

pytestmark = pytest.mark.unit

CHECK = "proof-wait-reads-type-gate"


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_registered_check_sees_the_wait_end_with_the_type_gate() -> None:
    assert fresh_proof.CHECKS[CHECK] is proof_wait.reads_type_gate
    assert proof_wait.reads_type_gate()


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize("holds", [True, False])
def test_the_registered_check_fails_once_a_broken_job_holds_or_a_finding_does_not(
    monkeypatch: pytest.MonkeyPatch, holds: bool
) -> None:
    def judged(_: Any) -> bool:
        return holds

    monkeypatch.setattr(run_wait, "_holds", judged)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_registered_check_fails_once_the_wait_reads_the_whole_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def whole_run(_repo: str, _number: str, _caller: str, run: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
        return run, []

    monkeypatch.setattr(run_wait, "_proof_result", whole_run)
    assert not fresh_proof.CHECKS[CHECK]()
