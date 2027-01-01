import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import agent_hives, join_report
from scripts.hub import slots
from scripts.swarm import fencing, fresh_proof, ready
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble
from tests.swarm.test_fresh_proof import Ledger

pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-fresh-receipts-through-hub")]


class Rig:
    def __init__(self) -> None:
        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig("rig", "/repo", 1, 1))
        name = self.store.next_name("rig", "eng", 2000)
        agent = AgentRecord(name, "eng", "eng", seat="eng-1@rig", state="running", started_at=2000, hive="m1")
        self.agent = self.store.start_execution("rig", agent)
        agent_hives.place(self.store, "rig", name, "m1")
        join_report.start(self.store.redis, "rig", self.agent, "session", {}, {}, 2000)
        self.entry = {"slug": "rig", "task": "t1", "check": "fresh-receipt-rule", "pr_url": "landing"}
        self.receipt = {
            **self.entry,
            "repo": "O/r",
            "revision": "a" * 40,
            "published_ms": 1000,
            "session": "session",
            "started_ms": 2001,
            "passed": True,
            "at": 2010,
        }
        self.store.redis.hset(fresh_proof.PENDING, "rig/t1", json.dumps(self.entry))
        self.bus: Any = open_bus(BusConfig())

    def ask(self, **changes: Any) -> dict[str, Any]:
        request = {"op": "fresh_receipt", "hive": "m1", "agent": self.agent.name, "receipt": self.receipt, **changes}
        admitter: Any = SimpleNamespace(store=self.store)
        return json.loads(slots.handle(self.bus, "slots.rig.m1", json.dumps(request).encode(), lambda: 3000, admitter))


@pytest.fixture
def rig() -> Any:
    value = Rig()
    yield value
    value.bus.close()


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_a_live_hive_session_stores_one_answer_and_the_task_closes(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import linked_issues

    monkeypatch.setattr(linked_issues, "settle", lambda *args: [])
    from scripts.inbox.record_layout import head_of

    assert rig.ask() == {"ok": True, "result": True}
    records = rig.store.redis.server.records()
    stored = records.get(head_of(fresh_proof.RECEIPTS))
    assert stored.value
    assert rig.ask() == {"ok": True, "result": True}
    assert records.get(head_of(fresh_proof.RECEIPTS)).revision == stored.revision
    assert json.loads(rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")) == rig.receipt
    assert not rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")
    ledger = Ledger()
    run: Any = SimpleNamespace(store=rig.store, slug="rig", ledger=ledger, proof_ends=None)
    task = {
        "id": "t1",
        "state": "open",
        "change": "fix",
        "fresh_check": rig.entry["check"],
        "pr_url": "landing",
        "awaiting": "fresh",
    }
    assert ready._close_fresh(run, {"t1": task}, task, set())
    assert ledger.writes[0][1]["state"] == "done"


@pytest.mark.parametrize(
    "part,value",
    [
        ("session", "other"),
        ("started_ms", 1000),
        ("started_ms", 4000),
        ("passed", "false"),
        ("revision", ""),
        ("repo", ""),
    ],
)
@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_a_bad_session_or_build_writes_nothing(rig: Rig, part: str, value: Any) -> None:
    assert not rig.ask(receipt={**rig.receipt, part: value})["ok"]
    assert not rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")


@pytest.mark.parametrize("change", ["ended", "generation", "placement", "replaced", "hive", "unknown"])
@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_only_the_current_live_session_of_the_sending_hive_is_admitted(rig: Rig, change: str) -> None:
    changes: dict[str, Any] = {}
    if change == "ended":
        join_report.end(rig.store.redis, "m1", rig.agent.execution_id, "session", "done", "ended", 2010)
    elif change == "generation":
        report = join_report.read(rig.store.redis, rig.agent)
        report["generation"] += 1
        rig.store.redis.hset(join_report.key("m1"), rig.agent.execution_id, json.dumps(report))
    elif change == "placement":
        agent_hives.place(rig.store, "rig", rig.agent.name, "m2")
    elif change == "replaced":
        rig.store.execution_registry.update("rig", replace(rig.agent, state="finished"))
    elif change == "hive":
        changes["hive"] = "m2"
    else:
        changes["agent"] = "unknown"
    assert not rig.ask(**changes)["ok"]
    assert not rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_rewriting_another_hives_execution_does_not_change_its_placement(rig: Rig) -> None:
    agent_hives.place(rig.store, "rig", rig.agent.name, "m2")
    fencing.write(rig.store, "rig", lambda doc: doc["executions"][rig.agent.execution_id].update(hive="m1"))
    assert not rig.ask()["ok"]


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_an_old_answer_cannot_remove_a_new_pending_landing(rig: Rig) -> None:
    newer = {**rig.entry, "pr_url": "new-landing"}
    rig.store.redis.hset(fresh_proof.PENDING, "rig/t1", json.dumps(newer))
    assert not rig.ask()["ok"]
    assert json.loads(rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")) == newer


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_cannot_tell_is_kept_and_never_replaces_a_pass(rig: Rig) -> None:
    uncertain = {**rig.receipt, "passed": False, "cannot_tell": "not on this machine"}
    assert rig.ask(receipt=uncertain) == {"ok": True, "result": True}
    assert json.loads(rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")) == uncertain
    assert rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")
    assert rig.ask()["ok"]
    assert rig.ask(receipt=uncertain) == {"ok": True, "result": False}
    assert json.loads(rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")) == rig.receipt


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_an_answer_for_another_check_is_refused(rig: Rig) -> None:
    assert not rig.ask(receipt={**rig.receipt, "check": "other"})["ok"]
    assert not rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_a_join_report_written_late_keeps_the_original_session_start(rig: Rig) -> None:
    report = join_report.read(rig.store.redis, rig.agent)
    report["started_at"] = 2500
    rig.store.redis.hset(join_report.key("m1"), rig.agent.execution_id, json.dumps(report))
    assert rig.ask() == {"ok": True, "result": True}
