import copy
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts.swarm import phase_state
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from tests.swarm.test_tick import FakeLedger, FakeRuntime


def doc(phases, tasks=()):
    return {"phases": list(phases), "tasks": list(tasks)}


def phase_pass(inbox, store, slug, data, ledger):
    from scripts.swarm import phases

    found = phases.phase_changes(data)
    return [item if isinstance(item, str) else phases.apply_change(inbox, store, slug, ledger, item) for item in found]


def plan(phase, state="open"):
    return {"id": f"plan-{phase}", "phase": phase, "kind": "plan", "lane": "plan", "state": state}


LIFECYCLE_CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "phase_lifecycle.json").read_text())


@pytest.mark.parametrize("case", LIFECYCLE_CASES)
def test_lifecycle_row(case):
    phase = next(p for p in case["phases"] if p["id"] == case["phase"])
    assert phase_state.lifecycle(phase, doc(case["phases"], case["tasks"])) == case["state"]


def test_a_ledger_without_a_phases_list_holds_nothing():
    old = {"tasks": [{"id": "t", "phase": "p1", "state": "open"}]}
    assert phase_state.lifecycle({"id": "p1", "depends_on": ["p0"]}, old) == "waiting"
    assert phase_state.report(old) == []


@pytest.fixture
def store():
    import fakeredis

    s = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    s.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=0, state="running"))
    return s


def test_a_swarm_with_no_free_slot_but_a_building_task_stays_running(store):
    store.update("sw", max_eng=0)
    ledger = FakeLedger([{"id": "a", "phase": "p1"}])
    ledger.phases = [{"id": "p1"}]
    tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert store.config("sw").state == "running"


def test_only_a_phase_out_of_scope_lists_its_open_tasks_as_held() -> None:
    phases = [{"id": "p1"}, {"id": "p2", "depends_on": ["p1"]}, {"id": "p3", "out_of_scope": True}]
    tasks = [
        {"id": "a", "phase": "p1", "state": "open"},
        {"id": "b", "phase": "p2", "state": "open"},
        {"id": "c", "phase": "p3", "state": "done"},
        {"id": "d", "phase": "p3", "state": "open", "out_of_scope": True},
        {"id": "e", "phase": "p3", "state": "open"},
    ]
    assert phase_state.report(doc(phases, tasks)) == [
        ("p1", "building", []),
        ("p2", "waiting", []),
        ("p3", "out_of_scope", ["e"]),
    ]


class CountedRows(list[dict[str, object]]):
    def __init__(self, rows: list[dict[str, object]], counts: dict[str, int], name: str) -> None:
        super().__init__(rows)
        self.counts, self.name = counts, name

    def __iter__(self) -> Iterator[dict[str, object]]:
        self.counts[self.name] += 1
        return super().__iter__()


def counted_status_doc(count: int) -> tuple[dict[str, object], dict[str, int]]:
    counts = {"phases": 0, "tasks": 0}
    phases = [{"id": f"p{i}", "planning": "auto"} for i in range(count)]
    phases += [{"id": f"w{i}", "depends_on": [f"p{i}"]} for i in range(count)]
    tasks = [plan(f"p{i}") for i in range(count)]
    return {"phases": CountedRows(phases, counts, "phases"), "tasks": CountedRows(tasks, counts, "tasks")}, counts


@pytest.mark.feature("swarm-phase-status-linear")
def test_status_scans_phases_and_tasks_a_fixed_number_of_times_whatever_the_phase_count() -> None:
    small, small_counts = counted_status_doc(3)
    large, large_counts = counted_status_doc(30)

    phase_state.status(small)
    phase_state.status(large)

    assert large_counts == small_counts
    assert large_counts["tasks"] == 0


@pytest.mark.feature("swarm-phase-status-linear")
def test_status_reports_each_phase_s_lifecycle_and_label_exactly() -> None:
    phases = [
        {"id": "gone-scope", "out_of_scope": True, "done": True},
        {"id": "finished", "title": "Finished", "done": True},
        {"id": "blocked", "depends_on": ["gone", "finished", "open-dep", "gone"], "planning": "auto"},
        {"id": "open-dep", "title": "Open dependency"},
        {"id": "untitled", "title": ""},
        {"id": "waits-untitled", "depends_on": ["untitled"]},
        {"id": "manual"},
        {"id": "automatic", "planning": "auto"},
        {"id": "reviewing", "planning": "auto", "review": {"state": "pending"}},
        {"id": "twice"},
        {"id": "twice", "done": True},
    ]
    data = doc(phases, [{"id": "loose"}, plan("automatic"), plan("reviewing", state="done")])
    before = copy.deepcopy(data)

    found = phase_state.status(data)

    expected = {p["id"]: {"state": phase_state.lifecycle(p, data), "label": phase_state.label(p, data)} for p in phases}
    assert found == expected
    assert found["blocked"] == {"state": "waiting", "label": "Waits for phase gone, Open dependency, gone"}
    assert found["waits-untitled"] == {"state": "waiting", "label": "Waits for phase untitled"}
    assert [found[key]["state"] for key in ("gone-scope", "finished", "manual", "automatic", "reviewing", "twice")] == [
        "out_of_scope",
        "done",
        "building",
        "building",
        "building",
        "done",
    ]
    assert list(found) == list(dict.fromkeys(p["id"] for p in phases))
    assert data == before
    assert phase_state.status({}) == {}
    assert phase_state.status({"tasks": []}) == {}
    assert phase_state.status({"phases": [{"id": "m"}, {"id": "w", "depends_on": ["m"], "planning": "auto"}]}) == {
        "m": {"state": "building", "label": phase_state.LABELS["building"]},
        "w": {"state": "waiting", "label": "Waits for phase m"},
    }


def test_phase_pass_reads_each_phase_s_tasks_and_states_from_the_pass_document(store):

    class Inbox:
        sent = []

        def send(self, sender, to, text, fyi=False):
            self.sent.append(text)

    class Ledger:
        ticked = []

        def set_phase(self, slug, phase_id, done, status):
            self.ticked.append((phase_id, done))

        def hierarchy(self, slug):
            raise AssertionError("the phase pass projects the pass document")

    data = doc(
        [
            {"id": "p1", "title": "Build", "plan": "plans/a"},
            {"id": "p2", "title": "Ship", "done": True, "plan": "plans/a"},
            {"id": "p3", "title": "Lone"},
            {"id": "p9", "title": "Added after the read"},
        ],
        [
            {"id": "t1", "slice": "slices/s1", "state": "done"},
            {"id": "t2", "phase": "p1", "state": "done"},
            {"id": "t5", "phase": "p1", "state": "open", "out_of_scope": True},
            {"id": "t3", "phase": "p2", "state": "open"},
            {"id": "t8", "phase": "p2"},
            {"id": "t4", "state": "open"},
            {"id": "t6", "phase": "p3", "done": True},
            {"id": "t7", "phase": "missing", "state": "open"},
        ],
    )
    data["plans"] = [{"id": "a"}]
    data["slices"] = [{"id": "s1", "phase": "phases/p1"}]
    assert phase_pass(Inbox(), store, "sw", data, Ledger()) == [
        "phase p1 ticked",
        "phase p2 reopened",
        "phase p3 ticked",
    ]
    assert Ledger.ticked == [("p1", True), ("p2", False), ("p3", True)]
    assert Inbox.sent[0].endswith("all 2 tasks closed.") and Inbox.sent[1].endswith("reopened for t3, t8.")


def test_the_ledger_client_reads_the_hierarchy_resource(monkeypatch):
    from scripts.swarm import ledger_client

    read = []
    monkeypatch.setattr(
        ledger_client.LedgerClient,
        "_resource",
        lambda self, slug, path, collection=False: read.append((path, collection)) or [],
    )
    assert ledger_client.LedgerClient().hierarchy("sw") == [] and read == [("hierarchy", True)]
