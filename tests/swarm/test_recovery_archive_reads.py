"""The recovery after a tick pass and a controller's takeover look executions up by id and never load the archive."""

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import fencing, lease
from scripts.swarm_v2 import deployed
from scripts.swarm_v2.auth_context import LaunchAuthority, LaunchKey
from tests import sv2_kub05_cases as cases
from tests.swarm.test_managed_index import archive_reads
from tests.test_swarm_v2_controller import Pods, agent, managed, observed
from tests.test_swarm_v2_controller import fixture as fixture
from tests.test_swarm_v2_kubernetes_failures import _Cleaning, _Grants, _Ledger, _unschedulable
from tests.test_swarm_v2_kubernetes_failures import world as world

pytestmark = pytest.mark.unit


@pytest.mark.feature("recovery-reads-no-archive")
@pytest.mark.parametrize("migrated", [True, False])
def test_a_recovery_pass_that_completes_and_cancels_reads_no_archive(
    world: Any, monkeypatch: pytest.MonkeyPatch, migrated: bool
) -> None:
    stuck = world.launch(world.live, world.fx["first"], seat="eng-2")
    if migrated:
        fencing.migrate_records(world.store, cases.SLUG, writers_upgraded=True)
    world.show(world.old, "clean_exit", world.fx["first"]["node"])
    done = world.api.objects[f"swarm-{world.old.execution_id}"]
    done["status"]["containerStatuses"][0]["state"]["terminated"]["message"] = json.dumps(
        {
            "schema_version": 1,
            "execution_id": world.old.execution_id,
            "generation": world.old.generation,
            "transcript_end": 0,
        }
    )
    _unschedulable(world, stuck)
    recover = deployed.recovery_pass(
        cast(Any, SimpleNamespace(controller=world.live, grants=_Grants(), runtime=SimpleNamespace(relaunch=None))),
        cast(Any, SimpleNamespace(image_tag="dev")),
        cast(Any, _Cleaning(world)),
        _Ledger(),
    )
    assert recover.ending is not None
    recover.ending.window_ms = 1
    reads = archive_reads(monkeypatch)

    recover()
    world.clock[0] += 1
    recover()

    assert world.store.execution(cases.SLUG, stuck.execution_id).state == "ended"
    assert world.api.objects.keys().isdisjoint({f"swarm-{world.old.execution_id}", f"swarm-{stuck.execution_id}"})
    assert reads == []


@pytest.mark.feature("recovery-reads-no-archive")
def test_a_takeover_keeps_an_archived_executions_pod_and_reads_no_archive(
    fixture: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, (first, _), transport, clock, grant = fixture
    assert first.acquire()
    prior = first.admit(agent(store))
    first.admit(agent(store), prior.execution_id)
    assert first.release()
    store.drop_agent("fixture", prior.name)
    assert store.execution_registry.archive("fixture") == 1
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    pods = Pods([managed("eng-1", prior.execution_id, uid="uid-prior"), managed("eng-2", "exe-stray", uid="uid-stray")])
    clock[0] += lease.ttl_ms()
    restarted = observed(store, transport, grant, pods)
    reads = archive_reads(monkeypatch)

    assert restarted.acquire()

    assert reads == []
    assert pods.deleted == [("eng-2", "uid-stray")]
    counts = restarted.controller_orphans_by_class()
    assert (counts["superseded"], counts["managed_orphan"]) == (1, 1)


@pytest.mark.feature("recovery-reads-no-archive")
def test_a_journal_a_registration_and_an_operation_are_read_without_the_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.sv2_ctl02_cases import build

    store, authority, _, _, start = build(monkeypatch)
    execution, token = start()
    authority.admit(token, 100)
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    reads = archive_reads(monkeypatch)

    assert [row["event"] for row in authority.journal("task")] == ["admitted"]
    assert authority.journal("other") == []
    grants = LaunchAuthority(store, LaunchKey("fixture-key", b"x" * 32), "controller", "claims")
    registration = grants.registration("fixture", execution.execution_id)
    assert registration is not None and registration.generation == execution.generation
    assert grants.registration("fixture", "exe-none") is None
    assert store.operation_journal.records("fixture") == []
    assert store.operation_journal.get("fixture", "op-none") is None
    assert reads == []


@pytest.mark.feature("recovery-reads-no-archive")
@pytest.mark.parametrize("migrated", [True, False])
def test_several_executions_cost_one_whole_read_at_most_before_the_swarm_is_migrated(
    monkeypatch: pytest.MonkeyPatch, migrated: bool
) -> None:
    from tests.sv2_ctl02_cases import build

    store, _, _, _, start = build(monkeypatch)
    first, _ = start()
    second, _ = start(previous=first.execution_id)
    store.drop_agent("fixture", first.name)
    registry = store.execution_registry
    assert registry.archive("fixture") == 1
    if migrated:
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    whole: list[str] = []
    records = registry.records
    monkeypatch.setattr(registry, "records", lambda slug: whole.append(slug) or records(slug))

    found = registry.found("fixture", {first.execution_id, second.execution_id, "exe-none"})

    assert {key: agent.name for key, agent in found.items()} == {
        first.execution_id: first.name,
        second.execution_id: second.name,
    }
    assert registry.found("fixture", set()) == {}
    assert whole == ([] if migrated else ["fixture"])
