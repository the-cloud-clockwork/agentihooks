"""The ledger stop tick step registers with its group, lane, feature and ports."""

from typing import Any

import pytest

from scripts.swarm import ledger_client, outage
from scripts.tick.steps import host


@pytest.mark.feature("swarm-tick-step-isolation")
@pytest.mark.parametrize("kind", ["ledger", "redis", None])
@pytest.mark.parametrize("cached", [True, False])
def test_ledger_stop(kind: str | None, cached: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    probes: list[str] = []
    ledger = ledger_client.LedgerClient()
    monkeypatch.setattr(ledger, "metadata", lambda slug: probes.append(slug))
    monkeypatch.setattr(outage, "open_records", lambda slug: [{"kind": kind}] if kind else [])
    monkeypatch.setattr(host.ledger_view, "stored", lambda slug: object() if cached else None)
    box: dict[str, Any] = {}
    state = {"slug": "sw", "ledger": ledger, "box": box}
    host._ledger_stop(None, state.__getitem__)
    assert box == ({"stop": ["Ledger health probe failed"]} if kind == "ledger" and not cached else {})
    assert probes == []
