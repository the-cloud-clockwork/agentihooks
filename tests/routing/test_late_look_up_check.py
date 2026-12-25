"""The fresh session check of a late look up answers no once the rule of the two minutes is broken."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from hooks import state_file
from hooks.context import quota_policy
from scripts.feature_checks import late_look_up
from scripts.routing import reservation
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_registered_check_passes_on_the_installed_rule() -> None:
    assert fresh_proof.CHECKS["quota-late-look-up"] is late_look_up.quick
    assert late_look_up.quick() is True


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
@pytest.mark.parametrize("silent_s", [0.0, 60.0, 121.0])
def test_the_check_fails_on_a_wait_that_is_missing_shorter_or_longer(silent_s: float) -> None:
    with patch.object(quota_policy, "SILENT_S", silent_s):
        assert late_look_up.quick() is False


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_check_fails_once_the_last_answer_is_not_kept() -> None:
    with patch.object(quota_policy, "_held", side_effect=lambda gate, session_id: gate):
        assert late_look_up.quick() is False


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_check_fails_once_an_answer_does_not_start_the_two_minutes_again() -> None:
    update = state_file.update

    def sticky(kind: str, session_id: str, ttl: float, change: Callable[[dict[str, Any]], None]) -> None:
        def keep_first(state: dict[str, Any]) -> None:
            first = {name: state[name] for name in state if name == "silent_since"}
            change(state)
            state.update(first)

        update(kind, session_id, ttl, keep_first)

    with patch.object(state_file, "update", sticky):
        assert late_look_up.quick() is False


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_check_fails_once_the_worker_line_moves() -> None:
    with patch.object(reservation, "WORKER_WEEK_LEFT", 60.0):
        assert late_look_up.quick() is False


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_check_fails_once_a_launch_with_a_failed_look_up_holds_fewer_logins() -> None:
    gate = reservation.slot_gate

    def narrow(harness: str, environ: dict[str, str]) -> reservation.SlotGate:
        found = gate(harness, environ)
        return found if found.answered else reservation.SlotGate(harness, frozenset({"second"}), False)

    with patch.object(reservation, "slot_gate", narrow):
        assert late_look_up.quick() is False
