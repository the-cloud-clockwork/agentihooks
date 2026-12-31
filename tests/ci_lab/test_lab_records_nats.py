"""The lab opens its queue and grades in the NATS bucket the hub creates, and nowhere else."""

import ast
import runpy
import socket
import subprocess
import sys
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_lab import contract, lab_records, scheduler, stored_kinds
from scripts.ci_lab.queue import Queue
from scripts.events import factory, memory, nats
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.record_names import LAB_BUCKET
from scripts.hive import nats_grant
from scripts.hub import registry, runner
from scripts.inbox import record_store
from scripts.inbox.record_client import GATE, ON_RECORDS
from tests.ci_lab.left_clients import closing
from tests.ci_lab.left_clients import none_left as none_left
from tests.ci_lab.test_queue import unit
from tests.events.nats_server import running

ROOT = Path(__file__).resolve().parents[2]
WITHOUT_REDIS = """
import importlib, pkgutil, sys
sys.modules["redis"] = None
import scripts.ci_lab as lab
for module in pkgutil.walk_packages(lab.__path__, "scripts.ci_lab."):
    if not module.name.endswith("__main__"):
        importlib.import_module(module.name)
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.units import Unit
from tests.store_double import StoreDouble
jobs = Queue(StoreDouble())
print(*jobs.enqueue([Unit("test", "a", ("tests/a.py::t",), "")], "head", {}), len(jobs.pending()))
"""
GRADE = {"run": "one", "tier": 3, "conclusion": "", "units": {"test:a": {"kind": "test", "key": "a", "held": True}}}


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with running(tmp_path / "nats") as found, closing():
        yield found


def _environ(url: str) -> dict[str, str]:
    return {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}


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


@pytest.mark.feature("lab-queue-turn-line")
def test_the_scheduler_counts_every_message_its_steps_store(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    stored = stored_kinds.Stored()
    monkeypatch.setattr(stored_kinds, "STORED", stored)
    _hub_start(url)
    client = lab_records.opened(_environ(url))
    Queue(client).enqueue([unit("a")], "head", {})
    records = client.store.records
    kinds, _, _ = stored.take()
    assert (kinds["queue job"], kinds["other"]) == (1, 1)
    assert kinds.total() == records._run(records._info())["state"]["last_seq"]


@pytest.mark.feature("lab-records-store")
def test_the_lab_does_not_start_without_the_bucket(url: str) -> None:
    from scripts.storage.errors import StoreError

    with pytest.raises(StoreError):
        lab_records.opened(_environ(url))


@pytest.mark.feature("lab-records-store")
@pytest.mark.parametrize("left_over", [{}, {"CI_LAB_RECORDS": ""}, {"CI_LAB_RECORDS": "false"}])
def test_a_lab_with_no_store_named_opens_its_nats_records(url: str, left_over: dict[str, str]) -> None:
    _hub_start(url)
    records = lab_records.opened(_environ(url) | left_over).store.records
    assert (records.bucket, records.get(GATE).value) == (LAB_BUCKET, ON_RECORDS.encode())


@pytest.mark.feature("lab-records-store")
def test_no_lab_module_loads_the_redis_client() -> None:
    modules = {path: ast.parse(path.read_text()) for path in (ROOT / "scripts/ci_lab").rglob("*.py")}
    named = {
        (path.relative_to(ROOT).as_posix(), name)
        for path, tree in modules.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (getattr(node, "module", None) or "", *(alias.name for alias in node.names))
        if name.split(".")[0] == "redis" or name.endswith("redis_backend")
    }
    assert modules and named == set()


@pytest.mark.feature("lab-records-store")
def test_every_lab_module_loads_and_its_queue_runs_where_the_redis_client_is_not_installed() -> None:
    found = subprocess.run([sys.executable, "-c", WITHOUT_REDIS], cwd=ROOT, capture_output=True, text=True)
    assert (found.returncode, found.stderr) == (0, "")
    assert found.stdout.split() == ["head:test:a", "1"]


@pytest.mark.feature("lab-records-store")
@pytest.mark.parametrize(
    ("named", "said"),
    [
        ({"CI_LAB_REDIS_URL": "redis://lab", "AGENTIHOOKS_BUS": "nats"}, "Release 2.17.1581 is the last"),
        ({"AGENTIHOOKS_BUS": "memory"}, "set AGENTIHOOKS_BUS=nats"),
        ({}, "set AGENTIHOOKS_BUS=nats"),
    ],
)
def test_a_lab_that_names_a_redis_or_no_nats_does_not_start_and_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], named: dict[str, str], said: str
) -> None:
    def started(argv: list[str], environ: Any) -> int:
        raise AssertionError("the scheduler started")

    monkeypatch.setattr(scheduler, "main", started)
    for name in ("CI_LAB_REDIS_URL", "AGENTIHOOKS_BUS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in named.items():
        monkeypatch.setenv(name, value)
    assert contract.scheduler([]) == 1
    assert said in capsys.readouterr().err
    for command in (["scheduler"], ["audit"]):
        monkeypatch.setattr(sys, "argv", ["ci_lab", *command])
        with pytest.raises(SystemExit) as ended:
            runpy.run_module("scripts.ci_lab", run_name="__main__")
        assert ended.value.code == 1
        assert said in capsys.readouterr().err


@pytest.mark.feature("lab-records-store")
def test_a_lab_on_records_starts_without_asking_for_a_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*_: Any) -> None:
        raise AssertionError("a lab on records looked for a Redis")

    monkeypatch.setattr(socket, "create_connection", refused)
    monkeypatch.setattr(scheduler, "main", lambda argv, environ: 7)
    monkeypatch.delenv("CI_LAB_REDIS_URL", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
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
            self.copy_times: dict[str, tuple[int, int]] = {}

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
    monkeypatch.setattr(runner.slots, "serve", lambda bus, admitter, free: None)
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
