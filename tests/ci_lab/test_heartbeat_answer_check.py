"""The fresh session check of a malformed heartbeat answer answers no once the lab worker's heartbeats break."""

import threading
from collections.abc import Callable
from contextlib import suppress

import pytest

from scripts.ci_lab import worker
from scripts.feature_checks import lab_heartbeat_answer
from scripts.swarm import fresh_proof

BEAT = vars(worker.Worker)["_beat"]


def ends_at_a_malformed_answer(pod: worker.Worker, lease: worker.Lease, lost: threading.Event) -> None:
    pod.client.heartbeat(lease.job, lease.token)


def says_nothing(pod: worker.Worker, lease: worker.Lease, lost: threading.Event) -> None:
    with suppress(ValueError):
        if pod.client.heartbeat(lease.job, lease.token) is None:
            lost.set()
            raise worker.Lost


def outlives_a_refused_token(pod: worker.Worker, lease: worker.Lease, lost: threading.Event) -> None:
    with suppress(worker.Lost):
        BEAT(pod, lease, lost)


@pytest.mark.feature("lab-worker-pod-loop")
def test_the_registered_check_passes_on_the_installed_worker() -> None:
    assert fresh_proof.CHECKS["lab-heartbeat-malformed-answer"] is lab_heartbeat_answer.goes_on
    assert lab_heartbeat_answer.goes_on() is True


@pytest.mark.feature("lab-worker-pod-loop")
@pytest.mark.parametrize("beat", [ends_at_a_malformed_answer, says_nothing, outlives_a_refused_token])
def test_the_check_fails_once_the_heartbeats_break(
    monkeypatch: pytest.MonkeyPatch, beat: Callable[[worker.Worker, worker.Lease, threading.Event], None]
) -> None:
    monkeypatch.setattr(lab_heartbeat_answer, "SECONDS", 0.5)
    monkeypatch.setattr(worker.Worker, "_beat", beat)
    assert lab_heartbeat_answer.goes_on() is False
