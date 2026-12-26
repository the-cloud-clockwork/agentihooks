"""The fresh session check of the message server's backup answers no once a session would trust the wrong copy."""

import pytest

from scripts import bus_backup
from scripts.feature_checks import bus_backup_newest
from scripts.swarm import fresh_proof
from scripts.swarm_v2 import backup, backup_jetstream

pytestmark = pytest.mark.unit


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["bus-backup-newest-copy"] is bus_backup_newest.told
    assert bus_backup_newest.told() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_check_fails_once_an_older_copy_stands_for_the_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_backup, "max", min, raising=False)
    assert bus_backup_newest.told() is False


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_check_fails_once_a_late_answer_ends_a_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_jetstream, "TRIES", 1)
    assert bus_backup_newest.told() is False


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_check_fails_once_a_lost_message_goes_unseen(monkeypatch: pytest.MonkeyPatch) -> None:
    def verified(total: int, lost: dict[str, list[str]]) -> str:
        return backup.VERIFIED

    monkeypatch.setattr(backup_jetstream, "_status", verified)
    assert bus_backup_newest.told() is False
