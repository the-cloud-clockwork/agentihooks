import json
from dataclasses import asdict

import pytest

from scripts.swarm import expert_lineage
from scripts.swarm.store import RedisStore
from tests.swarm.expert_fixture import EXPERT, MASTER, started, store, stored

pytestmark = pytest.mark.unit
_fixtures = (store,)
FUTURE = {"placement": ["workstation", {"enabled": True}], "optional": None}


def newer_row(store: RedisStore) -> expert_lineage.Lineage:
    lineage = started(store)
    row = {**asdict(lineage), "future": FUTURE}
    store.redis.hset(store.key("sw", expert_lineage.LINEAGES), lineage.id, json.dumps(row))
    return lineage


@pytest.mark.parametrize("reader", ["get", "running", "every"])
@pytest.mark.feature("expert-mission-and-lineage")
def test_newer_rows_are_read_by_known_fields(store: RedisStore, reader: str) -> None:
    lineage = newer_row(store)
    if reader == "get":
        assert expert_lineage.get(store, "sw", lineage.id) == lineage
    elif reader == "running":
        assert expert_lineage.running(store, "sw") == [lineage]
    else:
        assert expert_lineage.every(store, "sw") == [lineage]
    assert json.loads(stored(store, expert_lineage.LINEAGES)[lineage.id])["future"] == FUTURE


@pytest.mark.parametrize("operation", ["mark_workstation", "stop", "complete"])
@pytest.mark.feature("expert-mission-and-lineage")
def test_newer_fields_survive_lineage_updates(store: RedisStore, operation: str) -> None:
    lineage = newer_row(store)
    if operation == "mark_workstation":
        changed = expert_lineage.mark_workstation(store, "sw", lineage.id)
        assert changed.workstation is True
    elif operation == "stop":
        changed = expert_lineage.stop(store, "sw", lineage.id, MASTER, "superseded", 2_000)
        assert changed.state == expert_lineage.STOPPED
    else:
        changed = expert_lineage.complete(store, "sw", lineage.id, EXPERT, "mission proven", 2_000)
        assert changed.state == expert_lineage.COMPLETE
        assert expert_lineage.proof(store, "sw", lineage.id) == "mission proven"
    row = json.loads(stored(store, expert_lineage.LINEAGES)[lineage.id])
    assert row == {**asdict(changed), "future": FUTURE}
    assert expert_lineage.get(store, "sw", lineage.id) == changed
    if operation != "mark_workstation":
        assert expert_lineage.running(store, "sw") == []


@pytest.mark.feature("expert-mission-and-lineage")
def test_failed_launch_reads_newer_rows_without_changing_them(store: RedisStore) -> None:
    lineage = newer_row(store)
    before = stored(store, expert_lineage.LINEAGES)
    expert_lineage.launch_failed(store, "sw", lineage.id, EXPERT, "no room", 2_000)
    assert expert_lineage.launch_failures(store, "sw") == {
        lineage.id: {"at": 2_000, "agent": EXPERT, "reason": "no room"}
    }
    assert stored(store, expert_lineage.LINEAGES) == before


@pytest.mark.feature("expert-mission-and-lineage")
def test_new_lineages_omit_fields_that_still_have_their_default(store: RedisStore) -> None:
    lineage = started(store)
    row = json.loads(stored(store, expert_lineage.LINEAGES)[lineage.id])
    assert row == {
        "id": lineage.id,
        "seat": lineage.seat,
        "mission": lineage.mission,
        "title": lineage.title,
        "source": lineage.source,
        "effort": lineage.effort,
        "state": lineage.state,
        "started_by": lineage.started_by,
        "started_at": lineage.started_at,
    }
    assert expert_lineage.get(store, "sw", lineage.id) == lineage


@pytest.mark.feature("expert-mission-and-lineage")
def test_missing_required_fields_are_refused_by_name(store: RedisStore) -> None:
    lineage = newer_row(store)
    row = json.loads(stored(store, expert_lineage.LINEAGES)[lineage.id])
    del row["mission"]
    store.redis.hset(store.key("sw", expert_lineage.LINEAGES), lineage.id, json.dumps(row))
    with pytest.raises(TypeError, match="mission"):
        expert_lineage.get(store, "sw", lineage.id)
