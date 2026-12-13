from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.swarm.health import night_watch

pytestmark = pytest.mark.unit


@pytest.mark.feature("night-watch-alert-suppression")
@pytest.mark.parametrize(
    "mode,episode",
    [("off", {}), ("enforce", {"raised": 123}), ("observe", {"logged": 123})],
)
def test_suppressed_alert_preserves_episode_without_gate_or_ledger_effects(
    monkeypatch: pytest.MonkeyPatch, mode: str, episode: dict[str, int]
) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(gates={"nightwatch": mode})
    ledger = Mock()
    watch = night_watch.Watch(store, "sw", ledger, Mock(), {}, 456, False, Mock())
    allows = Mock(return_value=True)
    monkeypatch.setattr(night_watch, "_allows", allows)
    original = episode.copy()

    assert night_watch._alert(watch, episode, "spawn", "held work") == []

    assert episode == original
    allows.assert_not_called()
    assert ledger.mock_calls == []


@pytest.mark.feature("night-watch-alert-suppression")
@pytest.mark.parametrize("episode", [{}, {"logged": 123}])
def test_enforced_alert_raises_even_after_observation(monkeypatch: pytest.MonkeyPatch, episode: dict[str, int]) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(gates={"nightwatch": "enforce"})
    ledger = Mock()
    watch = night_watch.Watch(store, "sw", ledger, Mock(), {}, 456, False, Mock())
    allows = Mock(return_value=True)
    monkeypatch.setattr(night_watch, "_allows", allows)
    original = episode.copy()

    assert night_watch._alert(watch, episode, "spawn", "held work") == ["raised the spawn alert: held work"]

    assert episode == {**original, "raised": 456}
    allows.assert_called_once_with(watch, "alert spawn", "held work")
    ledger.raise_alert.assert_called_once_with("sw", "spawn", "held work")


@pytest.mark.feature("night-watch-alert-suppression")
def test_observed_alert_logs_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(gates={"nightwatch": "observe"})
    ledger = Mock()
    watch = night_watch.Watch(store, "sw", ledger, Mock(), {}, 456, False, Mock())
    allows = Mock(return_value=False)
    monkeypatch.setattr(night_watch, "_allows", allows)
    episode: dict[str, int] = {}

    assert night_watch._alert(watch, episode, "spawn", "held work") == [
        "night watch gate not at deny: would raise the spawn alert: held work"
    ]

    assert episode == {"logged": 456}
    allows.assert_called_once_with(watch, "alert spawn", "held work")
    assert ledger.mock_calls == []
