"""The fresh session check of a starting hive pod passes on the installed hive command and fails once it is wrong."""

from typing import Any

import pytest

from scripts.feature_checks import hive_start_keeps_drain
from scripts.hive import pod_identity, registry
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-start-keeps-drain")
def test_the_registered_start_check_passes_on_the_command_as_it_is() -> None:
    assert fresh_proof.CHECKS["hive-start-keeps-drain"] is hive_start_keeps_drain.holds
    assert hive_start_keeps_drain.holds() is True


@pytest.mark.feature("hive-start-keeps-drain")
@pytest.mark.parametrize("fault", ["", "every drain lifted", "own stop kept", "second reason lost", "always on"])
def test_the_start_check_fails_once_a_wrong_drain_is_lifted_or_kept(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def reads(value: Any) -> Any:
        return lambda *args: value

    if fault == "every drain lifted":
        monkeypatch.setattr(registry, "_drain_reason", reads(registry.STOPPING))
    elif fault == "own stop kept":
        monkeypatch.setattr(registry, "_drain_reason", reads(""))
    elif fault == "second reason lost":
        monkeypatch.setattr(registry, "_takes_over", reads(False))
    elif fault == "always on":
        monkeypatch.setattr(pod_identity, "enabled", reads(True))
    assert hive_start_keeps_drain.probe() is not bool(fault)
