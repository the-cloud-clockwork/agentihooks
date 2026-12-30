import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError

import pytest

from scripts.swarm import metrics_outbox, metrics_swarm
from scripts.swarm.host_budget import HostSample
from scripts.swarm.metrics_outbox import Outbox, Settings
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.helpers import store_seed

pytestmark = pytest.mark.unit
SLUG = "scratch"
NOW = 1_800_000_000_000
TASK = {
    "id": "t",
    "state": "pr",
    "lane": "eng",
    "phase": "p",
    "plan_url": "plan",
    "plan_slice": "slice",
    "pr_url": "https://github.com/org/repo/pull/1",
}
DONE = {**TASK, "state": "done"}
AGENT = asdict(
    AgentRecord(
        "worker",
        "eng",
        "t",
        harness="codex",
        account="a",
        model="m",
        effort="high",
        started_at=NOW,
        execution_id="life",
    )
)


def doc(events=()):
    return {"tasks": [TASK], "_meta": {"events": list(events)}}


def delivered(events=()):
    return {"tasks": [DONE], "_meta": {"events": list(events)}}


def event(kind, at, by="worker"):
    return {"kind": kind, "target": "tasks/t", "at": at, "by": by}


def assert_node(row):
    assert {key: row[key] for key in ("ledger", "plan", "phase", "slice", "task")} == {
        "ledger": SLUG,
        "plan": "plan",
        "phase": "p",
        "slice": "slice",
        "task": "t",
    }


class Counted(dict[str, object]):
    reads = 0

    def __getitem__(self, key: str) -> object:
        Counted.reads += 1
        return super().__getitem__(key)

    def get(self, key: str, default: object = None) -> object:
        Counted.reads += 1
        return super().get(key, default)


def test_row_builders_read_each_history_record_a_bounded_number_of_times(monkeypatch: pytest.MonkeyPatch) -> None:
    size = 1000
    tasks = [Counted({**TASK, "id": f"t{i}"}) for i in range(size)]
    agents = [
        Counted(
            {**AGENT, "name": f"worker-{i}", "task": f"t{i}", "started_at": NOW + i, "ended_at": NOW + i + 1}
            | {"reason": "done"}
        )
        for i in range(size)
    ]
    launches = [
        {"state": "failed", "agent": f"worker-{i}", "task": f"t{i}", "at": NOW + i, "error": "e"} for i in range(size)
    ]
    handoffs = [
        {"task": f"t{i}", "at": NOW + i, "predecessor": f"worker-{i}", "id": f"h{i}", "reason": "r"}
        for i in range(size)
    ]
    claims = [
        {"kind": "task claimed", "target": f"tasks/t{i}", "at": NOW + i, "by": f"worker-{i}"} for i in range(size)
    ]
    ledger = {"tasks": tasks, "_meta": {"events": claims}}
    monkeypatch.setattr(Counted, "reads", 0)
    spawned = metrics_swarm.agent_rows(SLUG, ledger, agents)
    failed = metrics_swarm.launch_rows(SLUG, ledger, launches, agents)
    handed = metrics_swarm.signal_rows(SLUG, ledger, agents, handoffs, [])
    assert Counted.reads < 200 * size
    assert (len(spawned), len(failed), len(handed)) == (3 * size, size, size)
    assert [(row["task"], row["agent"]) for row in handed[:2]] == [("t0", "worker-0"), ("t1", "worker-1")]
    assert [(row["task"], row["agent"]) for row in failed[-1:]] == [(f"t{size - 1}", f"worker-{size - 1}")]


def test_full_task_lifecycle_keeps_identity_and_actual_merge_time():
    events = [event("task claimed", NOW), event("task pr", NOW + 1_000)]
    agent = {**AGENT, "ended_at": NOW + 5_000, "reason": "finished"}
    agents = metrics_swarm.agent_rows(SLUG, doc(events), [agent])
    pulls = {TASK["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW + 4_000)}
    delivery = metrics_swarm.delivery_rows(SLUG, delivered(events), [agent], pulls)
    assert [row["kind"] for row in agents] == ["spawn", "retire", "claim"]
    assert [row["kind"] for row in delivery] == ["pull_request_opened", "merge"]
    assert delivery[-1]["claim_to_merge_seconds"] == 4.0
    assert delivery[-1]["ts_ms"] == NOW + 4_000
    for row in [*agents, *delivery]:
        assert_node(row)
        assert {
            key: row[key] for key in ("agent", "lane", "harness", "account", "model", "effort", "execution_id")
        } == {
            "agent": "worker",
            "lane": "eng",
            "harness": "codex",
            "account": "a",
            "model": "m",
            "effort": "high",
            "execution_id": "life",
        }
    assert len({row["event_id"] for row in [*agents, *delivery]}) == 5
    assert metrics_swarm.agent_rows(SLUG, doc(events), [agent]) == agents


def test_split_pull_requests_keep_their_own_merge_and_parking_events():
    first, second = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    events = [
        event("task claimed", NOW),
        {**event("task pr", NOW + 1_000), "pr_url": first, "branch": "first"},
        event("task parked", NOW + 2_000),
        event("task unparked", NOW + 3_000),
        {**event("task pr", NOW + 6_000), "pr_url": second, "branch": "second"},
    ]
    state = {"tasks": [{**DONE, "pr_url": second, "split_pulls": [first, second]}], "_meta": {"events": events}}
    pulls = {
        first: SimpleNamespace(state="MERGED", merged_at=NOW + 5_000),
        second: SimpleNamespace(state="MERGED", merged_at=NOW + 9_000),
    }
    found = metrics_swarm.delivery_rows(SLUG, state, [AGENT], pulls)
    assert [
        (row["kind"], row["pull_request"], row["branch"], row["ts_ms"])
        for row in found
        if row["kind"] in ("pull_request_opened", "pull_request_merged")
    ] == [
        ("pull_request_opened", first, "first", NOW + 1_000),
        ("pull_request_opened", second, "second", NOW + 6_000),
        ("pull_request_merged", first, "first", NOW + 5_000),
        ("pull_request_merged", second, "second", NOW + 9_000),
    ]
    assert [row["agent"] for row in found if row["kind"] == "pull_request_merged"] == ["worker", "worker"]
    assert [(row["kind"], row["ts_ms"]) for row in found if row["kind"] in ("parked", "unparked")] == [
        ("parked", NOW + 2_000),
        ("unparked", NOW + 3_000),
    ]


def test_split_merge_observation_still_collects_the_final_task_sample():
    first, final = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    state = {
        "tasks": [{**DONE, "pr_url": final, "split_pulls": [first, final]}],
        "_meta": {"events": [event("task done", NOW)]},
    }
    saved = [
        {"kind": "pull_request_merged", "pull_request": first},
        {"kind": "pull_request_merged", "pull_request": final},
    ]
    calls = []
    box = SimpleNamespace(recent=lambda *args: saved)
    snapshot = SimpleNamespace(doc=state, view=lambda url: calls.append(url) or "observed")
    assert metrics_swarm.pull_rows(box, NOW, snapshot) == {final: "observed"}
    assert calls == [final]
    saved.append({"kind": "merge", "pull_request": final})
    assert metrics_swarm.pull_rows(box, NOW, snapshot) == {}


@pytest.mark.parametrize("branch", ["current", ""])
@pytest.mark.parametrize("meta", [{}, {"_meta": {}}])
def test_split_merge_without_opening_history_keeps_branch_fallback_and_unique_identity(branch, meta):
    first, final = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    task = {**TASK, "state": "pr", "split_pulls": [first, final]}
    if branch:
        task["branch"] = branch
    else:
        task.pop("branch", None)
    pulls = {url: SimpleNamespace(state="MERGED", merged_at=NOW) for url in [first, final]}
    found = metrics_swarm.delivery_rows(SLUG, {"tasks": [task], **meta}, [], pulls)
    assert [(row["kind"], row["pull_request"], row["branch"]) for row in found] == [
        ("pull_request_merged", first, branch),
        ("pull_request_merged", final, branch),
    ]
    assert len({row["event_id"] for row in found}) == 2
    assert [row["ledger"] for row in found] == [SLUG, SLUG]


@pytest.mark.parametrize(
    "pull", [None, SimpleNamespace(state="OPEN", merged_at=NOW), SimpleNamespace(state="MERGED", merged_at=None)]
)
def test_split_merges_require_an_observed_merge(pull):
    task = {**TASK, "state": "pr", "split_pulls": [TASK["pr_url"]]}
    assert metrics_swarm.delivery_rows(SLUG, {"tasks": [task]}, [], {TASK["pr_url"]: pull}) == []


def test_a_pending_split_pull_does_not_hide_a_later_merge():
    first, final = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    task = {**TASK, "state": "pr", "split_pulls": [first, final]}
    pulls = {
        first: SimpleNamespace(state="OPEN", merged_at=None),
        final: SimpleNamespace(state="MERGED", merged_at=NOW),
    }
    found = metrics_swarm.delivery_rows(SLUG, {"tasks": [task]}, [], pulls)
    assert [row["pull_request"] for row in found] == [final]


def test_legacy_merge_without_a_branch_records_an_empty_branch():
    task = {**DONE}
    task.pop("branch", None)
    found = metrics_swarm.delivery_rows(
        SLUG, {"tasks": [task]}, [], {task["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW)}
    )
    assert len(found) == 1
    assert found[0]["branch"] == ""


def test_split_pull_collection_fetches_unobserved_earlier_pulls():
    first, final = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    task = {**TASK, "state": "pr", "pr_url": final, "split_pulls": [first, final]}
    calls = []
    snapshot = SimpleNamespace(doc={"tasks": [task]}, view=lambda url: calls.append(url) or "observed")
    assert metrics_swarm.pull_rows(SimpleNamespace(recent=lambda *args: []), NOW, snapshot) == {
        first: "observed",
        final: "observed",
    }
    assert calls == [first, final]


@pytest.mark.feature("metrics-report-process")
def test_a_missing_pull_view_keeps_agent_events_without_inventing_a_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    state = doc([event("task claimed", NOW), event("task done", NOW + 1)])
    state["tasks"] = [{**TASK, "state": "done"}]
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        snapshot = metrics_swarm.TickInput(store, state, [], None, None)
        pulls = metrics_swarm.pull_rows(box, NOW, snapshot)
        metrics_swarm.record_pass(box, SLUG, NOW, store, state, [], pulls)
        assert pulls == {}
        assert {row["kind"] for row in box.recent("agent_events", NOW)} == {"spawn", "claim"}
        assert box.recent("delivery_events", NOW) == []
    finally:
        box.close()


def test_reclaimed_task_attributes_each_claim_to_its_own_life():
    first = {**AGENT, "ended_at": NOW + 500, "reason": "retired"}
    second = {**AGENT, "name": "replacement", "started_at": NOW + 1_000, "execution_id": "other"}
    events = [event("task claimed", NOW), event("task claimed", NOW + 1_000, "replacement")]
    rows = metrics_swarm.agent_rows(SLUG, doc(events), [first, second])
    assert [(row["agent"], row["execution_id"]) for row in rows if row["kind"] == "claim"] == [
        ("worker", "life"),
        ("replacement", "other"),
    ]


def test_gate_denies_idle_and_reruns_keep_observed_time():
    gates = [
        {"at": NOW + 1, "gate": "build", "kind": "deny", "agent": "worker", "task": "t", "reason": "outside scope"},
        {"at": NOW + 2, "gate": "idle-ticks", "kind": "count", "agent": "worker", "task": "t", "reason": "idle tick 1"},
        {
            "at": NOW + 3,
            "gate": "reruns",
            "kind": "count",
            "agent": "worker",
            "task": "t",
            "reason": "CI reruns 1 of 2",
        },
        {"at": NOW + 4, "gate": "build", "kind": "observe", "agent": "worker", "task": "t", "reason": "lifted"},
    ]
    agent, delivery = metrics_swarm.gate_rows(SLUG, doc(), [AGENT], gates)
    assert [(row["kind"], row["ts_ms"], row["reason"]) for row in agent] == [
        ("gate_deny", NOW + 1, "outside scope"),
        ("idle", NOW + 2, "idle tick 1"),
    ]
    assert [row["finding_kind"] for row in agent] == ["", ""]
    assert [(row["kind"], row["ts_ms"]) for row in delivery] == [("rerun", NOW + 3)]
    assert "finding_kind" not in delivery[0]


def test_handoff_and_health_finding_have_stable_source_ids():
    handoffs = [{"id": "transfer", "at": NOW + 1, "predecessor": "worker", "task": "t", "reason": "recycle"}]
    found = [
        {
            "id": "idle-with-claim/worker",
            "subject": "worker",
            "kind": "idle with claim",
            "seen_at": NOW + 2,
            "summary": "idle",
        }
    ]
    rows = metrics_swarm.signal_rows(SLUG, doc(), [AGENT], handoffs, found)
    assert [row["kind"] for row in rows] == ["handoff", "health_finding"]
    assert [row["reason"] for row in rows] == ["recycle", "idle"]
    assert [row["finding_kind"] for row in rows] == ["", "idle with claim"]
    assert (
        metrics_swarm.signal_rows(SLUG, doc(), [AGENT], handoffs, [{**found[0], "summary": "still idle"}])[1][
            "event_id"
        ]
        == rows[1]["event_id"]
    )


def test_host_sample_and_quota_unknown_values_are_explicit():
    capacity = {
        "configured": {"eng": 3},
        "effective": {"eng": 1},
        "reason": "quota closed",
        "accounts": [
            {"harness": "codex", "name": "a", "state": "UNKNOWN", "five_left": None, "week_left": 30.0, "sessions": 1}
        ],
    }
    capacity["held_spawns"] = 2
    host = metrics_swarm.host_row(SLUG, NOW, HostSample(4.0, 2, 1024, 3), capacity)
    assert {key: host[key] for key in ("available_mb", "load_per_cpu", "live_agents", "held_spawns", "reason")} == {
        "available_mb": 1024,
        "load_per_cpu": 2.0,
        "live_agents": 3,
        "held_spawns": 2,
        "reason": "quota closed",
    }
    rows = metrics_swarm.quota_rows(SLUG, NOW, capacity)
    assert {
        key: rows[0][key]
        for key in ("harness", "account", "state", "five_left", "five_known", "week_left", "week_known", "sessions")
    } == {
        "harness": "codex",
        "account": "a",
        "state": "UNKNOWN",
        "five_left": -1.0,
        "five_known": 0,
        "week_left": 30.0,
        "week_known": 1,
        "sessions": 1,
    }


def test_host_sample_carries_swap_in_use_and_the_measured_agent_figure():
    sample = HostSample(4.0, 2, 1024, 3, swap_used_mb=3700, swap_total_mb=4096, agent_mb=430, measured_agents=2)
    host = metrics_swarm.host_row(SLUG, NOW, sample, {})

    assert [host[key] for key in ("swap_used_mb", "swap_total_mb", "agent_mb")] == [3700, 4096, 430]
    assert {"swap_used_mb", "swap_total_mb", "agent_mb"} <= {column for column, _ in metrics_swarm.HOST.columns}


def test_classifier_calls_are_host_scoped_with_stable_source_ids():
    call = {
        "ts": "2027-01-15T08:00:00+00:00",
        "purpose": "intent",
        "source": "api",
        "latency_ms": 15,
        "answers": {"ready": {"value": True}},
        "state_digest": "digest",
    }
    calls = [{**call, "_source_id": "first"}, {**call, "_source_id": "second"}]
    rows = metrics_swarm.classifier_rows(calls, "machine")
    assert len(rows) == 2
    assert rows[0]["event_id"] != rows[1]["event_id"]
    assert {key: rows[0][key] for key in ("ledger", "plan", "phase", "slice", "task", "host")} == {
        "ledger": "host:machine",
        "plan": "",
        "phase": "",
        "slice": "",
        "task": "",
        "host": "machine",
    }
    assert {key: rows[0][key] for key in ("definition", "backend", "latency_ms", "verdict")} == {
        "definition": "intent",
        "backend": "api",
        "latency_ms": 15,
        "verdict": '{"ready": {"value": true}}',
    }
    assert metrics_swarm.classifier_rows(calls, "machine") == rows


def test_nullable_classifier_metadata_keeps_legacy_purpose_and_failed_backend():
    call = {
        "ts": "2027-01-15T08:00:00+00:00",
        "purpose": "intent",
        "definition": None,
        "source": None,
        "latency_ms": 1,
        "answers": {},
    }
    rows = metrics_swarm.classifier_rows(
        [{**call, "_source_id": "first"}, {**call, "definition": "named", "source": "api", "_source_id": "second"}],
        "machine",
    )
    assert [(row["definition"], row["backend"]) for row in rows] == [("intent", ""), ("named", "api")]
    assert rows[0]["verdict"] == "{}"
    for row in rows:
        assert metrics_swarm.CLASSIFIERS.check(row) is None


def test_unknown_claim_duration_is_not_invented():
    pulls = {TASK["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW + 4_000)}
    row = metrics_swarm.delivery_rows(SLUG, delivered(), [AGENT], pulls)[0]
    assert row["claim_to_merge_seconds"] == -1.0


def test_claim_to_merge_counts_a_task_once_from_first_claim_to_final_merge():
    claims = [event("task claimed", NOW), event("task claimed", NOW + 10_000)]
    first, final = TASK["pr_url"], "https://github.com/org/repo/pull/2"
    merged = {
        first: SimpleNamespace(state="MERGED", merged_at=NOW + 5_000),
        final: SimpleNamespace(state="MERGED", merged_at=NOW + 20_000),
    }
    samples = []
    for state in ("pr", "claimed", "open", "blocked"):
        task = {**TASK, "state": state}
        rows = metrics_swarm.delivery_rows(SLUG, {"tasks": [task], "_meta": {"events": claims}}, [AGENT], merged)
        samples += [row for row in rows if row["kind"] == "merge"]
    assert samples == []
    done = {**TASK, "state": "done", "pr_url": final}
    rows = metrics_swarm.delivery_rows(SLUG, {"tasks": [done], "_meta": {"events": claims}}, [AGENT], merged)
    samples = [row for row in rows if row["kind"] == "merge"]
    assert [(row["pull_request"], row["claim_to_merge_seconds"], row["ts_ms"]) for row in samples] == [
        (final, 20.0, NOW + 20_000)
    ]


def test_a_task_done_again_keeps_one_sample_spanning_to_its_final_merge(tmp_path, monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    final = "https://github.com/org/repo/pull/2"
    review = {**event("review round", NOW + 1_000), "review_id": "r"}
    events = [event("task claimed", NOW), review]
    first = {TASK["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW + 4_000)}
    again = {final: SimpleNamespace(state="MERGED", merged_at=NOW + 8_000)}
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""), send=lambda *args: True)
    pending = "SELECT json_extract(row, '$.kind') FROM spool WHERE tbl = ? AND shipped = 0"
    try:
        metrics_swarm.record_pass(box, SLUG, NOW + 9_000, store, delivered(events), [], first)
        box.flush(NOW + 9_000)
        store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
        state = {"tasks": [{**DONE, "pr_url": final}], "_meta": {"events": events}}
        metrics_swarm.record_pass(box, SLUG, NOW + 9_000, store, state, [], again)
        merges = [row for row in box.recent("delivery_events", NOW + 9_000) if row["kind"] == "merge"]
        assert [(row["pull_request"], row["claim_to_merge_seconds"]) for row in merges] == [(final, 8.0)]
        reviews = [row for row in box.recent("delivery_events", NOW + 9_000) if row["kind"] == "review_round"]
        assert [row["agent"] for row in reviews] == [""]
        assert [kind for (kind,) in box.db.execute(pending, ("delivery_events",))] == ["merge"]
        box.flush(NOW + 9_000)
        metrics_swarm.record_pass(box, SLUG, NOW + 9_000, store, state, [], again)
        assert box.db.execute(pending, ("delivery_events",)).fetchall() == []
    finally:
        box.close()


def test_record_pass_appends_through_outbox_and_deduplicates(tmp_path, monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    state = doc([event("task claimed", NOW)])
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, state, [], {})
        metrics_swarm.record_pass(box, SLUG, NOW, store, state, [], {})
        assert len(box.recent("agent_events", NOW)) == 2
        assert len(box.recent("host_samples", NOW)) == 1
        for row in box.recent("agent_events", NOW):
            assert_node(row)
        store.drop_agent(SLUG, "worker", NOW + 5_000)
        metrics_swarm.record_pass(box, SLUG, NOW + 6_000, store, state, [], {})
        assert sorted(row["kind"] for row in box.recent("agent_events", NOW + 6_000)) == ["claim", "retire", "spawn"]
    finally:
        box.close()


@pytest.mark.feature("metrics-gate-rows-span-the-window")
def test_record_pass_counts_gate_denies_and_reruns_older_than_the_log_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.gates import log as gate_log
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    monkeypatch.setattr(metrics_swarm.gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    who = SimpleNamespace(name="worker", task="t")
    stale = NOW - metrics_outbox.DAY_MS - 1
    gate_log.append(SLUG, gate_log.Row.of("scope", "deny", who, reason="stale", now_ms=stale))
    gate_log.append(SLUG, gate_log.Row.of("scope", "deny", who, reason="outside scope", now_ms=NOW - 3_000))
    gate_log.append(SLUG, gate_log.Row.of("reruns", "count", who, reason="CI reruns 1 of 2", now_ms=NOW - 2_000))
    for index in range(600):
        gate_log.append(SLUG, gate_log.Row.of("talk", "observe", who, reason="x" * 100, now_ms=NOW - 1_000 + index))
    assert gate_log.gate_log_path(SLUG).stat().st_size > gate_log.TAIL_BYTES
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], {})
        denies = [row for row in box.recent("agent_events", NOW) if row["kind"] == "gate_deny"]
        assert [(row["ts_ms"], row["reason"]) for row in denies] == [(NOW - 3_000, "outside scope")]
        reruns = [row for row in box.recent("delivery_events", NOW) if row["kind"] == "rerun"]
        assert [(row["ts_ms"], row["reason"]) for row in reruns] == [(NOW - 2_000, "CI reruns 1 of 2")]
    finally:
        box.close()


def test_review_round_uses_stored_review_event():
    state = doc([event("review round", NOW + 2_000)])
    rows = metrics_swarm.delivery_rows(SLUG, state, [AGENT], {})
    assert [(row["kind"], row["ts_ms"]) for row in rows] == [("review_round", NOW + 2_000)]


def test_reviews_reuse_the_existing_intent_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(metrics_swarm.gate_log, "gates_dir", lambda slug: tmp_path)
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        assert metrics_swarm.read_review_events(SLUG, box).rows == []
        folder = tmp_path / "intent"
        folder.mkdir()
        state = {
            "reviewer_findings": {
                "reviews": [
                    {"id": "review", "submittedAt": "2027-01-15T08:00:00+00:00"},
                    {"id": "pending", "submittedAt": None},
                ]
            }
        }
        source = {"task": "t", "agent": "worker", "classifier_input": json.dumps({"state": state})}
        other = {**source, "agent": "replacement"}
        (folder / "history.jsonl").write_text(json.dumps(source) + "\n" + json.dumps(other) + "\n")
        batch = metrics_swarm.read_review_events(SLUG, box)
        expected = {"kind": "review round", "target": "tasks/t", "at": NOW, "review_id": "review"}
        assert batch.rows == [expected, expected]
        rows = metrics_swarm.delivery_rows(SLUG, doc(batch.rows), [AGENT], {})
        assert rows[0] == rows[1]
        assert rows[0]["agent"] == "worker"
        metrics_swarm._checkpoint(box, batch)
        assert metrics_swarm.read_review_events(SLUG, box).rows == []
    finally:
        box.close()


def test_held_spawns_count_ready_tasks_with_room_but_without_placements(monkeypatch):
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    quota = {"configured": {"eng": 3}, "placements": {"eng": [{"index": 0}]}}
    assert sum(metrics_swarm._held_lanes(None, SLUG, doc(), quota, [AGENT], False).values()) == 1
    assert sum(metrics_swarm._held_lanes(None, SLUG, doc(), quota, [], False).values()) == 2
    assert sum(metrics_swarm._held_lanes(None, SLUG, doc(), {}, [AGENT], False).values()) == 0


def test_a_host_hold_counts_every_waiting_ready_task(monkeypatch):
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    quota = {"configured": {"eng": 3}, "placements": {"eng": [{"index": 0}]}}
    assert sum(metrics_swarm._held_lanes(None, SLUG, doc(), quota, [AGENT], host_held=True).values()) == 2
    assert sum(metrics_swarm._held_lanes(None, SLUG, doc(), quota, [AGENT], host_held=False).values()) == 1


@pytest.mark.parametrize(
    ("hold", "ready_ids", "expected"),
    [
        ("", [], ("", 0, "")),
        (
            "holding the master spawn: host load room 0, 2 spawned since it was granted: busy",
            ["a", "b", "c"],
            ("holding the master spawn: host load room 0, 2 spawned since it was granted: busy", 2, "host"),
        ),
        (None, ["a", "b", "c"], ("accounts have quota", 1, "quota")),
        (None, ["a"], ("accounts have quota", 0, "")),
    ],
)
def test_the_host_sample_names_who_holds_its_spawns(tmp_path, monkeypatch, hold, ready_ids, expected):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    decision = {"configured": {"eng": 3}, "placements": {"eng": [{"index": 0}]}, "reason": "accounts have quota"}
    if hold != "":
        store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    if hold:
        store.redis.set(store.key(SLUG, "spawn-hold"), hold)
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": task} for task in ready_ids]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], {})
        [row] = box.recent("host_samples", NOW)
        assert (row["reason"], row["held_spawns"], row["held_by"]) == expected
    finally:
        box.close()


@pytest.mark.parametrize(
    ("agent", "ready_ids", "reason"),
    [
        ("codex", ["a", "b"], "accounts have quota; 1 eng spawn held on the eng lane pinned to codex"),
        ("codex", ["a", "b", "c", "d"], "accounts have quota; 2 eng spawns held on the eng lane pinned to codex"),
        ("auto", ["a", "b"], "accounts have quota"),
        ("codex", ["a"], "accounts have quota"),
    ],
)
def test_a_quota_hold_names_the_lane_pin_that_limits_it(tmp_path, monkeypatch, agent, ready_ids, reason):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0, lanes={"eng": {"agent": agent, "model": "auto"}}))
    decision = {"configured": {"eng": 4}, "placements": {"eng": [{"index": 0}]}, "reason": "accounts have quota"}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": task} for task in ready_ids]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], {})
        [row] = box.recent("host_samples", NOW)
        assert row["reason"] == reason
    finally:
        box.close()


@pytest.mark.parametrize(
    ("wait_lane", "expected"),
    [
        ("eng", ("hive placement: no hive for eng has room", 1, "host", "")),
        ("ci", ("accounts have quota; 1 eng spawn held on the eng lane pinned to codex", 1, "quota", "codex")),
    ],
)
def test_a_hold_on_a_lane_waiting_for_hive_room_is_a_host_hold(tmp_path, monkeypatch, wait_lane, expected):
    from scripts.hive import placement_waits
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0, lanes={"eng": {"agent": "codex", "model": "auto"}}))
    decision = {"configured": {"eng": 4}, "placements": {"eng": [{"index": 0}]}, "reason": "accounts have quota"}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    placement_waits.observe(store, SLUG, wait_lane, "t9", "no hive for eng has room", NOW)
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": "a"}, {"id": "b"}]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], {})
        [row] = box.recent("host_samples", NOW)
        assert (row["reason"], row["held_spawns"], row["held_by"], row["held_harness"]) == expected
    finally:
        box.close()


def test_a_pin_note_without_a_capacity_reason_has_no_leading_separator():
    assert metrics_swarm.held_pins({"eng": {"agent": "codex"}}, {"eng": 2, "ci": 0}, "") == (
        "2 eng spawns held on the eng lane pinned to codex"
    )


def test_pin_notes_follow_the_reason_in_lane_order():
    lanes = {"eng": {"agent": "codex"}, "ci": {"agent": "claude"}, "plan": {"agent": "auto"}}
    assert metrics_swarm.held_pins(lanes, {"eng": 1, "ci": 2, "plan": 1}, "accounts have quota") == (
        "accounts have quota; 2 ci spawns held on the ci lane pinned to claude;"
        " 1 eng spawn held on the eng lane pinned to codex"
    )


def test_a_host_spawn_hold_keeps_its_own_reason_without_pin_notes(tmp_path, monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0, lanes={"eng": {"agent": "codex", "model": "auto"}}))
    decision = {"configured": {"eng": 4}, "placements": {"eng": [{"index": 0}]}, "reason": "accounts have quota"}
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    store.redis.set(store.key(SLUG, "spawn-hold"), "host memory room 0")
    ready = {lane: [] for lane in metrics_swarm.capacity.LANES}
    ready["eng"] = [{"id": "a"}, {"id": "b"}]
    monkeypatch.setattr(metrics_swarm.capacity, "ready_work", lambda *args: ({}, ready))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    store.put_agent(SLUG, AgentRecord(**{**AGENT, "execution_id": ""}))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], {})
        [row] = box.recent("host_samples", NOW)
        assert (row["reason"], row["held_spawns"], row["held_by"], row["held_harness"]) == (
            "host memory room 0",
            2,
            "host",
            "",
        )
    finally:
        box.close()


def test_done_task_is_observed_once_even_when_completion_precedes_the_tick(tmp_path, monkeypatch):
    from scripts.swarm import metrics
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    state = doc([event("task claimed", NOW), event("task pr", NOW + 1_000), event("task done", NOW + 5_000)])
    state["tasks"] = [{**TASK, "state": "done"}]
    store.redis.rpush(store.key(SLUG, "history"), json.dumps({**AGENT, "ended_at": NOW + 5_000, "reason": "finished"}))
    calls = []

    def view(url):
        calls.append(url)
        return SimpleNamespace(state="MERGED", merged_at=NOW + 4_000)

    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(1.0, 1, 512, 0))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics.metrics_ledger, "record", lambda *args: None)
    spool = tmp_path / "outbox.db"
    monkeypatch.setattr(metrics_outbox, "spool_path", lambda: spool)
    monkeypatch.setattr(
        metrics_outbox.urllib.request,
        "urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(URLError("sink down")),
    )
    configured = {"AGENTIHOOKS_METRICS_URL": "http://sink", "AGENTIHOOKS_METRICS_USER": "test"}
    snapshot = metrics_swarm.TickInput(store, state, [], view, None)
    assert metrics.record_pass(SLUG, NOW + 6_000, 0, configured, snapshot) == []
    assert metrics.record_pass(SLUG, NOW + 7_000, 0, configured, snapshot) == []
    assert calls == [TASK["pr_url"]]
    box = Outbox(spool, Settings("http://sink", "", ""))
    try:
        merged = [row for row in box.recent("delivery_events", NOW + 7_000) if row["kind"] == "merge"]
        assert len(merged) == 1
        assert merged[0]["claim_to_merge_seconds"] == 4.0
        assert merged[0]["agent"] == "worker"
        assert_node(merged[0])
    finally:
        box.close()


def test_classifier_source_positions_survive_append_and_partial_lines(tmp_path, monkeypatch):
    path = tmp_path / "decisions.jsonl"
    monkeypatch.setattr(metrics_swarm.decision_log, "log_path", lambda: path)
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    call = {"ts": "2027-01-15T08:00:00+00:00", "purpose": "intent", "source": "api", "latency_ms": 10, "answers": {}}
    try:
        assert metrics_swarm.read_classifier_calls(box).rows == []
        path.write_text(json.dumps(call) + "\n" + json.dumps(call)[:-1])
        first = metrics_swarm.read_classifier_calls(box)
        assert len(first.rows) == 1
        row = metrics_swarm.classifier_rows(first.rows, "machine")[0]
        assert metrics_swarm.classifier_rows(metrics_swarm.read_classifier_calls(box).rows, "machine")[0] == row
        metrics_swarm._checkpoint(box, first)
        assert metrics_swarm.read_classifier_calls(box).rows == []
        with path.open("a") as stream:
            stream.write("}\n")
        second = metrics_swarm.read_classifier_calls(box)
        assert len(second.rows) == 1
        assert metrics_swarm.classifier_rows(second.rows, "machine")[0]["event_id"] != row["event_id"]
        metrics_swarm._checkpoint(box, second)
        metrics_swarm._checkpoint(box, first)
        assert metrics_swarm.read_classifier_calls(box).rows == []
    finally:
        box.close()


def test_all_generated_rows_match_the_shared_outbox_schema():
    state = delivered([event("task claimed", NOW), event("task pr", NOW + 1)])
    pulls = {TASK["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW + 2)}
    for table, rows in (
        (metrics_swarm.AGENTS, metrics_swarm.agent_rows(SLUG, state, [AGENT])),
        (metrics_swarm.DELIVERY, metrics_swarm.delivery_rows(SLUG, state, [AGENT], pulls)),
        (metrics_swarm.HOST, [metrics_swarm.host_row(SLUG, NOW, HostSample(1.0, 1, 1, 1), {})]),
    ):
        for row in rows:
            assert table.check(row) is None
            assert json.loads(json.dumps(row)) == row


def test_intent_verdicts_become_intent_fix_round_events(tmp_path, monkeypatch):
    monkeypatch.setattr(metrics_swarm.gate_log, "gates_dir", lambda slug: tmp_path)
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        folder = tmp_path / "intent"
        folder.mkdir()
        snapshot = json.dumps({"state": {}})
        sources = [
            {"task": "t", "agent": "worker", "at": NOW + 1_000, "verdict": "fail", "classifier_input": snapshot},
            {"task": "t", "agent": "worker", "at": NOW + 2_000, "verdict": "unchecked", "classifier_input": snapshot},
            {"task": "t", "agent": "worker", "at": NOW + 3_000, "verdict": "pass", "classifier_input": snapshot},
        ]
        (folder / "history.jsonl").write_text("".join(json.dumps(source) + "\n" for source in sources))
        batch = metrics_swarm.read_review_events(SLUG, box)
        rows = metrics_swarm.delivery_rows(SLUG, doc(batch.rows), [AGENT], {})
        assert [(row["kind"], row["ts_ms"]) for row in rows] == [
            ("intent_failed", NOW + 1_000),
            ("intent_passed", NOW + 3_000),
        ]
        assert len({row["event_id"] for row in rows}) == 2
        for row in rows:
            assert metrics_swarm.DELIVERY.check(row) is None
            assert_node(row)
    finally:
        box.close()


def test_a_queued_pull_request_is_recorded_at_first_sight_of_its_head():
    queued = {TASK["pr_url"]: SimpleNamespace(state="OPEN", merged_at=None, queued=True, head="h1")}
    first = metrics_swarm.queue_rows(SLUG, doc(), [AGENT], queued, NOW)
    later = metrics_swarm.queue_rows(SLUG, doc(), [AGENT], queued, NOW + 60_000)
    assert [(row["kind"], row["ts_ms"], row["pull_request"], row["agent"]) for row in first] == [
        ("merge_queued", NOW, TASK["pr_url"], "worker")
    ]
    quiet = {**TASK, "id": "q", "pr_url": "https://github.com/org/repo/pull/2"}
    both = {"tasks": [quiet, TASK], "_meta": {"events": []}}
    queued_only = {**queued, quiet["pr_url"]: SimpleNamespace(state="OPEN", merged_at=None, queued=False, head="h")}
    assert [row["task"] for row in metrics_swarm.queue_rows(SLUG, both, [AGENT], queued_only, NOW)] == ["t"]
    assert later[0]["event_id"] == first[0]["event_id"]
    requeued = {TASK["pr_url"]: SimpleNamespace(state="OPEN", merged_at=None, queued=True, head="h2")}
    assert metrics_swarm.queue_rows(SLUG, doc(), [AGENT], requeued, NOW)[0]["event_id"] != first[0]["event_id"]
    idle = {TASK["pr_url"]: SimpleNamespace(state="OPEN", merged_at=None, queued=False, head="h1")}
    merged = {TASK["pr_url"]: SimpleNamespace(state="MERGED", merged_at=NOW, queued=False, head="h1")}
    assert metrics_swarm.queue_rows(SLUG, doc(), [AGENT], idle, NOW) == []
    assert metrics_swarm.queue_rows(SLUG, doc(), [AGENT], merged, NOW) == []
    assert metrics_swarm.DELIVERY.check(first[0]) is None
    assert_node(first[0])


def test_failed_launches_become_launch_failed_events_with_their_harness():
    launches = [
        {"agent": "worker", "task": "t", "at": NOW, "state": "failed", "error": "init-agent exited 1"},
        {"agent": "worker", "task": "t", "at": NOW, "state": "started", "error": ""},
        {"agent": "other", "task": "t", "at": NOW + 5, "state": "waiting", "error": "unavailable"},
    ]
    row, waiting = metrics_swarm.launch_rows(SLUG, doc(), launches, [AGENT])
    assert (waiting["kind"], waiting["agent"], waiting["reason"]) == ("launch_waiting", "other", "unavailable")
    assert (row["kind"], row["agent"], row["harness"], row["reason"], row["ts_ms"]) == (
        "launch_failed",
        "worker",
        "codex",
        "init-agent exited 1",
        NOW,
    )
    assert metrics_swarm.AGENTS.check(row) is None
    assert_node(row)


def test_a_failed_launch_keeps_its_agent_name_when_no_life_was_recorded():
    launch = {"agent": "gone", "task": "t", "at": NOW, "state": "failed", "error": "init-agent exited 1"}
    later = {**launch, "at": NOW + 1}
    row, other = metrics_swarm.launch_rows(SLUG, doc(), [launch, later], [])
    assert (row["agent"], row["harness"]) == ("gone", "")
    assert row["event_id"] != other["event_id"]


def test_record_pass_exports_queue_and_launch_rows(tmp_path, monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    record = AgentRecord(**{**AGENT, "execution_id": ""})
    store.put_agent(SLUG, record)
    store_seed.record_launch(store, SLUG, record, "failed", "boom")
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    pulls = {TASK["pr_url"]: SimpleNamespace(state="OPEN", merged_at=None, queued=True, head="h1")}
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        metrics_swarm.record_pass(box, SLUG, NOW, store, doc(), [], pulls)
        assert "launch_failed" in {row["kind"] for row in box.recent("agent_events", NOW)}
        assert [row["kind"] for row in box.recent("delivery_events", NOW)] == ["merge_queued"]
    finally:
        box.close()


@pytest.mark.feature("workstation-agent-count-by-headed-hive")
def test_host_sample_counts_agents_on_headed_hives_wherever_the_sampler_runs(monkeypatch):
    from scripts.hive import registry
    from tests.store_double import StoreDouble

    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "agentihooks-swarm")
    redis = StoreDouble()
    registry.update(redis, "root", ["ui=yes"])
    registry.update(redis, "hive-a", ["max-agents=4"])
    agents = [
        {"runtime_backend": "local", "runtime_target": {"host_id": "root"}},
        {"runtime_backend": "local", "runtime_target": {}},
        {"runtime_backend": "local", "runtime_target": {"host_id": ""}},
        {"runtime_target": {"host_id": "root"}},
        {"runtime_backend": "local", "runtime_target": {"host_id": "hive-a"}},
        {"runtime_backend": "kubernetes", "runtime_target": {"host_id": "root"}},
    ]
    counts = metrics_swarm.placement_counts(redis, agents)
    assert counts == {"workstation_agents": 4, "hive_agents": 2}
    headless = StoreDouble()
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "hive-a")
    assert metrics_swarm.placement_counts(headless, agents) == {"workstation_agents": 3, "hive_agents": 3}
    host = metrics_swarm.host_row(SLUG, NOW, HostSample(1.0, 1, 1, 6), counts)
    assert [host[key] for key in ("workstation_agents", "hive_agents")] == [4, 2]
    assert [metrics_swarm.host_row(SLUG, NOW, HostSample(1.0, 1, 1, 4), {})[key] for key in counts] == [0, 0]
    assert {"workstation_agents", "hive_agents"} <= {column for column, _ in metrics_swarm.HOST.columns}


@pytest.mark.feature("review-round-metrics-from-ledger")
def test_review_rounds_ship_from_the_round_stamps_on_each_ledger_task() -> None:
    rounds = {"rounds": [f"{NOW + 1}-a", "b", f"{NOW + 3}-c"], "rounds-other": [f"{NOW + 4}-d"]}
    ledger_doc = {"tasks": [{**TASK, "review_rounds": rounds}, {"id": "u"}], "_meta": {"events": []}}
    rows = metrics_swarm.read_review_rounds(ledger_doc)
    assert [(row["kind"], row["target"], row["at"], row["review_id"]) for row in rows] == [
        ("review round", "tasks/t", NOW + 1, "swarm:t:rounds:1"),
        ("review round", "tasks/t", NOW + 3, "swarm:t:rounds:3"),
        ("review round", "tasks/t", NOW + 4, "swarm:t:rounds-other:1"),
    ]
    delivery = metrics_swarm.delivery_rows(SLUG, doc(rows), [AGENT], {})
    assert [row["kind"] for row in delivery] == ["review_round"] * 3
    assert len({row["event_id"] for row in delivery}) == 3


@pytest.mark.feature("review-round-metrics-from-ledger")
def test_rounds_stamped_before_the_clock_prefix_add_no_metrics_round() -> None:
    untimed = {"rounds-before-pr": ["1e7f7d41da5041738cef523005a431aa"], "rounds": ["a", "b"]}
    assert metrics_swarm.read_review_rounds({"tasks": [{**TASK, "review_rounds": untimed}]}) == []
    assert metrics_swarm.read_review_rounds({}) == []


@pytest.mark.feature("review-round-metrics-from-ledger")
def test_record_pass_counts_the_rounds_two_hives_spent_on_one_ledger_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.gates import log as gate_log
    from scripts.swarm import review_rounds
    from tests.store_double import StoreDouble
    from tests.swarm.review_ledger import ReviewLedger

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    ledger = ReviewLedger({TASK["id"]: dict(TASK)}, slug=SLUG)
    for hive, at in (("hive-a", NOW), ("hive-b", NOW + 500)):
        monkeypatch.setattr(gate_log, "swarm_home", lambda hive=hive: tmp_path / hive)
        monkeypatch.setattr(review_rounds, "time", SimpleNamespace(time=lambda at=at: at / 1000))
        review_rounds.start(SLUG, TASK["id"], ledger, f"engineer@{hive}")
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path / "tick")
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        for _ in range(2):
            metrics_swarm.record_pass(box, SLUG, NOW + 1_000, store, doc() | {"tasks": [ledger.rows["t"]]}, [], {})
        rounds = [row for row in box.recent("delivery_events", NOW + 1_000) if row["kind"] == "review_round"]
        assert [row["ts_ms"] for row in rounds] == [NOW, NOW + 500]
    finally:
        box.close()


@pytest.mark.feature("review-round-metrics-from-ledger")
def test_record_pass_ships_a_round_once_while_later_passes_read_its_stamp_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    monkeypatch.setattr(metrics_swarm.host_budget, "read_host", lambda: HostSample(2.0, 2, 512, 1))
    monkeypatch.setattr(metrics_swarm.gate_log, "since", lambda *args, **kwargs: [])
    monkeypatch.setattr(metrics_swarm, "read_classifier_calls", lambda box: metrics_swarm.LogBatch("", 0, []))
    monkeypatch.setattr(metrics_swarm, "read_review_events", lambda slug, box: metrics_swarm.LogBatch("", 0, []))
    box = Outbox(tmp_path / "outbox.db", Settings("http://sink", "", ""))
    try:
        for stamps in ([f"{NOW}-a"], [f"{NOW}-a", f"{NOW + 500}-b"], [f"{NOW}-a", f"{NOW + 500}-b"]):
            task = {**TASK, "review_rounds": {"rounds": stamps}}
            metrics_swarm.record_pass(box, SLUG, NOW + 1_000, store, doc() | {"tasks": [task]}, [], {})
        rounds = [row for row in box.recent("delivery_events", NOW + 1_000) if row["kind"] == "review_round"]
        assert [row["ts_ms"] for row in rounds] == [NOW, NOW + 500]
    finally:
        box.close()
