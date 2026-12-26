"""The fresh session check that the seat duties keep one state between two computers."""

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import MemoryBus
from scripts.feature_checks import duty_state_shared
from scripts.swarm import duty_state, fresh_proof

pytestmark = pytest.mark.unit


def _own_files(monkeypatch: pytest.MonkeyPatch) -> None:
    kept: dict[Path, Any] = {}

    def states(*_: Any, **__: Any) -> Any:
        return kept.setdefault(Path.home(), MemoryBus(BusConfig(backend="memory"), lambda: 0).state("own"))

    monkeypatch.setattr(duty_state, "_states", states)


def _entry_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    edit = duty_state._edit  # pyright: ignore[reportPrivateUsage]

    def replaced(action: str, what: str, given: str, by: str, now: float) -> Callable[[str], str]:
        whole = edit(action, what, given, by, now)
        return lambda _: whole("")

    monkeypatch.setattr(duty_state, "_edit", replaced)


def _claimed_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duty_state, "claim", Mock(return_value=True))


def _never_released(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(duty_state, "release", Mock())


@pytest.mark.feature("seat-duty-state-in-store")
@pytest.mark.parametrize("fault", [_own_files, _entry_lost, _claimed_twice, _never_released])
def test_the_check_fails_on_each_way_the_state_stops_being_shared(
    monkeypatch: pytest.MonkeyPatch, fault: Callable[[pytest.MonkeyPatch], None]
) -> None:
    assert duty_state_shared.shared()
    fault(monkeypatch)
    assert not duty_state_shared.shared()


@pytest.mark.feature("seat-duty-state-in-store")
def test_the_check_is_registered_and_leaves_the_store_and_the_home_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = Mock(side_effect=AssertionError("the check reached for the store of the swarm"))
    monkeypatch.setattr(duty_state.swarm_store, "redis_client", client)
    home = tmp_path / "computer"
    monkeypatch.setattr(Path, "home", lambda: home)
    assert fresh_proof.CHECKS["duty-state-shared"] is duty_state_shared.shared
    assert duty_state_shared.shared()
    assert not home.exists()
