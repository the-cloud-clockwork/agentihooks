"""The registered check of a kept revive and a locked hand start fails once either is gone."""

from collections.abc import Generator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import woken_slave_revive_lock
from scripts.swarm import fresh_proof, master_launch
from scripts.swarm_v2 import revive_requests, slave_seats

pytestmark = pytest.mark.unit


@contextmanager
def unlocked(*_given: Any) -> Generator[str]:
    yield ""


@pytest.mark.feature("woken-slave-revive-lock")
@pytest.mark.parametrize("fault", ["", "forgotten", "unserved", "unlocked"])
def test_the_registered_check_fails_once_the_revive_is_lost_or_the_hand_start_unlocked(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if fault == "forgotten":
        monkeypatch.setattr(revive_requests, "ask", lambda *_given: None)
    elif fault == "unserved":
        monkeypatch.setattr(slave_seats, "_serve_requests", lambda *_given: [])
    elif fault:
        monkeypatch.setattr(master_launch, "master_lock", SimpleNamespace(held=unlocked))
    assert fresh_proof.CHECKS["woken-slave-revive-lock"] is woken_slave_revive_lock.kept_and_locked
    assert fresh_proof._observe("woken-slave-revive-lock") is not bool(fault)
