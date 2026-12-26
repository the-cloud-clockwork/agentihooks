"""The live check of a silent store answers no once a beat has no limit or a new connection forgets the swarms."""

from collections.abc import Generator
from contextlib import contextmanager

import pytest

from scripts.events import nats
from scripts.feature_checks import hive_silent_store
from scripts.hive import lanes
from scripts.swarm import fresh_proof

CHECK = "hive-silent-store"


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_the_registered_check_sees_a_beat_outlive_a_silent_store() -> None:
    assert fresh_proof.CHECKS[CHECK] is hive_silent_store.beats_again
    assert hive_silent_store.beats_again()


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_the_registered_check_fails_once_a_beat_has_no_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def unlimited(_seconds: float) -> Generator[None, None, None]:
        yield

    monkeypatch.setattr(lanes, "calls_within", unlimited)
    monkeypatch.setattr(nats, "LOOP_RUN_S", 1.5)
    assert not hive_silent_store.beats_again()


@pytest.mark.feature("hive-presence-outlives-held-lane-loop")
def test_the_registered_check_fails_once_a_new_connection_forgets_the_swarms(monkeypatch: pytest.MonkeyPatch) -> None:
    keep = lanes._keep_beating

    def forgetful(environ: object, serving: object, wait: object, _beats: object) -> None:
        keep(environ, serving, wait, lanes._Beats())  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(lanes, "_keep_beating", forgetful)
    assert not hive_silent_store.beats_again()
