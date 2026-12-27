import json
from dataclasses import asdict

import pytest

from scripts import agents_quota
from scripts.swarm import fresh_proof

CHECK = "quota-slot-gate"


@pytest.mark.feature("quota-live-slot-gate")
def test_quota_slot_gate_probe_accepts_the_installed_views() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("quota-live-slot-gate")
@pytest.mark.parametrize("both", [False, True])
def test_quota_slot_gate_probe_refuses_ungated_views(monkeypatch: pytest.MonkeyPatch, both: bool) -> None:
    def unguarded(argv: list[str] | None = None) -> int:
        rows = agents_quota._claude(False, 60.0) + agents_quota._codex(1000.0)
        print(json.dumps([asdict(row) for row in rows]))
        return 0

    if both:
        monkeypatch.setattr(agents_quota, "with_slot_gate", lambda rows, gates, now: rows)
    else:
        monkeypatch.setattr(agents_quota, "main", unguarded)
    assert not fresh_proof.CHECKS[CHECK]()
