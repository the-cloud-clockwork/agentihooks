"""The lab opens its queue and grades in Redis or, once switched, in the NATS bucket the hub creates."""

import runpy
import socket
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_lab import contract, lab_records, scheduler
from scripts.ci_lab.queue import Queue
from scripts.events import factory, memory, nats
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.record_names import LAB_BUCKET
from scripts.hive import nats_grant
from scripts.hub import registry, runner
from scripts.inbox import record_store
from scripts.inbox.record_client import GATE, ON_RECORDS
from tests.ci_lab.test_queue import unit
from tests.events.nats_server import running

GRADE = {"run": "one", "tier": 3, "conclusion": "", "units": {"test:a": {"kind": "test", "key": "a", "held": True}}}


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with running(tmp_path / "nats") as found:
        yield found


def _environ(url: str) -> dict[str, str]:
    return {contract.RECORDS: "true", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}


def _hub_start(url: str) -> None:
    hub = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
    try:
        lab_records.provision(cast(Bus, hub), 1)
    finally:
        hub.close()


@pytest.mark.feature("lab-records-store")
def test_the_queue_and_a_grade_outlive_a_scheduler_and_a_hub_start(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _hub_start(url)
    first = lab_records.opened(_environ(url))
    names = Queue(first).enqueue([unit("a"), unit("b")], "head", {})
    key = f"{scheduler.GRADES}one"
    first.transaction(partial(scheduler.stage_grade, document=GRADE), key)
    _hub_start(url)

    second = lab_records.opened(_environ(url))

    assert names == ["head:test:a", "head:test:b"] and Queue(second).pending() == names
    assert scheduler.stored_grade(second, key) == scheduler.stored_grade(first, key) is not None
    records = second.store.records
    assert (records.bucket, records.get(GATE).value) == (LAB_BUCKET, ON_RECORDS.encode())
    assert capsys.readouterr().err == ""


@pytest.mark.feature("lab-records-store")
def test_the_lab_does_not_start_without_the_bucket(url: str) -> None:
    from scripts.storage.errors import StoreError

    with pytest.raises(StoreError):
        lab_records.opened(_environ(url))


@pytest.mark.feature("lab-records-store")
@pytest.mark.parametrize("switch", [None, "", "1", "True"])
def test_any_other_switch_opens_the_labs_redis(monkeypatch: pytest.MonkeyPatch, switch: str | None) -> None:
    import redis

    def from_url(url: str, **options: Any) -> tuple[str, dict[str, Any]]:
        return url, options

    monkeypatch.setattr(redis.Redis, "from_url", from_url)
    environ = {contract.REDIS_URL: "redis://lab"} | ({} if switch is None else {contract.RECORDS: switch})
    assert lab_records.opened(environ) == ("redis://lab", {"decode_responses": True})


@pytest.mark.feature("lab-records-store")
def test_a_lab_on_records_starts_without_asking_for_a_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: Any) -> None:
        raise AssertionError("a lab on records looked for a Redis")

    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(scheduler, "main", lambda argv, environ: 7)
    monkeypatch.delenv(contract.REDIS_URL, raising=False)
    monkeypatch.setenv(contract.RECORDS, "true")
    assert contract.scheduler([]) == 7
    monkeypatch.setattr(sys, "argv", ["ci_lab", "scheduler"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("scripts.ci_lab", run_name="__main__")
    assert ended.value.code == 7


@pytest.mark.feature("lab-records-store")
def test_a_hub_that_cannot_create_the_bucket_names_it(capsys: pytest.CaptureFixture[str]) -> None:
    lab_records.provision(cast(Bus, memory.open_bus(BusConfig())), 1)
    assert capsys.readouterr().err.startswith(f"hub: the lab bucket {LAB_BUCKET} is not there (")


@pytest.mark.feature("lab-records-store")
def test_the_hub_asks_for_the_labs_bucket_at_the_given_replicas_and_names_the_refusal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[object, str, int]] = []

    class Answering:
        def __init__(self, bus: object, bucket: str) -> None:
            self.named = (bus, bucket)

        def provision(self, replicas: int) -> None:
            asked.append((*self.named, replicas))
            raise ValueError("refused")

    monkeypatch.setattr(record_store, "Answering", Answering)
    bus = cast(Bus, memory.open_bus(BusConfig()))

    lab_records.provision(bus, 3)

    assert asked == [(bus, LAB_BUCKET, 3)]
    assert capsys.readouterr().err == f"hub: the lab bucket {LAB_BUCKET} is not there (ValueError: refused)\n"


@pytest.mark.feature("lab-records-store")
def test_the_lab_opens_its_bus_unscoped_and_reconnecting_and_creates_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    configs: list[BusConfig] = []

    class Opened(Exception):
        pass

    def open_bus(config: BusConfig) -> None:
        configs.append(config)
        raise Opened

    monkeypatch.setattr(factory, "open_bus", open_bus)

    with pytest.raises(Opened):
        lab_records.opened({**_environ("nats://lab"), "AGENTIHOOKS_BUS_SCOPED": "1"})

    [config] = configs
    assert config.url == "nats://lab"
    assert config.provision is False
    assert config.scoped is False
    assert config.reconnect is True


@pytest.mark.feature("lab-records-store")
@pytest.mark.parametrize(("backend", "asked"), [("nats", [3]), ("memory", [])])
def test_a_hub_on_nats_creates_the_bucket_at_its_replica_count(
    monkeypatch: pytest.MonkeyPatch, backend: str, asked: list[int]
) -> None:
    class Admission:
        def __init__(self, source: object) -> None:
            pass

        def copy(self) -> None:
            pass

    provisioned: list[tuple[Bus, int]] = []

    def provision(bus: Bus, replicas: int) -> None:
        provisioned.append((bus, replicas))

    def run_once(hub: runner.HubRunner) -> dict[str, list[str]]:
        return {}

    opened = memory.open_bus(BusConfig())
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner, "Admission", Admission)
    monkeypatch.setattr(runner.readiness, "Source", object)
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter: None)
    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry([]))
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    monkeypatch.setattr(lab_records, "provision", provision)
    monkeypatch.setenv("AGENTIHOOKS_BUS", backend)
    monkeypatch.setenv("AGENTIHOOKS_BUS_REPLICAS", "3")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)

    assert runner.main(["run", "--once"]) == 0
    assert provisioned == [(opened, replicas) for replicas in asked]


@pytest.mark.feature("lab-records-store")
def test_the_hub_may_sweep_the_labs_parts_and_write_none_of_its_keys() -> None:
    named = {subject for subject in nats_grant.CONTROLLER_PUBLISH if LAB_BUCKET in subject}
    assert named == {
        f"$JS.API.DIRECT.GET.KV_{LAB_BUCKET}",
        f"$JS.FC.KV_{LAB_BUCKET}.>",
        f"$KV.{LAB_BUCKET}.p.>",
        f"$KV.{LAB_BUCKET}._check.*",
    }
