"""The fresh session check of refused session crons answers no once the guard passes a seat or refuses an outsider."""

import os
from pathlib import Path

import pytest

from hooks.context import master_coding, session_cron_guard
from scripts.feature_checks import session_cron_refused
from scripts.quick import member
from scripts.swarm import fresh_proof
from tests.quick import live_swarm

pytestmark = pytest.mark.unit


@pytest.mark.feature("session-cron-block")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["session-cron-refused"] is session_cron_refused.refused
    assert session_cron_refused.refused() is True


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("answer", [None, session_cron_guard.REFUSAL], ids=["passes-all", "refuses-all"])
def test_the_check_fails_once_the_guard_answers_every_session_alike(
    monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    monkeypatch.setattr(session_cron_guard, "refusal", lambda payload: answer)
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
def test_the_check_fails_once_the_guard_misses_the_seat_taken_by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_coding, "seat", lambda session_id: {})
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("missed", ["_by_pane", "_by_variables"], ids=["master", "worker"])
def test_the_check_fails_once_the_guard_misses_a_quick_seat(monkeypatch: pytest.MonkeyPatch, missed: str) -> None:
    monkeypatch.setattr(member, missed, lambda environ: None)
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
@pytest.mark.parametrize("named", [True, False], ids=["every-call-passes", "its-own-cron-refused"])
def test_the_check_fails_once_the_master_no_longer_passes_with_its_session_root_cron_alone(
    monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    from scripts.quick import root_cron

    monkeypatch.setattr(root_cron, "named", lambda fields: named)
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
def test_the_check_fails_once_the_named_command_no_longer_reaches_a_quick_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(member, "addressed", lambda address, environ: None)
    assert session_cron_refused.refused() is False


@pytest.mark.feature("session-cron-block")
def test_the_check_answers_the_same_from_inside_a_quick_seat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live_swarm.up(tmp_path, os.environ)
    for key, value in {**live_swarm.launched(tmp_path), "HERDR_PANE_ID": live_swarm.WORKER_PANE}.items():
        monkeypatch.setenv(key, value)
    assert session_cron_refused.refused() is True
