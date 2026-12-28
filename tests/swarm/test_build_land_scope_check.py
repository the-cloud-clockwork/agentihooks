from collections.abc import Callable

import pytest

from scripts.gates import build
from scripts.swarm import fresh_proof, landing


def registered() -> Callable[[], bool]:
    assert "build-land-scope" in fresh_proof.CHECKS
    return fresh_proof.CHECKS["build-land-scope"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_the_fresh_check_observes_outside_and_passes_inside_committed_edits() -> None:
    assert registered()() is True


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_the_fresh_check_fails_if_landing_skips_its_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(landing, "judge", lambda root, slug: None)
    assert registered()() is False


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_the_fresh_check_fails_if_an_inside_edit_is_reported_outside(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(build, "within", lambda path, areas, repo: False)
    assert registered()() is False
