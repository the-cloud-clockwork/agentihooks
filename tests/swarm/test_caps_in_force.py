"""The lane caps in force as swarm status and the autoscale preview print them."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, status
from scripts.swarm.store import SwarmConfig
from tests.swarm.test_capacity import _readings, _store
from tests.swarm.test_tick import FakeLedger

OLD_AUTOMATIC = {
    "configured": {"eng": 2, "ci": 7, "plan": 1, "review": 0},
    "effective": {"eng": 2, "ci": 7, "plan": 1, "review": 0},
    "reason": "accounts have quota",
    "accounts": [],
    "at": 0,
    "autoscale": {"ceilings": {"eng": 2, "ci": 7, "plan": 1}, "reason": "Quota seats 1."},
}


@pytest.mark.feature("swarm-caps-in-force")
@pytest.mark.parametrize(
    ("scaling", "decision"),
    [
        ("manual", OLD_AUTOMATIC),
        ("auto", {key: value for key, value in OLD_AUTOMATIC.items() if key != "autoscale"}),
    ],
    ids=["automatic decision under manual", "manual decision under automatic"],
)
def test_status_prints_the_configured_caps_over_a_decision_of_the_other_scaling_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scaling: str, decision: dict[str, Any]
) -> None:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=30, max_ci=20, max_plan=0, scaling=scaling))
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(decision))
    ledger = FakeLedger([{"id": "p", "lane": "plan", "state": "open"}])
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    monkeypatch.setattr(cli, "now_ms", lambda: 3 * 60_000)
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    out = capsys.readouterr().out.splitlines()
    assert (
        "quota capacity eng 30 of 30, ci 20 of 20, plan 1 of 1, review 0 of 0, changed 3 minutes ago, because the "
        f"configured caps are in force under {scaling} scaling; accounts have quota"
    ) in out
    assert f"scaling {scaling}, live of ceiling eng 0 of 30, ci 0 of 20, plan 0 of 1, review 0 of 0" in out
    shown = status.status_report(store, "sw", ledger.state("sw"))["quota_capacity"]
    assert shown["configured"] == shown["effective"] == {"eng": 30, "ci": 20, "plan": 1, "review": 0}
    assert json.loads(store.redis.get(store.key("sw", "quota-capacity"))) == decision


@pytest.mark.feature("swarm-caps-in-force")
def test_the_autoscale_preview_of_a_manual_swarm_leads_with_the_caps_in_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store()
    store.create(SwarmConfig("sw", "/repo", max_eng=30, max_ci=20, max_plan=0, scaling="manual"))
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(OLD_AUTOMATIC))
    monkeypatch.setattr(cli, "connect", lambda: store)
    fixture = tmp_path / "readings.json"
    readings = {**_readings(), "demand": {"eng": 4, "ci": 1, "plan": 1}, "previous": OLD_AUTOMATIC}
    fixture.write_text(json.dumps(readings))
    cli.main(["sw", "autoscale", "--fixture", str(fixture), "--json"])
    printed = json.loads(capsys.readouterr().out)
    assert printed["caps"] == {"eng": 30, "ci": 20, "plan": 1, "review": 0}
    ceilings = printed["ceilings"]
    cli.main(["sw", "autoscale", "--fixture", str(fixture)])
    assert capsys.readouterr().out.splitlines()[:2] == [
        "scaling manual, the configured caps are in force: eng 30, ci 20, plan 1",
        f"automatic scaling would hold ceilings eng {ceilings['eng']}, ci {ceilings['ci']}, plan {ceilings['plan']}",
    ]
