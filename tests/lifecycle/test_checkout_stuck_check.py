"""The fresh session check of a stuck checkout answers no once its notice goes to the operator or to nobody."""

from pathlib import Path

import pytest

from hooks.lifecycle import reinstall
from scripts.feature_checks import checkout_stuck_seat
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["checkout-stuck-seat"] is checkout_stuck_seat.told
    assert checkout_stuck_seat.told() is True


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_check_fails_once_a_stored_operator_is_used_as_the_address(monkeypatch: pytest.MonkeyPatch) -> None:
    def kept(address: str) -> str:
        return address

    monkeypatch.setattr(reinstall, "_given", kept)
    assert checkout_stuck_seat.told() is False


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_check_fails_once_no_seat_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    def nobody(_root: Path) -> str:
        return ""

    monkeypatch.setattr(reinstall, "master_seat", nobody)
    assert checkout_stuck_seat.told() is False


@pytest.mark.feature("checkout-stuck-reaches-master")
def test_the_check_fails_once_the_sweep_drops_the_local_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    real = reinstall.decide

    def dropped(cwd: Path) -> reinstall.Decision:
        found = real(cwd)
        (cwd / "file.txt").write_text("dev\n")
        return found

    monkeypatch.setattr(reinstall, "decide", dropped)
    assert checkout_stuck_seat.told() is False
