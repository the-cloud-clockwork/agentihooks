"""A request of a worker, a controller's figures, a retirement and the Langfuse summary never load the whole archive."""

import json
from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Any, cast

import pytest

from scripts.swarm import fencing
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick.adapters.records_redis import RedisRecords
from tests.swarm.test_managed_index import archive_reads, history, started
from tests.swarm.test_managed_index import store as store

pytestmark = pytest.mark.unit


@pytest.mark.feature("requests-read-no-archive")
@pytest.mark.parametrize("migrated", [True, False])
def test_a_workers_requests_and_the_controllers_figures_read_no_archive(
    monkeypatch: pytest.MonkeyPatch, migrated: bool
) -> None:
    from tests.sv2_ctl02_cases import build

    store, authority, controller, _, start = build(monkeypatch)
    old, _ = start()
    store.drop_agent("fixture", old.name)
    agent, token = start("eng-2@fixture")
    assert store.execution_registry.archive("fixture") == 1
    if migrated:
        fencing.migrate_records(store, "fixture", writers_upgraded=True)
    whole: list[str] = []
    hydrate = fencing.hydrate_archive

    def noted(store: Any, doc: dict[str, Any]) -> None:
        whole.append("document")
        hydrate(store, doc)

    monkeypatch.setattr(fencing, "hydrate_archive", noted)
    reads = archive_reads(monkeypatch)

    claim = authority.admit(token, 100)
    assert authority.current("task") == claim
    assert authority.scoped(token).execution_id == agent.execution_id
    assert [intent["execution_id"] for intent in controller.intents()] == [agent.execution_id]
    assert controller.controller_leader_changes_total() == 1
    assert set(controller.controller_orphans_by_class().values()) == {0}
    assert reads == [] and whole == []


@pytest.mark.feature("requests-read-no-archive")
def test_a_launch_grant_is_checked_without_the_archive(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.swarm import test_launch_grant as grants

    grant_store, _, authority = grants.world()
    old = grants.admit(grant_store, "eng-9@fixture")
    grant_store.drop_agent("fixture", old.name)
    execution = grants.admit(grant_store, grants.FIXTURE["seat"])
    token = grants.issue(authority, execution)
    assert grant_store.execution_registry.archive("fixture") == 1
    fencing.migrate_records(grant_store, "fixture", writers_upgraded=True)
    registered = authority.register("fixture", token, grants.body(execution))
    reads = archive_reads(monkeypatch)
    assert authority.verify("fixture", token).execution_id == execution.execution_id
    assert authority.bound("fixture", token) == registered
    assert reads == []


def retired_again(store: RedisStore, agent: AgentRecord, **changes: Any) -> dict[str, Any]:
    """The history row of an agent that is retired once more, after its execution went to the archive."""
    row, redis = {**asdict(agent), **changes}, cast(Any, store.redis)
    redis.hset(store.key("fixture", "agents"), agent.name, json.dumps(row))
    assert store.drop_agent("fixture", agent.name)
    return json.loads(redis.lrange(store.key("fixture", "history"), -1, -1)[0])


@pytest.mark.feature("requests-read-no-archive")
def test_retiring_an_agent_whose_execution_is_archived_reads_its_row_alone(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = history(store)
    assert store.execution_registry.archive("fixture") == 2
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    reads = archive_reads(monkeypatch)
    assert retired_again(store, first)["execution_id"] == first.execution_id
    assert reads == []
    assert fencing.archived_lives(store, "fixture", second.name, second.started_at) == [
        fencing.read(store, "fixture")["archive"][second.execution_id]
    ]
    assert fencing.archived_lives(store, "fixture", third.name, third.started_at) == []


@pytest.mark.feature("requests-read-no-archive")
def test_an_older_life_of_a_name_and_a_swarm_without_the_index_still_find_their_row(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _, _ = history(store)
    assert store.execution_registry.archive("fixture") == 2
    assert [row["execution_id"] for row in fencing.archived_lives(store, "fixture", first.name, first.started_at)] == [
        first.execution_id
    ]
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    port = RedisRecords(store.redis)
    reads = archive_reads(monkeypatch)
    assert fencing.archived_lives(store, "fixture", first.name, first.started_at + 1) == [] and len(reads) == 1
    store.redis.delete(port.key("fixture", fencing.ARCHIVED_NAMES))
    found = fencing.archived_lives(store, "fixture", first.name, first.started_at)
    assert [row["execution_id"] for row in found] == [first.execution_id] and len(reads) == 2


@pytest.mark.feature("requests-read-no-archive")
@pytest.mark.parametrize("newest_first", [False, True])
def test_of_two_archived_executions_that_began_together_the_history_names_the_newest(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, newest_first: bool
) -> None:
    first = started(store, "eng-1@fixture")
    second = store.start_execution("fixture", replace(first, execution_id="", generation=0), first.execution_id)
    store.drop_agent("fixture", second.name)
    started(store, "eng-1@fixture", second.execution_id)
    assert store.execution_registry.archive("fixture") == 2
    sections = fencing.WholeDocumentRecords.sections

    def ordered(self: fencing.WholeDocumentRecords, slug: str, names: Sequence[str]) -> dict[str, Any]:
        def generation(held: tuple[str, Any]) -> int:
            return held[1].value["generation"]

        found = sections(self, slug, names)
        if fencing.ARCHIVE in found:
            rows = sorted(found[fencing.ARCHIVE].items(), key=generation, reverse=newest_first)
            found[fencing.ARCHIVE] = dict(rows)
        return found

    monkeypatch.setattr(fencing.WholeDocumentRecords, "sections", ordered)
    assert retired_again(store, first)["execution_id"] == second.execution_id


@pytest.mark.feature("requests-read-no-archive")
def test_the_newest_record_of_a_name_comes_from_the_live_rows_or_the_index(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, third = history(store)
    registry = store.execution_registry
    assert registry.archive("fixture") == 2
    names = [first.name, second.name, third.name, "nobody", ""]
    whole = {agent.name: agent for agent in registry.records("fixture")}
    assert {agent.name: agent for agent in registry.newest("fixture", names)} == whole
    fencing.migrate_records(store, "fixture", writers_upgraded=True)
    reads = archive_reads(monkeypatch)
    found = {agent.name: agent for agent in registry.newest("fixture", names)}
    assert found == whole and found.keys() == {first.name, second.name, third.name}
    store.redis.delete(RedisRecords(store.redis).key("fixture", fencing.ARCHIVED_NAMES))
    assert registry.newest("fixture", [""]) == []
    assert reads == []
