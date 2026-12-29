"""The row of a Codex launch leaves the transport table once the launch has ended, and never before."""

import json
import time
from collections.abc import Iterator
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.codex_session import binding, supervisor
from scripts.codex_session.binding import (
    CONNECTED,
    DEGRADED,
    ENDPOINTS,
    EXITED,
    FAILED,
    PUBLISHING,
    RECORDS,
    SERVER_DIED,
    STARTING,
    STOOD_DOWN,
    BindingStore,
    TransportRecord,
)
from scripts.inbox.receipts import InboxContention
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.codex_session import test_supervisor as launches
from tests.codex_session.fakes import Clock, Server
from tests.codex_session.test_supervisor import root as root
from tests.codex_session.test_supervisor import server as server
from tests.codex_session.test_supervisor import store as store
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

SLUG = launches.SLUG
DAY_MS = 86_400_000
IDLE = Mock(live_names=Mock(return_value=set[str]()))


@pytest.fixture(params=["memory", "records"])
def bindings(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[BindingStore]:
    from tests.store_double import StoreDouble

    def made(client: Any) -> BindingStore:
        saved = RedisStore(client)
        saved.create(SwarmConfig(SLUG, "agentihooks", 1, 0))
        return BindingStore(saved)

    if request.param == "memory":
        yield made(StoreDouble())
        return
    with running(tmp_path_factory.mktemp("rows") / "nats") as url, opened(url, "rows") as records:
        yield made(records)


def listed(bindings: BindingStore, seat: str) -> AgentRecord:
    name = bindings.store.next_name(SLUG, "eng")
    return bindings.store.start_execution(SLUG, AgentRecord(name, "eng", "task", seat=f"{seat}@{SLUG}"))


def row(execution: str, state: str, name: str = "engineer@gone", **changes: Any) -> TransportRecord:
    base = TransportRecord(execution, 1, f"eng-9@{SLUG}", name, "task", f"unix:///run/{execution}/s", state=state)
    return replace(base, **changes)


def add(bindings: BindingStore, *records: TransportRecord) -> None:
    rows = {record.execution_id: json.dumps(asdict(record)) for record in records}
    bindings.redis.hset(bindings.store.key(SLUG, RECORDS), mapping=rows)


def kept(bindings: BindingStore) -> set[str]:
    return set(bindings.redis.hgetall(bindings.store.key(SLUG, RECORDS)))


def forget(bindings: BindingStore, execution: str) -> None:
    bindings.redis.hdel(bindings.store.key(SLUG, RECORDS), execution)


def reconcile(bindings: BindingStore, now_ms: int) -> None:
    bindings.store.execution_registry.reconcile(SLUG, IDLE, now_ms)


def contend_claim(bindings: BindingStore, monkeypatch: pytest.MonkeyPatch, record: TransportRecord) -> list[int]:
    endpoints = bindings.store.key(SLUG, ENDPOINTS)
    make_pipeline = bindings.redis.pipeline
    attempts: list[int] = []

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = make_pipeline(*args, **kwargs)
        checked = pipe.hget

        def changed_meanwhile(name: str, key: str) -> Any:
            if name == endpoints and key == record.endpoint_ref:
                attempts.append(len(attempts) + 1)
                bindings.redis.hset(endpoints, "other-endpoint", f"other-{attempts[-1]}")
            return checked(name, key)

        monkeypatch.setattr(pipe, "hget", changed_meanwhile, raising=False)
        return pipe

    monkeypatch.setattr(bindings.redis, "pipeline", pipeline)
    return attempts


@pytest.mark.feature("codex-ended-rows-removed")
@pytest.mark.parametrize("entry", ["sweep", "reconcile", "retired"])
def test_a_busy_ended_row_waits_while_the_sweep_removes_the_others(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from scripts.inbox.receipts import MOVE_ATTEMPTS

    if entry == "retired":
        agent = listed(bindings, "eng-1")
        busy = row(agent.execution_id, EXITED, agent.name, seat=agent.seat)
    else:
        busy = row("busy", EXITED)
    ready = row("ready", EXITED, seat=f"eng-8@{SLUG}")
    add(bindings, busy, ready)
    endpoints, publishing = (bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING))
    bindings.redis.hset(
        endpoints, mapping={busy.endpoint_ref: busy.execution_id, ready.endpoint_ref: ready.execution_id}
    )
    bindings.redis.hset(publishing, mapping={busy.seat: busy.execution_id, ready.seat: ready.execution_id})
    with monkeypatch.context() as patched:
        attempts = contend_claim(bindings, patched, busy)
        if entry == "retired":
            assert bindings.store.drop_agent(SLUG, busy.agent_name, 5)
            assert busy.agent_name not in bindings.store.listed(SLUG)
            assert bindings.get(SLUG, busy.execution_id) == busy
            assert len(attempts) == MOVE_ATTEMPTS
            attempts.clear()
        if entry == "sweep":
            assert bindings.sweep_ended(SLUG, 6) == 1
        else:
            reconcile(bindings, 6)
        assert len(attempts) == MOVE_ATTEMPTS
    assert kept(bindings) == {busy.execution_id}
    assert bindings.redis.hget(endpoints, busy.endpoint_ref) == busy.execution_id
    assert bindings.redis.hget(publishing, busy.seat) == busy.execution_id
    assert bindings.redis.hget(endpoints, ready.endpoint_ref) is None
    assert bindings.redis.hget(publishing, ready.seat) is None
    assert bindings.sweep_ended(SLUG, 7) == 1
    assert kept(bindings) == set()
    assert bindings.redis.hget(endpoints, busy.endpoint_ref) is None
    assert bindings.redis.hget(publishing, busy.seat) is None


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_busy_managed_retirement_waits_while_other_agents_retire(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.receipts import MOVE_ATTEMPTS
    from scripts.swarm import reaper, runtime
    from scripts.swarm.store import APP_SERVER_TRANSPORT

    agents = [
        bindings.store.start_execution(
            SLUG,
            AgentRecord(
                bindings.store.next_name(SLUG, "eng"),
                "eng",
                "task",
                harness="codex",
                seat=f"eng-{index}@{SLUG}",
                transport=APP_SERVER_TRANSPORT,
            ),
        )
        for index in (1, 2)
    ]
    busy, ready = [
        row(
            agent.execution_id,
            CONNECTED,
            agent.name,
            seat=agent.seat,
            execution_generation=agent.generation,
            server_pid=123 + index,
            server_start_identity=456 + index,
            active_turn_id="turn",
        )
        for index, agent in enumerate(agents)
    ]
    add(bindings, busy, ready)
    endpoints, publishing = (bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING))
    bindings.redis.hset(
        endpoints, mapping={busy.endpoint_ref: busy.execution_id, ready.endpoint_ref: ready.execution_id}
    )
    bindings.redis.hset(publishing, mapping={busy.seat: busy.execution_id, ready.seat: ready.execution_id})
    monkeypatch.setattr(runtime, "connect", lambda: bindings.store)
    monkeypatch.setattr("scripts.herdr_panes.load", lambda environ: [])
    runner = runtime.HerdrRuntime(herdr=Mock(return_value={"panes": []}))
    runner.end = Mock(return_value=reaper.Outcome((123,)))
    with monkeypatch.context() as patched:
        attempts = contend_claim(bindings, patched, busy)
        assert runner.retire(agents[0]) is False
        assert len(attempts) == MOVE_ATTEMPTS
        assert "the inbox changed meanwhile" in runner.refusal(agents[0])["refusal"]
        ended = bindings.get(SLUG, busy.execution_id)
        assert ended is not None and ended.state == EXITED and ended.active_turn_id == ""
        assert bindings.redis.hget(endpoints, busy.endpoint_ref) == busy.execution_id
        assert bindings.redis.hget(publishing, busy.seat) == busy.execution_id
        assert runner.retire(agents[1]) is True
        assert bindings.store.drop_agent(SLUG, agents[1].name, 5)
        assert set(bindings.store.listed(SLUG)) == {agents[0].name}
        assert kept(bindings) == {busy.execution_id}
    assert runner.retire(agents[0]) is True
    assert bindings.store.drop_agent(SLUG, agents[0].name, 6)
    assert bindings.store.listed(SLUG) == set()
    assert kept(bindings) == set()
    assert bindings.redis.hget(endpoints, busy.endpoint_ref) is None
    assert bindings.redis.hget(publishing, busy.seat) is None


@pytest.mark.feature("codex-ended-rows-removed")
@pytest.mark.parametrize("entry", ["end", "settle_dead"])
def test_a_busy_claim_still_raises_outside_the_sweep(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from scripts.inbox.receipts import MOVE_ATTEMPTS

    busy = row("busy", CONNECTED)
    add(bindings, busy)
    endpoints, publishing = (bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING))
    bindings.redis.hset(endpoints, busy.endpoint_ref, busy.execution_id)
    bindings.redis.hset(publishing, busy.seat, busy.execution_id)
    attempts = contend_claim(bindings, monkeypatch, busy)
    with pytest.raises(InboxContention, match="the inbox changed meanwhile"):
        if entry == "end":
            bindings.end(SLUG, replace(busy, state=EXITED))
        else:
            bindings.settle_dead(SLUG, busy)
    assert len(attempts) == MOVE_ATTEMPTS
    assert kept(bindings) == {busy.execution_id}
    assert bindings.redis.hget(endpoints, busy.endpoint_ref) == busy.execution_id
    assert bindings.redis.hget(publishing, busy.seat) == busy.execution_id


@pytest.mark.feature("codex-ended-rows-removed")
def test_the_row_of_an_exited_launch_goes_with_its_agent(bindings: BindingStore) -> None:
    ended, live = listed(bindings, "eng-1"), listed(bindings, "eng-2")
    add(bindings, row(ended.execution_id, EXITED, ended.name), row(live.execution_id, CONNECTED, live.name))
    assert bindings.store.drop_agent(SLUG, ended.name, 5)
    assert kept(bindings) == {live.execution_id}


@pytest.mark.feature("codex-ended-rows-removed")
@pytest.mark.parametrize("state", [CONNECTED, FAILED])
def test_a_dropped_agent_keeps_a_row_that_is_not_known_to_have_exited(bindings: BindingStore, state: str) -> None:
    agent = listed(bindings, "eng-1")
    add(bindings, row(agent.execution_id, state, agent.name))
    assert bindings.store.drop_agent(SLUG, agent.name, 5)
    assert kept(bindings) == {agent.execution_id}


@pytest.mark.feature("codex-ended-rows-removed")
@pytest.mark.parametrize("error", ["ConnectionError", "InboxContention"])
def test_a_drop_stands_when_its_row_cannot_be_deleted_and_the_tick_deletes_it(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    raised = {"ConnectionError": RedisConnectionError, "InboxContention": InboxContention}[error]
    agent = listed(bindings, "eng-1")
    add(bindings, row(agent.execution_id, EXITED, agent.name))
    with monkeypatch.context() as patched:
        patched.setattr(BindingStore, "_forget", Mock(side_effect=raised("lost")))
        assert bindings.store.drop_agent(SLUG, agent.name, 5)
    assert kept(bindings) == {agent.execution_id}
    reconcile(bindings, 6)
    assert kept(bindings) == set()


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_tick_removes_only_the_rows_of_launches_known_to_have_ended(bindings: BindingStore) -> None:
    now = int(time.time() * 1000)
    agent = listed(bindings, "eng-1")
    add(
        bindings,
        row("exited", EXITED),
        row("failed", FAILED, last_error_class="spawn"),
        row("died-long-ago", FAILED, last_error_class=SERVER_DIED, last_transport_activity=now - DAY_MS - 1),
        row("died-today", FAILED, last_error_class=SERVER_DIED, last_transport_activity=now - DAY_MS + 60_000),
        row("listed", EXITED, agent.name),
        *(row(state, state) for state in (STARTING, CONNECTED, DEGRADED, STOOD_DOWN)),
    )
    unreadable = {"corrupt": "{not json", "newer": json.dumps({"schema_version": 2}), "foreign": "[]"}
    bindings.redis.hset(bindings.store.key(SLUG, RECORDS), mapping=unreadable)
    reconcile(bindings, now)
    assert kept(bindings) == {"died-today", "listed", STARTING, CONNECTED, DEGRADED, STOOD_DOWN, *unreadable}


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_sweep_reads_each_claim_table_once_for_the_whole_batch(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    add(bindings, *(row(f"ended-{index}", EXITED) for index in range(binding.SWEPT_AT_ONCE)))
    claims = {bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING)}
    reads: list[str] = []
    hvals = bindings.redis.hvals

    def counted(name: str) -> Any:
        if name in claims:
            reads.append(name)
        return hvals(name)

    monkeypatch.setattr(bindings.redis, "hvals", counted)
    assert bindings.sweep_ended(SLUG, 1) == binding.SWEPT_AT_ONCE
    assert kept(bindings) == set()
    assert len(reads) <= len(claims)


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_tick_removes_a_small_portion_and_the_next_ones_finish(bindings: BindingStore) -> None:
    portion = 200
    add(bindings, row("running", CONNECTED), *(row(f"exe-{number}", EXITED) for number in range(portion + 50)))
    reconcile(bindings, 1)
    assert len(kept(bindings)) == 51
    reconcile(bindings, 1)
    assert kept(bindings) == {"running"}


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_removed_row_gives_back_the_endpoint_and_publication_it_still_held(bindings: BindingStore) -> None:
    ended = row("exited", EXITED)
    add(bindings, ended)
    endpoints, publishing = (bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING))
    bindings.redis.hset(endpoints, mapping={ended.endpoint_ref: "exited", "unix:///run/other/s": "other"})
    bindings.redis.hset(publishing, mapping={ended.seat: "exited", f"eng-8@{SLUG}": "other"})
    reconcile(bindings, 1)
    assert bindings.redis.hgetall(endpoints) == {"unix:///run/other/s": "other"}
    assert bindings.redis.hgetall(publishing) == {f"eng-8@{SLUG}": "other"}


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_release_after_the_row_is_gone_frees_the_publication(bindings: BindingStore) -> None:
    ended = row("exited", EXITED)
    publishing = bindings.store.key(SLUG, PUBLISHING)
    bindings.redis.hset(publishing, ended.seat, "exited")
    bindings.release(SLUG, ended)
    assert bindings.redis.hgetall(publishing) == {}


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_launch_that_finishes_after_its_row_is_gone_removes_its_home(
    store: RedisStore, server: Server, root: Path, tmp_path: Path
) -> None:
    spec = launches.launch_spec(store, server, tmp_path)
    started = supervisor.launch(store, spec, launches.deps(server, Clock(), root))
    saved = BindingStore(store)
    supervisor.stop(started.process)
    forget(saved, started.record.execution_id)
    assert supervisor.finish(store, SLUG, started, 5000).state == binding.EXITED
    assert not Path(server.spawns[0]["env"]["CODEX_HOME"]).exists()
    assert kept(saved) == set()


@pytest.mark.feature("codex-ended-rows-removed")
def test_a_home_is_reclaimed_when_its_row_goes_meanwhile(
    store: RedisStore, server: Server, root: Path, tmp_path: Path
) -> None:
    spec = launches.launch_spec(store, server, tmp_path)
    started = supervisor.launch(store, spec, launches.deps(server, Clock(), root))
    saved = BindingStore(store)

    def gone(pid: int) -> None:
        forget(saved, started.record.execution_id)

    supervisor.reclaim_homes(store, SLUG, launches.deps(server, Clock(), root, start_identity=gone))
    assert not Path(server.spawns[0]["env"]["CODEX_HOME"]).exists()
    assert kept(saved) == set()
