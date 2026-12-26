"""The fresh session check of the controller image says no while the released build takes herdr from GitHub alone."""

from pathlib import Path

import pytest

from scripts.feature_checks import controller_herdr_copy
from scripts.swarm import fresh_proof

CHECK = "controller-herdr-registry-copy"
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("controller-herdr-registry-copy")
def test_the_check_needs_the_registry_copy_on_the_released_install_line(monkeypatch: pytest.MonkeyPatch) -> None:
    current = (ROOT / "Dockerfile").read_text()
    answers = []
    for released in (current, current.replace(f" {controller_herdr_copy.COPY}", ""), "FROM scratch\n"):
        monkeypatch.setattr(controller_herdr_copy, "read", {controller_herdr_copy.DOCKERFILE: released}.__getitem__)
        answers.append(fresh_proof.CHECKS[CHECK]())
    assert answers == [True, False, False]
