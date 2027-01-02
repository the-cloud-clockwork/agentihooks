from pathlib import Path

import pytest

from scripts.feature_checks import folder_search, secret_guard_literal_path
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("credential-guard-literal-path")
def test_registered_check_observes_literal_guidance_and_preserved_decisions() -> None:
    assert fresh_proof.CHECKS["secret-guard-literal-path"] is secret_guard_literal_path.explains_literal_paths
    assert secret_guard_literal_path.explains_literal_paths()


@pytest.mark.parametrize("mode", ["all-pass", "all-refuse", "missing-guidance"])
@pytest.mark.feature("credential-guard-literal-path")
def test_check_rejects_missing_guidance_or_incorrect_decisions(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        if mode == "all-pass" or (mode == "missing-guidance" and given["command"] in secret_guard_literal_path.LITERAL):
            return given, ""
        message = (
            "BLOCKED: reading a process environment file under /proc."
            if mode == "missing-guidance"
            else secret_guard_literal_path.GUIDANCE
        )
        return {}, message

    monkeypatch.setattr(folder_search, "asked", answered)
    assert not fresh_proof.CHECKS["secret-guard-literal-path"]()
