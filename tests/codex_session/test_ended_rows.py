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


@pytest.fixture(params=["redis", "records"])
def bindings(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[BindingStore]:
    import fakeredis

    def made(client: Any) -> BindingStore:
        saved = RedisStore(client)
        saved.create(SwarmConfig(SLUG, "agentihooks", 1, 0))
        return BindingStore(saved)

    if request.param == "redis":
        yield made(fakeredis.FakeRedis(decode_responses=True))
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
