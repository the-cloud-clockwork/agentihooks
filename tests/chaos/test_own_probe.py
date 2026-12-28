"""Proof only: measures which construction makes the older copy that leads hold entries from its own log in every
play of the night's cut. Never lands; run through `gh workflow run proofs.yml -f proof=tests` on its own branch."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chaos import disk, gate, power
from tests.events.nats_server import binary

BASE = power.SCENES["night-keeper-stands"]
STUCK = replace(BASE, name=f"{BASE.name}, stranded first with writes of its own", early_stuck=power.WRITERS)


def _own_log(report: dict[str, Any]) -> list[int]:
    return [line["records"] for line in report.get("keeper", []) if line["step"] == "own log"]


async def _kill_first(self: power.Cluster, client: Any) -> bool:
    """Idea 1: end the early server before settling its disk, instead of after."""
    if self.scene.early is None:
        return False
    early = self.servers[self.scene.early]
    early.end()
    disk.settle(early.data, early.journal)
    return True


async def _hand_first(self: power.Cluster, client: Any) -> bool:
    """Idea 2: hand the early server the lead of every store right before it ends, keep settle before end."""
    if self.scene.early is None:
        return False
    early = self.servers[self.scene.early]
    for bucket in power.STORES:
        await power.hand(client, power.stream(bucket), early.name)
    disk.settle(early.data, early.journal)
    early.end()
    return True


@pytest.mark.timeout(500)
@pytest.mark.parametrize("repeat", [0, 1, 2, 3, 4])
def test_baseline_own_log_rate(tmp_path: Path, repeat: int) -> None:
    report = gate.played(tmp_path / "baseline" / str(repeat), BASE, gate.WITHIN_S, binary())
    assert gate.misses(report) == [], power.told(report)
    print(f"baseline {repeat}: own log records {_own_log(report)}")


@pytest.mark.timeout(500)
@pytest.mark.parametrize("repeat", [0, 1, 2])
def test_kill_first_own_log_rate(tmp_path: Path, repeat: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(power.Cluster, "end_early", _kill_first)
    report = gate.played(tmp_path / "kill-first" / str(repeat), BASE, gate.WITHIN_S, binary())
    assert gate.misses(report) == [], power.told(report)
    print(f"kill-first {repeat}: own log records {_own_log(report)}")


@pytest.mark.timeout(500)
@pytest.mark.parametrize("repeat", [0, 1, 2])
def test_hand_first_own_log_rate(tmp_path: Path, repeat: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(power.Cluster, "end_early", _hand_first)
    report = gate.played(tmp_path / "hand-first" / str(repeat), BASE, gate.WITHIN_S, binary())
    assert gate.misses(report) == [], power.told(report)
    print(f"hand-first {repeat}: own log records {_own_log(report)}")


@pytest.mark.timeout(500)
@pytest.mark.parametrize("repeat", [0, 1, 2, 3, 4, 5, 6])
def test_stuck_own_log_rate(tmp_path: Path, repeat: int) -> None:
    report = gate.played(tmp_path / "stuck" / str(repeat), STUCK, gate.WITHIN_S, binary())
    assert gate.misses(report) == [], power.told(report)
    records = _own_log(report)
    assert records and all(count > 0 for count in records), f"{records}: {power.told(report)}"
