"""Tests that a controller rides out a silent store between taking the lead and its first pass."""

import json
import signal
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from scripts import operator_env
from scripts.storage.errors import StoreSilent
from scripts.swarm import commands, controller, lease, redis_grace, replica
from scripts.swarm.store import RedisStore
from scripts.swarm_ledger import ledger_link
from scripts.swarm_v2 import proof_swarm, standby, starting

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
        from scripts.swarm_v2 import control_service
        from tests.store_double import StoreDouble

        self.failing, self.silent, self.now = failing, silent, 0.0
        self.store = RedisStore(StoreDouble())
        self.steps: list[str] = []
        self.waits: list[float] = []
        self.alive = False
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
        monkeypatch.setattr(controller, "scheduled_wait", self._wait)
        monkeypatch.setattr(controller, "_keep_credential", lambda env, at: None)
        monkeypatch.setattr(controller, "_lead", lambda at, env, lock: lock.take())
        monkeypatch.setattr(controller, "_lost", self._lost)
        monkeypatch.setattr(controller, "_passes", lambda *args: self.steps.append("passes") or 0)
        monkeypatch.setattr(control_service, "starting", self._answering)
        monkeypatch.setattr(control_service, "host", lambda env, at, hive: self._read(HOST))
        monkeypatch.setattr(self.store, "slugs", lambda: self._read(PROOFS) or [])

    @contextmanager
    def _answering(self, environ: Mapping[str, str]) -> Generator[None]:
        assert not self.alive
        self.alive = True
        try:
            yield
        finally:
            self.alive = False

    def _read(self, step: str) -> None:
        assert self.alive is (step == PROOFS)
        self.steps.append(step)
        if step == self.failing and self.steps.count(step) <= self.silent:
            raise StoreSilent(SILENT)

    def _wait(self, seconds: float) -> None:
        assert self.alive
        self.waits.append(seconds)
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
@pytest.mark.parametrize(
    ("module", "name", "during"), [(lease, "acquire", "starting"), (standby, "publish_leader", "live")]
)
def test_the_health_path_answers_while_a_real_service_start_waits_for_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, module: ModuleType, name: str, during: str
) -> None:
    from scripts.swarm_v2 import control_service
    from tests.held_port import held_port
    from tests.test_swarm_v2_control_service import _hosted_environ, _store

    store, port = _store(), held_port()
    environ = {**_hosted_environ(tmp_path, store, port), control_service.POD_IP_ENV: "127.0.0.1"}
    answered, reads, answers = getattr(module, name), list[str](), list[str]()

    def live() -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v2/health/live", timeout=10) as response:
            answers.append(json.loads(response.read())["status"])

    def silent_once(*args: Any, **named: Any) -> Any:
        reads.append(name)
        if len(reads) == 1:
            live()
            raise StoreSilent(SILENT)
        return answered(*args, **named)

    def wait(seconds: float) -> None:
        live()
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/v2/health/ready", timeout=10)
        assert refused.value.code == 503

    monkeypatch.setattr(module, name, silent_once)
    monkeypatch.setattr(controller, "scheduled_wait", wait)
    service = controller._started(
        lambda: control_service.host(environ, store, "hive-fixture"), environ, None, redis_grace.Outage(120)
    )

    assert service is not None
    try:
        live()
        assert answers == [during, "starting", "live"]
        assert reads == [name, name]
    finally:
        service.stop()


@pytest.mark.feature("controller-start-rides-out-slow-store")
@pytest.mark.parametrize(
    ("method", "path"), [("POST", "/v2/health/live"), ("GET", "/v2/health/ready"), ("GET", "/v2/tasks")]
)
def test_a_starting_controller_answers_the_live_probe_and_refuses_the_rest(method: str, path: str) -> None:
    assert starting.route("GET", "/v2/health/live", "None", None) == (200, {"probe": "shallow", "status": "starting"})
    status, refused = starting.route(method, path, "None", None)
    assert (status, refused["error_class"], refused["message"]) == (503, "dependency_unavailable", standby.NO_LEADER)


@pytest.mark.feature("controller-start-rides-out-slow-store")
def test_the_live_probe_is_answered_while_the_proof_swarms_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_v2 import control_service
    from tests.held_port import held_port

    port, answers = held_port(), list[int]()

    def run(environ: Mapping[str, str], store: RedisStore) -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v2/health/live", timeout=10) as response:
            answers.append(response.status)

    monkeypatch.setattr(proof_swarm, "run", run)
    for _ in range(2):
        controller._check_proofs({control_service.PORT_ENV: str(port)}, cast(RedisStore, None), proof_swarm)
    assert answers == [200, 200]
