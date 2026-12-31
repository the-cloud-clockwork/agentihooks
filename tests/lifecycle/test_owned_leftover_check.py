from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hooks.lifecycle import owned
from scripts.swarm import fresh_proof

CHECK = "owned-leftover-ended"


@pytest.mark.feature("owned-leftover-fresh-check")
def test_the_registered_check_ends_the_leftovers_and_keeps_the_twin() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("owned-leftover-fresh-check")
def test_the_check_fails_when_no_leftover_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: Any, **__: Any) -> None:
        raise PermissionError

    monkeypatch.setattr("scripts.feature_checks.owned_leftover.SECONDS", 1)
    monkeypatch.setattr(owned, "send_signal", refused)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("owned-leftover-fresh-check")
def test_the_check_fails_when_the_process_of_a_live_owner_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    original = owned.observation

    def gone(value: Any, proc: Path, *, uptime: float | None = None) -> str:
        return original(value, proc, uptime=uptime) if uptime is None else "gone"

    monkeypatch.setattr(owned, "observation", gone)
    assert not fresh_proof.CHECKS[CHECK]()
