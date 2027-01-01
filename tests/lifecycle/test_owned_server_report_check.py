from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.lifecycle import owned, owned_clients
from hooks.lifecycle.liveness import Snapshot
from scripts.feature_checks import owned_server_report
from scripts.swarm import fresh_proof

CHECK = "owned-server-newer-report-ended"


@pytest.mark.feature("owned-server-report-fresh-check")
def test_the_registered_check_ends_the_idle_server_and_keeps_the_busy_one() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("owned-server-report-fresh-check")
def test_the_check_fails_when_the_report_is_aged_by_the_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    def by_snapshot(record: dict[str, Any], snap: Snapshot, home: Path, proc: Path) -> bool | None:
        with monkeypatch.context() as patch:
            patch.setattr(owned_clients, "time", SimpleNamespace(time=lambda: snap.now))
            return owned_clients.clients(record, snap, home, proc)

    monkeypatch.setattr(owned, "clients", by_snapshot)
    assert not owned_server_report.probe()


@pytest.mark.feature("owned-server-report-fresh-check")
def test_the_check_fails_when_a_reported_client_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    assert not owned_server_report.probe()
