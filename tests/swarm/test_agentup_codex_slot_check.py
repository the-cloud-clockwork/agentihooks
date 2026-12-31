from pathlib import Path

import pytest

from scripts import agentup, codex_slots
from scripts.feature_checks import agentup_codex_slot
from scripts.swarm import fresh_proof


@pytest.mark.feature("agentup-codex-slot")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["agentup-codex-slot"] is agentup_codex_slot.picked
    assert agentup_codex_slot.picked()


@pytest.mark.feature("agentup-codex-slot")
def test_the_check_fails_once_the_block_no_longer_carries_the_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "agentup.bash"
    empty.write_text("")
    monkeypatch.setattr(agentup, "FUNCTION", empty)
    assert not agentup_codex_slot.picked()


@pytest.mark.feature("agentup-codex-slot")
def test_the_check_fails_once_a_later_account_moves_the_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_slots, "number", lambda names: {name: at for at, name in enumerate(sorted(names), 1)})
    assert not agentup_codex_slot.picked()
