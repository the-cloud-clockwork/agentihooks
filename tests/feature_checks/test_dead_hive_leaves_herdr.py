"""The fresh check of the herdr list sees an entry that stays, leaves early or never returns."""

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm_v2.herdr import hive_entries, hive_lifecycle

pytestmark = pytest.mark.unit


def _passes() -> bool:
    return fresh_proof.CHECKS["dead-hive-leaves-herdr"]()


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_the_check_of_the_herdr_list_passes() -> None:
    assert _passes() is True


@pytest.mark.feature("dead-hive-leaves-herdr")
@pytest.mark.parametrize("limit", [hive_entries.SILENT_MS // 2, hive_entries.SILENT_MS * 2])
def test_the_check_fails_on_another_limit(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    monkeypatch.setattr(hive_entries, "SILENT_MS", limit)
    assert _passes() is False


@pytest.mark.feature("dead-hive-leaves-herdr")
def test_the_check_fails_when_an_entry_never_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    def nothing(look: hive_lifecycle.Look) -> list[str]:
        return []

    monkeypatch.setattr(hive_lifecycle.Look, "bring_back", nothing)
    assert _passes() is False
