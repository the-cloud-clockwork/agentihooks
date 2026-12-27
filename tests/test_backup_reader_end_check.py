"""The fresh session check of the backup reader answers no once a heartbeat ends a read early or no longer ends one."""

from typing import Any

import pytest

from scripts.events import nats_batch
from scripts.feature_checks import backup_reader_end
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("bus-backup-off-workstation")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["backup-reader-end"] is backup_reader_end.told
    assert backup_reader_end.told() is True
    assert capsys.readouterr() == ("", "")


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("end", [0, None], ids=["any heartbeat ends", "no heartbeat ends"])
def test_the_check_fails_once_the_reader_ends_elsewhere(monkeypatch: pytest.MonkeyPatch, end: int | None) -> None:
    numbered = nats_batch._numbered

    async def ended(js: Any, sub: Any, number: int, after: int | None = None) -> Any:
        return await numbered(js, sub, number, end)

    monkeypatch.setattr(nats_batch, "_numbered", ended)
    assert backup_reader_end.told() is False
