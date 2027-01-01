"""A hub that stops answers the asks it took and takes no new one, over a real bus."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.events import nats
from scripts.events.config import BusConfig
from scripts.hive import account_slots, lanes
from scripts.hub import registry, runner, slots
from tests.events.test_scoped_nats import POLICY, member
from tests.hive.test_lanes import offer
from tests.hive.test_nats_grant import _user_creds
from tests.hive.test_nats_grant import signer as signer
from tests.hub.test_free_hub import Silent
from tests.hub.test_runner import HeldInterval, Stop

pytestmark = pytest.mark.unit

WAIT_S = 10.0


class Named(Silent):
    """An admission that answers with the name of its hub once the test lets it."""

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name, self.taken = name, 0
        self.entered, self.ends = threading.Event(), threading.Event()

    def admit(self, slug: str, request: dict[str, Any]) -> dict[str, Any]:
        self.taken += 1
        self.entered.set()
        assert self.ends.wait(WAIT_S)
        return {"name": self.name, "task": {"id": request["task"]}}


@pytest.fixture
def opened(signer: Any) -> Iterator[Callable[[], Any]]:
    buses: list[Any] = []

    def another() -> Any:
        credentials = _user_creds(signer.account, "hub")
        config = BusConfig(backend="nats", url=signer.url, scoped=True, credentials=credentials, queue=POLICY)
        buses.append(nats.open_bus(config))
        return buses[-1]

    yield another
    for bus in buses:
        bus.close()


def ask(client: Any, task: str) -> str:
    request = {"op": "admit", "hive": "m1", "task": task, "lane": "eng", "generation": 2}
    return json.loads(client.for_swarm("rig").request("slots.rig.m1", json.dumps(request).encode(), 10_000))["result"][
        "name"
    ]


def run_until_stopped(
    monkeypatch: pytest.MonkeyPatch, bus: Any, admission: Named, stopping: Callable[[], None]
) -> None:
    """Run the hub's main over BUS until its admission took an ask, then stop it; STOPPING runs while its loops end."""
    stop = runner.HubRunner.stop

    def until_asked(_: runner.HubRunner) -> dict[str, list[str]]:
        assert admission.entered.wait(WAIT_S)
        raise Stop

    def stopped(hub: runner.HubRunner) -> None:
        stop(hub)
        stopping()

    HeldInterval.built = []
    with monkeypatch.context() as patch:
        patch.setenv("AGENTIHOOKS_BUS", "nats")
        patch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
        patch.setenv("HOSTNAME", "hub-0")
        patch.delenv("LEDGER_URL", raising=False)
        patch.setattr(runner, "open_bus", lambda config: bus)
        patch.setattr(runner, "Admission", lambda source: cast(Any, admission))
        patch.setattr(runner.readiness, "Source", object)
        patch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry())
        patch.setattr(runner.lab_records, "provision", lambda bus, replicas: None)
        patch.setattr(runner, "Interval", HeldInterval)
        patch.setattr(runner.HubRunner, "run_once", until_asked)
        patch.setattr(runner.HubRunner, "stop", stopped)
        with pytest.raises(Stop):
            runner.main(["run"])


@pytest.mark.feature("stopping-hub-answers-its-asks")
@pytest.mark.wall_clock
def test_a_stopping_hub_answers_the_ask_it_took_and_leaves_every_new_one_to_the_other_hub(
    monkeypatch: pytest.MonkeyPatch, opened: Callable[[], Any], signer: Any
) -> None:
    leaving, staying = Named("leaving"), Named("staying")
    staying.ends.set()
    client, answers = member(signer), list[str]()
    first = threading.Thread(target=lambda: answers.append(ask(client, "t1")), daemon=True)
    later: list[str] = []
    took: list[float] = []

    def another_hub_joins_and_is_asked() -> None:
        slots.serve(opened(), admitter=cast(Any, staying))
        for number in range(12):
            began = time.monotonic()
            beside = threading.Thread(target=lambda n=number: later.append(ask(client, f"later-{n}")), daemon=True)
            beside.start()
            beside.join(WAIT_S)
            took.append(time.monotonic() - began)
        threading.Timer(0.3, leaving.ends.set).start()

    threading.Timer(1.0, first.start).start()
    try:
        run_until_stopped(monkeypatch, opened(), leaving, another_hub_joins_and_is_asked)
        first.join(WAIT_S)
        assert answers == ["leaving"]
        assert later == ["staying"] * 12
        assert leaving.taken == 1
        assert max(took) < 1
    finally:
        leaving.ends.set()
        client.close()


@pytest.mark.feature("stopping-hub-answers-its-asks")
@pytest.mark.wall_clock
def test_an_ask_that_outlasts_the_bound_ends_with_the_hub(
    monkeypatch: pytest.MonkeyPatch, opened: Callable[[], Any], signer: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner, "ANSWER_S", 0.2)
    leaving, client = Named("leaving"), cast(Any, member(signer))

    def unanswered() -> None:
        with pytest.raises(TimeoutError):
            client.for_swarm("rig").request(
                "slots.rig.m1", json.dumps({"op": "admit", "hive": "m1", "task": "t1"}).encode(), 3_000
            )

    asking = threading.Thread(target=unanswered, daemon=True)
    threading.Timer(1.0, asking.start).start()
    try:
        began: list[float] = []
        run_until_stopped(monkeypatch, opened(), leaving, lambda: began.append(time.monotonic()))
        assert time.monotonic() - began[0] < 2
        assert "hub: 1 asks it took are not answered" in capsys.readouterr().err
    finally:
        leaving.ends.set()
        asking.join(WAIT_S)
        client.close()


@pytest.mark.feature("hive-asks-again-at-once")
@pytest.mark.wall_clock
def test_a_hub_that_ends_between_ask_and_answer_costs_the_hive_one_wait_and_the_other_hub_answers_the_second_ask(
    monkeypatch: pytest.MonkeyPatch, opened: Callable[[], Any], signer: Any
) -> None:
    monkeypatch.setattr(account_slots, "REQUEST_TIMEOUT_MS", 1_000)
    monkeypatch.setattr(lanes, "placed", lambda _, task: task)
    monkeypatch.setattr(lanes.serena_router_daemon, "ensure", lambda: True)
    monkeypatch.setattr(lanes.mcp_daemon, "ensure", lambda: True)
    ended, other = Named("ended"), Named("other")
    other.ends.set()
    gone, client = opened(), member(signer)
    slots.serve(gone, admitter=cast(Any, ended))

    def end_then_replace() -> None:
        assert ended.entered.wait(WAIT_S)
        gone.close()
        slots.serve(opened(), admitter=cast(Any, other))

    replacing = threading.Thread(target=end_then_replace, daemon=True)
    replacing.start()
    try:
        began = time.monotonic()
        lane = lanes.LaneTasks(client, "m1", lambda _: cast(Any, Mock(repo_origin="")))
        request = lane.request(offer())
        assert request is not None and request.name == "other"
        assert time.monotonic() - began < 2.5
        assert (ended.taken, other.taken) == (1, 1)
    finally:
        ended.ends.set()
        replacing.join(WAIT_S)
        client.close()
