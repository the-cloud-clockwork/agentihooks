"""A Codex connection record ends with its server, also when the machine went away without a goodbye."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.codex_session import supervisor
from scripts.codex_session.binding import CONNECTED, ENDPOINTS, EXITED, PUBLISHING, STARTING, BindingStore
from scripts.hive import hive_state, registry
from scripts.swarm.store import RedisStore
from tests.codex_session import test_supervisor as launches
from tests.codex_session.fakes import Clock, Server
from tests.codex_session.test_ended_rows import DAY_MS, SLUG, add, kept, listed, reconcile, row
from tests.codex_session.test_ended_rows import bindings as bindings
from tests.codex_session.test_supervisor import root as root
from tests.codex_session.test_supervisor import server as server
from tests.codex_session.test_supervisor import store as store

pytestmark = pytest.mark.unit
NOW = 1_798_900_000_000
OLD = NOW - DAY_MS - 1


def live(bindings: BindingStore, *members: str) -> None:
    hive_state.indexed(bindings.redis, "hive-a", True)
    registry.beat(bindings.redis, "hive-a", {"heartbeat_at": NOW, "beat_at": NOW})
    for member in members:
        registry.join(bindings.redis, "hive-a", member, NOW)


@pytest.mark.feature("codex-count-living-servers")
def test_a_tick_ends_the_records_of_machines_in_no_live_hive(bindings: BindingStore) -> None:
    agent = listed(bindings, "eng-1")
    live(bindings, "pod-live")
    gone = row("gone", CONNECTED, host_id="pod-gone", last_transport_activity=OLD)
    add(
        bindings,
        gone,
        row("never-connected", STARTING, host_id="pod-gone"),
        row("quiet-but-live", CONNECTED, host_id="pod-live", last_transport_activity=OLD),
        row("just-gone", CONNECTED, host_id="pod-gone", last_transport_activity=NOW - DAY_MS),
        row("unnamed", CONNECTED, last_transport_activity=OLD),
        row("listed", CONNECTED, agent.name, host_id="pod-gone", last_transport_activity=OLD),
    )
    endpoints, publishing = (bindings.store.key(SLUG, part) for part in (ENDPOINTS, PUBLISHING))
    bindings.redis.hset(endpoints, gone.endpoint_ref, "gone")
    bindings.redis.hset(publishing, gone.seat, "gone")

    reconcile(bindings, NOW)

    assert kept(bindings) == {"quiet-but-live", "just-gone", "unnamed", "listed"}
    assert bindings.redis.hgetall(endpoints) == {}
    assert bindings.redis.hgetall(publishing) == {}


@pytest.mark.feature("codex-count-living-servers")
def test_a_tick_ends_no_record_while_no_hive_is_live(bindings: BindingStore) -> None:
    add(bindings, row("gone", CONNECTED, host_id="pod-gone", last_transport_activity=OLD))
    reconcile(bindings, NOW)
    assert kept(bindings) == {"gone"}


@pytest.mark.feature("codex-count-living-servers")
def test_a_launch_ends_a_dead_record_whose_runtime_folder_is_gone(
    store: RedisStore, server: Server, root: Path, tmp_path: Path
) -> None:
    import shutil

    spec = launches.launch_spec(store, server, tmp_path)
    started = supervisor.launch(store, spec, launches.deps(server, Clock(), root))
    saved, execution = BindingStore(store), started.record.execution_id
    directory: Any = supervisor.execution_directory(started.record)
    shutil.rmtree(directory)

    supervisor.reclaim_homes(store, SLUG, launches.deps(server, Clock(), root, start_identity=lambda pid: 1))
    ended = saved.get(SLUG, execution)
    assert ended is not None
    assert ended.state == EXITED
    assert not store.redis.hget(store.key(SLUG, ENDPOINTS), started.record.endpoint_ref)

    saved.put(SLUG, replace(ended, last_error_class="seen"))
    supervisor.reclaim_homes(store, SLUG, launches.deps(server, Clock(), root, start_identity=lambda pid: 1))
    assert saved.get(SLUG, execution) == replace(ended, last_error_class="seen")


@pytest.mark.feature("codex-count-living-servers")
def test_a_launch_keeps_the_record_of_a_running_server_whose_folder_is_gone(
    store: RedisStore, server: Server, root: Path, tmp_path: Path
) -> None:
    import shutil

    spec = launches.launch_spec(store, server, tmp_path)
    started = supervisor.launch(store, spec, launches.deps(server, Clock(), root))
    saved, execution = BindingStore(store), started.record.execution_id
    before = saved.get(SLUG, execution)
    directory: Any = supervisor.execution_directory(started.record)
    shutil.rmtree(directory)

    supervisor.reclaim_homes(store, SLUG, launches.deps(server, Clock(), root))
    assert saved.get(SLUG, execution) == before


@pytest.mark.feature("codex-count-living-servers")
def test_a_busy_claim_leaves_a_gone_machine_to_the_next_tick(
    bindings: BindingStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.inbox.receipts import InboxContention

    live(bindings, "pod-live")
    gone = row("gone", CONNECTED, host_id="pod-gone", last_transport_activity=OLD)
    add(bindings, gone)
    bindings.redis.hset(bindings.store.key(SLUG, ENDPOINTS), gone.endpoint_ref, "gone")

    def busy(self: BindingStore, slug: str, record: object) -> None:
        raise InboxContention("busy")

    with monkeypatch.context() as patched:
        patched.setattr(BindingStore, "release", busy)
        reconcile(bindings, NOW)
    assert kept(bindings) == {"gone"}
    reconcile(bindings, NOW)
    assert kept(bindings) == set()
