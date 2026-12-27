"""The fresh session check of the steps that tell before they mark answers no once one of them marks first."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import told_before_marked
from scripts.swarm import fresh_proof, tick_master
from scripts.swarm_v2 import master_scale, revive_requests, slave_seats
from scripts.tick.steps import masters as master_steps

pytestmark = pytest.mark.unit


@pytest.mark.feature("told-before-marked")
def test_the_registered_check_passes_and_prints_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS["told-before-marked"] is told_before_marked.told_again
    assert told_before_marked.told_again() is True
    assert capsys.readouterr() == ("", "")


def _lines_noted_first(patch: pytest.MonkeyPatch) -> None:
    down = master_steps._master_down

    def noted_first(slug: str, config: Any, store: Any, ledger: Any, *rest: Any) -> Any:
        found = down(slug, config, store, SimpleNamespace(notify=lambda *_told: None), *rest)
        if found:
            ledger.notify(slug, "no master answers")
        return found

    patch.setattr(master_steps, "_master_down", noted_first)


def _notice_never_owed(patch: pytest.MonkeyPatch) -> None:
    def struck_first(slug: str, store: Any, ledger: Any, state: dict[str, Any]) -> list[str]:
        tick_master._save(store, slug, {key: value for key, value in state.items() if key != tick_master.OWED})
        if tick_master.OWED in state:
            ledger.notify(slug, state[tick_master.OWED])
        return []

    patch.setattr(tick_master, "_tell_owed", struck_first)


def _outage_dropped_first(patch: pytest.MonkeyPatch) -> None:
    end = tick_master._end

    def dropped_first(slug: str, store: Any, *rest: Any) -> list[str]:
        store.redis.delete(store.key(slug, tick_master.KEY))
        return end(slug, store, *rest)

    patch.setattr(tick_master, "_end", dropped_first)


def _post_never_owed(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(master_scale, "_post_owed", lambda *_given: [])


def _wake_saved_as_sent(patch: pytest.MonkeyPatch) -> None:
    save = slave_seats._save_down

    def sent(store: Any, slug: str, address: str, record: dict[str, Any]) -> None:
        save(store, slug, address, {key: value for key, value in record.items() if key != slave_seats.UNSENT})

    patch.setattr(slave_seats, "_save_down", sent)


def _request_dropped_first(patch: pytest.MonkeyPatch) -> None:
    waiting = revive_requests.waiting

    def dropped(store: Any, slug: str, now_ms: int) -> dict[str, str]:
        found = waiting(store, slug, now_ms)
        for address, at in found.items():
            revive_requests.served(store, slug, address, at)
        return found

    patch.setattr(revive_requests, "waiting", dropped)


def _request_kept(patch: pytest.MonkeyPatch) -> None:
    patch.setattr(revive_requests, "served", lambda *_given: None)


@pytest.mark.feature("told-before-marked")
@pytest.mark.parametrize(
    "plant",
    [
        _lines_noted_first,
        _notice_never_owed,
        _outage_dropped_first,
        _post_never_owed,
        _wake_saved_as_sent,
        _request_dropped_first,
        _request_kept,
    ],
)
def test_the_check_fails_once_a_step_marks_first_or_never(
    monkeypatch: pytest.MonkeyPatch, plant: Callable[[pytest.MonkeyPatch], None]
) -> None:
    plant(monkeypatch)
    assert told_before_marked.told_again() is False
