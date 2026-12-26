"""The live check of the hub start answers no once the hub reports ready before its swarms are open."""

import sys
from pathlib import Path

import pytest

from scripts.feature_checks import hub_bus_open
from scripts.hub import runner
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "hub-bus-open-before-ready"


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_the_registered_check_sees_the_swarms_open_before_the_hub_is_ready() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hub-opens-swarms-before-ready")
def test_the_registered_check_fails_once_the_hub_is_ready_without_opening(monkeypatch: pytest.MonkeyPatch) -> None:
    def ready(_: object, serving: str) -> None:
        Path(serving).touch()
        print(hub_bus_open.CLOSED, file=sys.stderr)

    monkeypatch.setattr(runner, "report_ready", ready)
    assert not fresh_proof.CHECKS[CHECK]()
