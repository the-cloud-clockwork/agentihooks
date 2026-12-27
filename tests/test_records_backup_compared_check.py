"""The fresh session check of the comparison the two backups share answers no once a lost record would go unseen."""

from typing import Any

import pytest

from scripts.feature_checks import records_backup_compared
from scripts.swarm import fresh_proof
from scripts.swarm_v2 import backup_jetstream

pytestmark = pytest.mark.unit


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["records-backup-compared"] is records_backup_compared.told
    assert records_backup_compared.told() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("answer", [(5, 5), (4, 5), (5, 7)], ids=["lost unseen", "whole refused", "growth refused"])
def test_the_check_fails_once_the_comparison_counts_wrong(
    monkeypatch: pytest.MonkeyPatch, answer: tuple[int, int]
) -> None:
    async def counted(*_: Any) -> tuple[int, int]:
        return answer

    monkeypatch.setattr(backup_jetstream, "compared", counted)
    assert records_backup_compared.told() is False
