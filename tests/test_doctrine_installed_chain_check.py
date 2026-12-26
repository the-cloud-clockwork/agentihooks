"""The fresh session check that the doctrine check reads the installed chain of a plain home."""

from pathlib import Path

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import doctrine_installed_chain
from scripts.profiles import doctrine_check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("profile-doctrine-check")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["doctrine-check-installed-chain"] is doctrine_installed_chain.read
    assert doctrine_installed_chain.read() is True


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("name", "broken", "expected"),
    [
        ("_installed_chain", None, True),
        ("_installed_chain", lambda *_: "", False),
        ("_sidecar_faults", lambda *_: [], False),
    ],
)
def test_the_check_fails_once_the_installed_chain_is_not_read_or_a_real_fault_is_hidden(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, broken: object, expected: bool
) -> None:
    monkeypatch.setattr(profile_chain, "state_path", lambda: tmp_path / "state.json")
    if broken is not None:
        monkeypatch.setattr(doctrine_check, name, broken)
    assert doctrine_installed_chain.played(tmp_path) is expected
