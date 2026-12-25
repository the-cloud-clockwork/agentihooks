"""Tests that a controller rides out a silent store between taking the lead and its first pass."""

import json
import signal
import threading
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import operator_env
from scripts.storage.errors import StoreSilent
from scripts.swarm import commands, controller, redis_grace, replica
from scripts.swarm.store import RedisStore
from scripts.swarm_ledger import ledger_link
from scripts.swarm_v2 import control_service, proof_swarm

pytestmark = pytest.mark.unit

HIVE = "agentihooks-swarm"
SILENT = "nats did not answer: nats: timeout"
PROOFS, HOST = "proof swarm check", "control service start"
AGAIN = "controller: the store did not answer the start, trying again after {}s: " + SILENT + "\n"


class _LostLead(Exception):
    pass


class _Start:
    """One controller start on a fake clock, whose ``failing`` step gets no answer for its first ``silent`` reads."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, failing: str, silent: float, owner: str = "pod-a") -> None:
        from tests.store_double import StoreDouble

        self.failing, self.silent, self.now = failing, silent, 0.0
        self.store = RedisStore(StoreDouble())
        self.steps: list[str] = []
        self.waits: list[float] = []
        self.health: list[str] = []
        self.on_wait: Callable[[], None] = lambda: None
        monkeypatch.setattr(controller, "STOPPING", threading.Event())
        monkeypatch.setattr(controller, "DRAINING", threading.Event())
        monkeypatch.setenv(replica.REPLICA_ENV, owner)
        monkeypatch.delenv(proof_swarm.PROOF_ENV, raising=False)
        monkeypatch.delenv(proof_swarm.SCRATCH_ENV, raising=False)
        monkeypatch.setattr(operator_env, "fill", lambda env: None)
        monkeypatch.setattr(operator_env, "classifier", lambda env: [])
        monkeypatch.setattr(signal, "signal", lambda number, handler: "previous")
        monkeypatch.setattr(ledger_link, "remote", lambda env: True)
        monkeypatch.setattr(commands, "hive_id", lambda: HIVE)
        monkeypatch.setattr(redis_grace.Outage, "from_environ", lambda: redis_grace.Outage(120, lambda: self.now))
        monkeypatch.setattr(controller, "connect", lambda: self.store)
        monkeypatch.setattr(controller, "sleep", self._wait)
        monkeypatch.setattr(controller, "_keep_credential", lambda env, at: None)
        monkeypatch.setattr(controller, "_lead", lambda at, env, lock: lock.take())
        monkeypatch.setattr(controller, "_lost", self._lost)
        monkeypatch.setattr(controller, "_passes", lambda *args: self.steps.append("passes") or 0)
        monkeypatch.setattr(control_service, "stand_by", lambda env, at: self.health.append("open") or [])
        monkeypatch.setattr(control_service, "close", lambda servers: self.health.append("closed"))
        monkeypatch.setattr(control_service, "host", lambda env, at, hive: self._read(HOST))
        monkeypatch.setattr(self.store, "slugs", lambda: self._read(PROOFS) or [])

    def _read(self, step: str) -> None:
        self.steps.append(step)
        if step == self.failing and self.steps.count(step) <= self.silent:
            raise StoreSilent(SILENT)

    def _wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.health.append("wait")
        self.now += seconds
        self.on_wait()

    def _lost(self) -> None:
        raise _LostLead

    def holder(self) -> str:
        return replica.ReplicaLock(self.store.redis, HIVE, "reader").holder()


@pytest.mark.feature("controller-start-rides-out-slow-store")
@pytest.mark.parametrize(
    ("failing", "owner", "steps"),
    [
        (PROOFS, "pod-a", [PROOFS, PROOFS, PROOFS, HOST, "passes"]),
        (HOST, "pod-a", [PROOFS, HOST, HOST, HOST, "passes"]),
        (PROOFS, "", [PROOFS, PROOFS, PROOFS, HOST, "passes"]),
    ],
)
def test_a_start_whose_first_two_reads_time_out_goes_on_with_the_third(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failing: str, owner: str, steps: list[str]
) -> None:
    start = _Start(monkeypatch, failing, silent=2, owner=owner)

    assert controller.main(["run", "--once"]) == 0
    assert (start.steps, start.waits) == (steps, [1.0, 2.0])
    assert start.health == ["open", "wait", "closed"] * 2
    assert capsys.readouterr().err == AGAIN.format(1) + AGAIN.format(2)


@pytest.mark.feature("controller-start-rides-out-slow-store")
@pytest.mark.parametrize("failing", [PROOFS, HOST])
def test_a_start_ends_and_says_why_once_the_store_stays_silent_past_the_window(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failing: str
) -> None:
    start = _Start(monkeypatch, failing, silent=float("inf"))

    assert controller.main(["run", "--once"]) == 1
    assert start.waits == [1.0, 2.0, 4.0] + [8.0] * 7
    assert "passes" not in start.steps
    assert start.holder() == ""
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == len(start.waits) + 1
    assert lines[-1] == f"controller: the store did not answer the start for 60s ({SILENT})"


@pytest.mark.feature("controller-start-rides-out-slow-store")
def test_a_start_that_lost_the_lead_while_it_waited_runs_no_further_step(monkeypatch: pytest.MonkeyPatch) -> None:
    start = _Start(monkeypatch, PROOFS, silent=1)
    client: Any = start.store.redis
    start.on_wait = lambda: client.set(f"{replica.PREFIX}:{HIVE}", "pod-b")

    with pytest.raises(_LostLead):
        controller.main(["run", "--once"])
    assert start.steps == [PROOFS]
    assert start.holder() == "pod-b"


@pytest.mark.feature("controller-start-rides-out-slow-store")
def test_the_health_path_answers_while_a_real_service_start_waits_for_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm_v2 import standby
    from tests.test_swarm_v2_control_service import SLUG, _free_port, _hosted_environ, _store

    store, port = _store(), _free_port()
    environ = {**_hosted_environ(tmp_path, store, port), control_service.POD_IP_ENV: "127.0.0.1"}
    publish, published, answers = standby.publish_leader, list[str](), list[tuple[int, Any]]()

    def publish_leader(at: RedisStore, slug: str, address: str, ttl_ms: int | None = None) -> None:
        published.append(slug)
        if len(published) == 1:
            raise StoreSilent(SILENT)
        publish(at, slug, address, ttl_ms)

    def wait(seconds: float) -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v2/health/live", timeout=10) as response:
            answers.append((response.status, json.loads(response.read())))

    monkeypatch.setattr(standby, "publish_leader", publish_leader)
    monkeypatch.setattr(controller, "sleep", wait)
    service = controller._started(
        lambda: control_service.host(environ, store, "hive-fixture"), store, environ, None, redis_grace.Outage(120)
    )

    assert service is not None
    try:
        assert answers == [(200, {"probe": "shallow", "status": "standby"})]
        assert published == [SLUG, SLUG]
        assert service.server is not None and service.server.server_port == port
    finally:
        service.stop()
