import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from scripts.ci_lab import __main__ as cli
from scripts.ci_lab import scheduler, verdict_bus
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.retry import Policy
from scripts.ci_lab.store import DISABLED, INDEX, RecordsIndex, Store, Verdict
from scripts.ci_lab.units import Priority
from scripts.ci_lab.verdict_bus import AGED, KEPT, READERS, SWITCH, BusIndex, VerdictsUnreachable
from scripts.events import factory, memory, nats
from scripts.events.bus import Bus, BusClosed, StateConflict, StateEntry, StateRefused
from scripts.events.config import BusConfig
from scripts.hub import registry, runner
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.left_clients import closing
from tests.ci_lab.left_clients import none_left as none_left
from tests.ci_lab.test_scheduler import HEAD_A, SUITE_MANIFEST, Port, Run, fake_redis, key, plan, ref, unit
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import staticless as staticless
from tests.events import nats_server

KINDS = {"static": AGED, "test": AGED, "mutant": KEPT, "stats": KEPT}


class Bucket:
    """A state bucket in memory that records each call and raises `error` while one is set."""

    def __init__(self) -> None:
        self.held: dict[str, StateEntry] = {}
        self.read: list[str] = []
        self.error: Exception | None = None
        self.busy = 0
        self.most = 0
        self.lock = threading.Lock()
        self.wait = 0.0

    def _answer(self) -> None:
        if self.error is not None:
            raise self.error

    def get(self, key: str) -> StateEntry | None:
        with self.lock:
            self.read.append(key)
            self.busy += 1
            self.most = max(self.most, self.busy)
        try:
            time.sleep(self.wait)
            self._answer()
            return self.held.get(key)
        finally:
            with self.lock:
                self.busy -= 1

    def get_many(self, keys: list[str]) -> list[StateEntry | None]:
        raise AssertionError("a bulk read of a suite reads the whole bucket")

    def create(self, key: str, value: bytes) -> int:
        self._answer()
        if key in self.held:
            raise StateConflict(key)
        self.held[key] = StateEntry(key=key, value=value, revision=1)
        return 1

    def update(self, key: str, value: bytes, revision: int) -> int:
        self._answer()
        if self.held[key].revision != revision:
            raise StateConflict(key)
        self.held[key] = StateEntry(key=key, value=value, revision=revision + 1)
        return revision + 1

    def delete(self, key: str, revision: int) -> int:
        raise NotImplementedError

    def watch(self, key: str, from_revision: int = 0) -> Iterator[StateEntry]:
        raise AssertionError("the verdict index watches nothing")


class Index:
    """A verdict store over two recorded buckets."""

    def __init__(self, tmp_path: Path) -> None:
        self.client = fake_redis()
        self.aged, self.kept = Bucket(), Bucket()
        self.objects = LocalObjects(tmp_path / "verdicts")
        self.store = Store(self.client, self.objects, BusIndex(self.aged, self.kept))


@pytest.fixture
def index(tmp_path: Path) -> Index:
    return Index(tmp_path)


def _verdict(kind: str, number: int = 1, passed: bool = True) -> Verdict:
    return Verdict(kind, key(kind, number), passed, False, 1.0)


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.parametrize("setting", [{}, {SWITCH: ""}, {SWITCH: "false"}, {SWITCH: "True"}, {SWITCH: "1"}])
def test_without_the_switch_the_index_is_in_the_labs_records_and_no_bus_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: dict[str, str]
) -> None:
    def refused(config: BusConfig) -> None:
        raise AssertionError("the bus was opened")

    monkeypatch.setattr(factory, "open_bus", refused)
    client = fake_redis()
    found = verdict_bus.opened(setting, client, LocalObjects(tmp_path))
    assert isinstance(found.index, RecordsIndex)
    verdict = _verdict("test")
    assert found.put(verdict, {}, b"")
    assert client.exists(f"{INDEX}test:{verdict.key}") == 1
    assert found.reader([unit(1, "test")])("test", verdict.key) == verdict


@pytest.mark.feature("lab-verdict-bus")
def test_the_records_lookup_reads_nothing_ahead_and_keeps_the_bypass(tmp_path: Path) -> None:
    client = fake_redis()
    found = Store(client, LocalObjects(tmp_path))
    red = _verdict("test", passed=False)
    lookup = found.reader([unit(1, "test")])
    bypassed = found.reader([unit(1, "test")], bypass_negative=True)
    found.put(red, {}, b"")
    assert lookup("test", red.key) == red
    assert bypassed("test", red.key) is None


@pytest.mark.feature("lab-verdict-bus")
def test_the_records_lookup_asks_the_store_only_when_it_is_called(tmp_path: Path) -> None:
    client = fake_redis()
    asked: list[tuple[Any, ...]] = []
    client.server.on_command = lambda *command: asked.append(command)
    lookup = Store(client, LocalObjects(tmp_path)).reader([unit(1, "test"), unit(2, "static")])
    assert asked == []
    assert lookup("test", key("test", 1)) is None
    assert asked == [("SISMEMBER", DISABLED, "test"), ("GET", f"{INDEX}test:{key('test', 1)}")]


@pytest.mark.feature("lab-verdict-bus")
def test_one_reader_asks_once_per_kind_whether_it_is_disabled_and_the_next_one_asks_again(index: Index) -> None:
    units = [unit(number, "test") for number in range(20)] + [unit(number, "static") for number in range(20)]
    for item in units:
        index.store.put(Verdict(item.kind, item.key, True, False, 1.0), {}, b"")
    index.store.disable("static")
    asked: list[tuple[Any, ...]] = []
    index.store.client.server.on_command = lambda *command: asked.append(command)
    lookup = index.store.reader(units)
    assert [lookup(item.kind, item.key) is not None for item in units] == [True] * 20 + [False] * 20
    assert asked == [("SISMEMBER", DISABLED, "test"), ("SISMEMBER", DISABLED, "static")]
    index.store.disable("test")
    assert index.store.reader(units)("test", units[0].key) is None


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.feature("lab-verdict-store-open-failure")
def test_the_switch_opens_both_buckets_without_creating_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[str, bool]] = []
    configs: list[BusConfig] = []
    closed: list[bool] = []

    class Bus:
        def close(self) -> None:
            closed.append(True)

        def state(self, bucket: str, fleet: bool = False) -> Bucket:
            opened.append((bucket, fleet))
            return Bucket()

    def open_bus(config: BusConfig) -> Bus:
        configs.append(config)
        return Bus()

    monkeypatch.setattr(factory, "open_bus", open_bus)
    for backend, fleet in (("nats", True), ("memory", False)):
        environ = {SWITCH: "true", "AGENTIHOOKS_BUS": backend, "AGENTIHOOKS_BUS_SCOPED": "1"}
        found = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path))
        assert isinstance(found.index, BusIndex)
        assert closed == []
        assert opened == [(AGED, fleet), (KEPT, fleet)]
        assert (configs[-1].backend, configs[-1].provision, configs[-1].scoped) == (backend, False, False)
        opened.clear()


@pytest.mark.feature("lab-verdict-store-open-failure")
@pytest.mark.parametrize("failed_bucket", [AGED, KEPT])
def test_a_failed_bucket_lookup_closes_its_client_and_preserves_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_bucket: str
) -> None:
    clients: list["Bus"] = []
    failure = RuntimeError("bucket unavailable")

    class Bus:
        def __init__(self) -> None:
            self.closed = False
            clients.append(self)

        def state(self, bucket: str, fleet: bool = False) -> Bucket:
            if bucket == failed_bucket:
                raise failure
            return Bucket()

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(factory, "open_bus", lambda config: Bus())
    with pytest.raises(RuntimeError) as raised:
        verdict_bus.opened({SWITCH: "true"}, fake_redis(), LocalObjects(tmp_path))

    assert raised.value is failure
    assert len(clients) == 1
    assert sum(not client.closed for client in clients) == 0


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.parametrize("kind", KINDS)
def test_a_verdict_is_written_once_in_the_bucket_of_its_kind_and_never_in_redis(index: Index, kind: str) -> None:
    verdict = _verdict(kind)
    assert index.store.put(verdict, {}, b"")
    holding, other = (index.aged, index.kept) if KINDS[kind] == AGED else (index.kept, index.aged)
    assert list(holding.held) == [f"{kind}.{verdict.key}"]
    assert json.loads(holding.held[f"{kind}.{verdict.key}"].value)["passed"] is True
    assert (other.held, index.client.keys("*")) == ({}, [])
    assert index.store.get(kind, verdict.key) == verdict
    assert index.store.put(_verdict(kind, passed=False), {}, b"") is False
    assert index.store.get(kind, verdict.key) == verdict
    assert holding.held[f"{kind}.{verdict.key}"].revision == 1


@pytest.mark.feature("lab-verdict-bus")
def test_a_new_report_replaces_a_stale_entry_and_a_missing_entry_is_indexed_again(index: Index) -> None:
    stale, fresh = _verdict("test", passed=False), _verdict("test")
    name = f"test.{fresh.key}"
    index.aged.create(name, json.dumps(stale.__dict__).encode())
    assert index.store.put(fresh, {}, b"")
    assert (index.store.get("test", fresh.key), index.aged.held[name].revision) == (fresh, 2)
    index.aged.held.clear()
    assert index.store.get("test", fresh.key) is None
    assert index.store.put(stale, {}, b"") is False
    assert index.store.get("test", fresh.key) == fresh


@pytest.mark.feature("lab-verdict-bus")
def test_a_write_that_loses_a_race_reads_the_entry_again(index: Index, monkeypatch: pytest.MonkeyPatch) -> None:
    index.aged.create("test.one", b"old")
    read, gone = index.aged.get, [True]

    def get(key: str) -> StateEntry | None:
        if gone:
            gone.pop()
            return None
        held = read(key)
        if len(index.aged.read) == 1:
            index.aged.update(key, b"other", 1)
        return held

    monkeypatch.setattr(index.aged, "get", get)
    new, newer = (json.dumps(asdict(_verdict("test", number))) for number in (1, 2))
    assert index.store.index.write("test", "one", new, replace=True) is True
    assert (index.aged.held["test.one"].value, index.aged.held["test.one"].revision) == (new.encode(), 3)
    assert index.store.index.write("test", "one", newer, replace=False) is False
    assert index.aged.held["test.one"].value == new.encode()
    assert index.store.index.write("test", "two", newer, replace=False) is True


@pytest.mark.feature("lab-verdict-bus")
def test_a_write_that_never_wins_stops_after_five_tries(index: Index, monkeypatch: pytest.MonkeyPatch) -> None:
    index.aged.create("test.one", b"old")

    def update(key: str, value: bytes, revision: int) -> int:
        raise StateConflict(key)

    monkeypatch.setattr(index.aged, "update", update)
    with pytest.raises(VerdictsUnreachable, match="^verdict index: test.one changed under each of 5 writes$"):
        index.store.index.write("test", "one", "new", replace=True)
    assert len(index.aged.read) == 5


@pytest.mark.feature("lab-verdict-bus")
def test_the_lookup_reads_each_unit_once_at_most_thirty_two_at_a_time_and_never_in_bulk(index: Index) -> None:
    units = [unit(number, "test") for number in range(100)] + [unit(1, "stats"), unit(1, "static")]
    for number in range(0, 100, 2):
        index.store.put(_verdict("test", number, passed=number % 4 == 0), {}, b"")
    index.store.put(_verdict("stats"), {}, b"")
    index.store.put(_verdict("static"), {}, b"")
    index.store.disable("static")
    index.aged.wait = 0.01
    lookup = index.store.reader([*units, *units])
    assert sorted(index.aged.read) == sorted(f"test.{item.key}" for item in units[:100])
    assert index.kept.read == [f"stats.{units[100].key}"]
    assert 1 < index.aged.most <= READERS == 32
    found = [lookup(item.kind, item.key) for item in units]
    assert [verdict and verdict.passed for verdict in found[:4]] == [True, None, False, None]
    assert sum(verdict is not None for verdict in found) == 51
    assert (found[100], found[101]) == (_verdict("stats"), None)
    bypassed = index.store.reader(units, bypass_negative=True)
    assert sum(bypassed(item.kind, item.key) is not None for item in units) == 26
    index.aged.read.clear()
    assert lookup("test", units[0].key) is not None
    assert index.aged.read == []


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.parametrize(
    "error",
    [nats.FetchTimeout(), TimeoutError(), ConnectionError("gone"), BusClosed("closed"), StateRefused("grant")],
)
def test_a_bus_that_does_not_answer_is_named_and_is_never_a_missing_verdict(index: Index, error: Exception) -> None:
    index.aged.error = error
    for call in (
        lambda: index.store.get("test", key("test", 1)),
        lambda: index.store.reader([unit(1, "test")]),
        lambda: index.store.put(_verdict("test"), {}, b""),
    ):
        with pytest.raises(VerdictsUnreachable, match=type(error).__name__):
            call()


@pytest.mark.feature("lab-verdict-bus")
def test_a_programming_error_is_not_taken_for_an_outage(index: Index) -> None:
    index.aged.error = RuntimeError("a bug")
    with pytest.raises(RuntimeError, match="^a bug$") as raised:
        index.store.reader([unit(1, "test")])
    assert not isinstance(raised.value, VerdictsUnreachable)


@pytest.mark.feature("lab-verdict-bus")
def test_a_closed_nats_bus_is_an_unreachable_index(url: str, tmp_path: Path) -> None:
    bus = nats.open_bus(BusConfig(url=url))
    found = Store(fake_redis(), LocalObjects(tmp_path / "objects"), BusIndex(bus.state(AGED), bus.state(KEPT)))
    bus.close()
    with pytest.raises(VerdictsUnreachable, match="BusClosed: bus is closed"):
        found.get("test", key("test", 1))


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.parametrize(
    ("value", "error"),
    [
        (b"\xff", "UnicodeDecodeError"),
        (b"{", "JSONDecodeError"),
        (b"[]", "TypeError"),
        (b"{}", "TypeError"),
        (b'{"flaky": true, "passed": false}', "TypeError"),
    ],
)
def test_an_entry_that_holds_no_verdict_runs_its_unit_and_the_next_put_replaces_it(
    index: Index, monkeypatch: pytest.MonkeyPatch, value: bytes, error: str
) -> None:
    printed: list[tuple[str, bool]] = []
    monkeypatch.setattr("builtins.print", lambda line, flush=False, file=None: printed.append((line, flush)))
    verdict = _verdict("test")
    name = f"test.{verdict.key}"
    index.store.put(verdict, {}, b"")
    index.aged.update(name, value, 1)
    assert index.store.reader([unit(1, "test")])("test", verdict.key) is None
    assert index.store.get("test", verdict.key) is None
    assert printed == [(f"verdict index: {name} holds no verdict: {error}", True)] * 2
    assert index.store.put(verdict, {}, b"") is False
    assert index.store.get("test", verdict.key) == verdict


@pytest.mark.feature("lab-verdict-bus")
def test_a_head_of_disabled_kinds_only_starts_while_the_bus_is_silent(lab: Callable[..., Run], index: Index) -> None:
    item = unit(1, "test")
    run = lab({HEAD_A: plan({"lint": (item,)})})
    _on_bus(run, index)
    run.store.disable("test")
    index.aged.error = TimeoutError("no answer")
    run.push(HEAD_A)
    run.tick(1000)
    assert run.engine.queue.pending() == [scheduler.job_id(HEAD_A, item)]
    assert index.aged.read == []


@pytest.mark.feature("lab-verdict-bus")
def test_reads_ahead_never_use_more_than_thirty_two_threads(index: Index, monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int | None] = []

    class Pool(ThreadPoolExecutor):
        def __init__(self, workers: int | None = None) -> None:
            sizes.append(workers)
            super().__init__(workers)

    monkeypatch.setattr(verdict_bus, "ThreadPoolExecutor", Pool)
    assert index.store.reader([])("test", "one") is None
    assert sizes == [32]


@pytest.mark.feature("lab-verdict-bus")
def test_a_service_grades_and_reads_ahead_through_the_index_its_environment_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: Policy())
    monkeypatch.setattr(scheduler, "worker_pods", lambda environ: fixtures.FakeKube())
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
    }
    for setting, kind in (({}, RecordsIndex), ({SWITCH: "true", "AGENTIHOOKS_BUS": "memory"}, BusIndex)):
        built = scheduler.build({**environ, **setting}, fake_redis(), LocalObjects(tmp_path), fixtures.Consumer([]))
        expander = built.ports.expander
        assert isinstance(built.store.index, kind)
        assert isinstance(expander, scheduler.MirrorExpander)
        assert expander.verdicts == built.store.get
        assert expander.reader == built.store.reader


@pytest.mark.feature("lab-verdict-bus")
def test_a_failed_read_stops_the_reads_still_waiting(index: Index) -> None:
    index.aged.error, index.aged.wait = TimeoutError("no answer"), 0.01
    with pytest.raises(VerdictsUnreachable):
        index.store.reader([unit(number, "test") for number in range(3000)])
    assert len(index.aged.read) < 1000


@pytest.mark.feature("lab-verdict-bus")
def test_a_login_that_may_not_purge_writes_verdicts_without_sweeping_the_bucket(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _environ(url)
    verdict_bus.buckets(environ)
    monkeypatch.setattr(nats, "purges", lambda credentials, bucket: False)

    async def swept(*_: Any) -> None:
        raise AssertionError("a write swept the bucket")

    monkeypatch.setattr(nats.nats_payload, "reclaim", swept)
    found = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path / "objects"))
    for kind in KINDS:
        assert found.put(_verdict(kind), {}, b"")
        assert found.get(kind, key(kind, 1)) == _verdict(kind)


def _on_bus(run: Run, index: Index) -> None:
    run.engine.store = Store(run.lab.client, run.lab.objects, BusIndex(index.aged, index.kept))


@pytest.mark.feature("lab-verdict-bus")
def test_a_head_whose_verdicts_cannot_be_read_waits_unchanged_and_is_graded_once_they_can(
    lab: Callable[..., Run], index: Index
) -> None:
    known, missing = unit(1, "test"), unit(2, "test")
    run = lab({HEAD_A: plan({"lint": (known, missing)})})
    _on_bus(run, index)
    run.cache(known)
    index.aged.error = TimeoutError("no answer")
    run.push(HEAD_A)
    actions = run.tick(1000)
    assert [line for line in actions if line.startswith(f"holding {HEAD_A}: verdict index")]
    [held] = run.lab.client.hgetall(scheduler.WAITING).values()
    assert json.loads(held).get("starts", 0) == 0
    assert run.grades() == []
    assert run.engine.queue.pending() == []
    index.aged.error = None
    run.tick(1100)
    units = run.grade(HEAD_A).units
    assert (units[ref(known)].outcome, units[ref(known)].job) == (scheduler.PASSED, "")
    assert (units[ref(missing)].outcome, units[ref(missing)].job) == ("", scheduler.job_id(HEAD_A, missing))
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-verdict-bus")
def test_a_verdict_that_cannot_be_written_ends_its_pass_and_the_next_pass_writes_it(
    lab: Callable[..., Run], index: Index, monkeypatch: pytest.MonkeyPatch
) -> None:
    printed: list[tuple[str, bool]] = []
    monkeypatch.setattr("builtins.print", lambda line, flush=False, file=None: printed.append((line, flush)))
    item = unit(1, "test")
    run = lab({HEAD_A: plan({"lint": (item,)})})
    _on_bus(run, index)
    run.push(HEAD_A)
    run.tick(1000)
    [grant] = run.lease()
    run.finish(grant, scheduler.PASSED, {"seconds": 1.0})

    class Relay:
        def tick(self) -> list[str]:
            return []

    def recover(_seconds: float) -> None:
        index.aged.error = None

    index.aged.error = TimeoutError("no answer")
    assert scheduler.serve(run.engine, Relay(), 0.0, 2, lambda: 1.1, recover) == 0
    assert ("pass 1 skipped: verdict index: TimeoutError: no answer", True) in printed
    assert run.grade(HEAD_A).conclusion == "success"
    verdict = run.store.get("test", item.key)
    assert verdict is not None and verdict.passed


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.usefixtures("staticless")
def test_a_merge_group_asks_for_the_verdicts_of_its_suite_in_one_call(tmp_path: Path) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = Port(SUITE_MANIFEST)
    expander = port.expander(tmp_path)
    plain = expander.expand(suite.request(Priority.QUEUE))
    every = fixtures._suite_units(suite, suite.head, fixtures.SUITE_DURATIONS)
    assert port.looked == [(batch.kind, batch.key) for batch in every]
    port.looked.clear()
    asked: list[list[str]] = []

    def reader(units: Any) -> Callable[[str, str], Verdict | None]:
        asked.append([batch.key for batch in units])
        return lambda kind, name: Verdict(kind, name, True, False, 1.0)

    expander.reader = reader
    assert expander.expand(suite.request(Priority.QUEUE)) == plain
    assert (asked, port.looked) == ([[batch.key for batch in every]], [])


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as running, closing():
        yield running


def _environ(url: str) -> dict[str, str]:
    return {SWITCH: "true", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}


def _config(environ: Mapping[str, str], bucket: str) -> Any:
    bus = nats.open_bus(BusConfig(url=environ["AGENTIHOOKS_BUS_URL"]))
    try:
        return bus._loop.run(bus._js.stream_info(f"KV_{bucket}")).config
    finally:
        bus.close()


@pytest.mark.feature("lab-verdict-bus")
def test_the_command_creates_the_missing_buckets_once_with_their_ages(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = _environ(url)
    assert cli.main(["verdict-buckets"], environ) == 0
    assert capsys.readouterr().out == f"{AGED}: created\n{KEPT}: created\n"
    aged, kept = _config(environ, AGED), _config(environ, KEPT)
    assert (aged.max_age, aged.max_msgs_per_subject, aged.max_bytes) == (604800, 1, 1 << 29)
    assert (kept.max_age or 0, kept.max_msgs_per_subject, kept.max_bytes) == (0, 1, 1 << 27)
    for bucket, config in ((AGED, aged), (KEPT, kept)):
        assert (config.subjects, config.num_replicas) == ([f"$KV.{bucket}.>"], 1)
        assert (config.deny_delete, bool(config.allow_rollup_hdrs), bool(config.allow_direct)) == (True, False, False)
        assert config.discard == "new"
    assert cli.main(["verdict-buckets"], environ) == 0
    assert capsys.readouterr().out == f"{AGED}: exists\n{KEPT}: exists\n"
    assert cli.main(["verdict-buckets", "--apply"], environ) == 2
    assert capsys.readouterr().err == "usage: python -m scripts.ci_lab verdict-buckets\n"


@pytest.mark.feature("lab-verdict-bus")
def test_a_hub_start_creates_both_buckets_and_a_second_start_changes_nothing(url: str, tmp_path: Path) -> None:
    environ = _environ(url)
    found: list[list[dict[str, Any]]] = []
    held: list[list[Verdict | None]] = []
    for _ in range(2):
        hub = nats.open_bus(BusConfig(url=url, scoped=True))
        try:
            verdict_bus.provision(cast(Bus, hub))
        finally:
            hub.close()
        found.append([_config(environ, bucket).as_dict() for bucket in (AGED, KEPT)])
        store = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path / "objects"))
        held.append([store.get(kind, key(kind, 1)) for kind in ("test", "stats")])
        store.put(_verdict("test"), {}, b"")
        store.put(_verdict("stats"), {}, b"")
    assert held == [[None, None], [_verdict("test"), _verdict("stats")]]
    assert found[0] == found[1]
    aged, kept = found[0]
    assert (aged["max_age"], aged["max_msgs_per_subject"], aged["max_bytes"]) == (604800 * 10**9, 1, 1 << 29)
    assert (kept["max_age"], kept["max_msgs_per_subject"], kept["max_bytes"]) == (0, 1, 1 << 27)
    assert not any(config["allow_rollup_hdrs"] for config in found[0])


@pytest.mark.feature("lab-verdict-bus")
def test_a_hub_that_cannot_create_a_lab_bucket_starts_and_names_each_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    passes: list[object] = []
    opened = memory.open_bus(BusConfig())
    state = opened.state

    def refused(bucket: str) -> Any:
        if bucket not in (AGED, KEPT):
            return state(bucket)
        asked.append(bucket)
        raise StateRefused("no create grant")

    def once(hub: runner.HubRunner) -> dict[str, list[str]]:
        passes.append(hub)
        return {}

    monkeypatch.setattr(opened, "state", refused)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry([]))
    monkeypatch.setattr(runner.HubRunner, "run_once", once)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv("LEDGER_URL", raising=False)

    assert runner.main(["run", "--once"]) == 0

    assert (asked, len(passes)) == ([AGED, KEPT], 1)
    said = capsys.readouterr().err
    for bucket in (AGED, KEPT):
        assert f"hub: the lab bucket {bucket} is not there (StateRefused: no create grant)\n" in said


@pytest.mark.feature("lab-verdict-bus")
def test_an_entry_leaves_its_bucket_at_its_age_and_the_next_put_indexes_it_again(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(nats.STATE_LIMITS, AGED, {"history": 1, "max_bytes": 1 << 20, "ttl": 2})
    environ = _environ(url)
    verdict_bus.buckets(environ)
    found = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path / "objects"))
    aged, kept = _verdict("test"), _verdict("stats")
    assert found.put(aged, {}, b"") and found.put(kept, {}, b"")
    assert found.get("test", aged.key) == aged
    assert found.put(aged, {}, b"") is False
    stop = time.monotonic() + 20
    while found.get("test", aged.key) is not None:
        assert time.monotonic() < stop
        time.sleep(0.1)
    lookup = found.reader([unit(1, "test"), unit(1, "stats")])
    assert (lookup("test", aged.key), lookup("stats", kept.key)) == (None, kept)
    assert found.put(aged, {}, b"") is False
    assert found.get("test", aged.key) == aged


@pytest.mark.feature("lab-verdict-bus")
@pytest.mark.parametrize("bucket", [AGED, KEPT])
def test_a_verdict_bucket_is_created_on_as_many_servers_as_the_bus_asks_for(bucket: str) -> None:
    js = SimpleNamespace(add_stream=AsyncMock(), key_value=AsyncMock())
    found = asyncio.run(nats.provision_state(cast(Any, js), bucket, 3))
    [call] = js.add_stream.await_args_list
    assert call.kwargs == {"num_replicas": 3}
    assert call.args[0].name == f"KV_{bucket}"
    js.key_value.assert_awaited_once_with(bucket)
    assert found is js.key_value.return_value


@pytest.mark.feature("lab-verdict-bus")
def test_a_write_cannot_empty_a_verdict_bucket_through_a_rollup(url: str, tmp_path: Path) -> None:
    from nats.js.errors import APIError

    environ = _environ(url)
    verdict_bus.buckets(environ)
    found = verdict_bus.opened(environ, fake_redis(), LocalObjects(tmp_path / "objects"))
    assert found.put(_verdict("test"), {}, b"") and found.put(_verdict("stats"), {}, b"")
    bus = nats.open_bus(BusConfig(url=url))
    try:
        for bucket in (AGED, KEPT):
            for scope in ("all", "sub"):
                write = bus._js.publish(f"$KV.{bucket}.other", b"{}", headers={"Nats-Rollup": scope})
                with pytest.raises(APIError, match="rollup not permitted"):
                    bus._loop.run(write)
    finally:
        bus.close()
    assert found.get("test", key("test", 1)) == _verdict("test")
    assert found.get("stats", key("stats", 1)) == _verdict("stats")


@pytest.mark.feature("lab-verdict-bus")
def test_a_missing_bucket_stops_the_lab_at_its_start(url: str, tmp_path: Path) -> None:
    from nats.js.errors import NotFoundError

    with pytest.raises(NotFoundError):
        verdict_bus.opened(_environ(url), fake_redis(), LocalObjects(tmp_path / "objects"))
