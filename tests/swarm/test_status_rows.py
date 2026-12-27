import json
import os

import pytest

from scripts.swarm import status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.helpers import store_seed

MIDNIGHT = 1_791_244_800_000
HOUR = 3_600_000


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


def transfer(seat, at, **fields):
    return {
        "seat": seat,
        "at": at,
        "reason": "recycle",
        "successor": "",
        "handoff": "long text never sent to the page",
        "continuity": {"state": "pending"},
        "binding": {"state": "pending"},
        **fields,
    }


def test_handoff_rows_keep_the_latest_transfer_per_seat_with_the_master_first():
    rows = status.handoff_rows(
        [
            transfer("eng-1@sw", 10, successor="sw-eng-4", continuity={"state": "confirmed"}),
            transfer("master@sw", 20, successor="sw-master-2", binding={"state": "live", "at": 25}),
            transfer("eng-1@sw", 30, reason="crash", successor="sw-eng-5"),
        ],
        [{"name": "sw-eng-5", "seat": "eng-1@sw", "state": "working"}],
    )
    assert rows == [
        {
            "seat": "master@sw",
            "at": 20,
            "reason": "recycle",
            "continuity": "pending",
            "binding": "live",
            "bound_at": 25,
            "successor": "sw-master-2",
            "awaiting": "",
        },
        {
            "seat": "eng-1@sw",
            "at": 30,
            "reason": "crash",
            "continuity": "pending",
            "binding": "pending",
            "bound_at": 0,
            "successor": "sw-eng-5",
            "awaiting": "",
        },
    ]


def test_a_seat_without_a_handoff_shows_its_live_occupant():
    rows = status.handoff_rows([], [{"name": "sw-eng-9", "seat": "eng-2@sw", "state": "working"}])
    assert rows == [
        {
            "seat": "eng-2@sw",
            "at": 0,
            "reason": "",
            "continuity": "",
            "binding": "live",
            "bound_at": 0,
            "successor": "sw-eng-9",
            "awaiting": "",
        }
    ]


def test_a_seat_whose_agent_awaits_a_restore_decision_names_it():
    rows = status.handoff_rows([], [{"name": "sw-eng-3", "seat": "eng-3@sw", "state": "awaiting-decision"}])
    assert rows[0]["awaiting"] == "sw-eng-3"
    assert rows[0]["binding"] == "awaiting decision"


def test_seats_after_the_master_come_in_name_order():
    agents = [
        {"name": n, "seat": s, "state": "working"} for n, s in (("c", "plan-1@sw"), ("a", "ci-1@sw"), ("b", "eng-1@sw"))
    ]
    rows = status.handoff_rows([transfer("master@sw", 1)], agents)
    assert [r["seat"] for r in rows] == ["master@sw", "ci-1@sw", "eng-1@sw", "plan-1@sw"]


def test_an_agent_without_a_seat_adds_no_row():
    assert status.handoff_rows([], [{"name": "x", "seat": "", "state": "working"}]) == []


def test_done_today_counts_tasks_marked_done_since_local_midnight_once_each():
    events = [
        {"kind": "task done", "target": "tasks/a", "at": MIDNIGHT - 1},
        {"kind": "task done", "target": "tasks/b", "at": MIDNIGHT + HOUR},
        {"kind": "task done", "target": "tasks/b", "at": MIDNIGHT + 2 * HOUR},
        {"kind": "task done", "target": "tasks/c", "at": MIDNIGHT + HOUR},
        {"kind": "task pr", "target": "tasks/d", "at": MIDNIGHT + HOUR},
    ]
    tasks = [{"id": i, "state": "done"} for i in "abd"] + [{"id": "c", "state": "open"}]
    assert status.done_today(tasks, events, MIDNIGHT) == 1


def test_done_today_needs_a_done_task_and_a_done_event_from_midnight_on():
    events = [
        {"kind": "task done", "target": "tasks/a", "at": MIDNIGHT - 1},
        {"kind": "task done", "target": "tasks/b", "at": MIDNIGHT},
        {"kind": "task done", "target": "tasks/c", "at": MIDNIGHT + HOUR},
        {"kind": "task done", "target": "tasks/e", "at": MIDNIGHT + HOUR},
        {"kind": "task pr", "target": "tasks/d", "at": MIDNIGHT + HOUR},
    ]
    tasks = [{"id": i, "state": "done"} for i in "abde"] + [{"id": "c", "state": "open"}]
    assert status.done_today(tasks, events, MIDNIGHT) == 2


def test_local_midnight_is_the_start_of_today_in_milliseconds():
    import time

    assert status.local_midnight_ms() == int(time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)) * 1000)


def test_seat_rows_default_to_empty_text_without_a_name_or_binding():
    rows = status.handoff_rows([{"seat": "eng-1@sw", "at": 1}], [{"seat": "eng-2@sw", "state": "awaiting-decision"}])
    assert [(r["seat"], r["binding"], r["successor"], r["awaiting"]) for r in rows] == [
        ("eng-1@sw", "", "", ""),
        ("eng-2@sw", "live", "", ""),
    ]


def test_doctor_is_not_running_without_a_peer(store):
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    assert status.doctor_report(store, "sw") == {"slug": "", "state": "not running", "last_check": 0, "findings": 0}


def test_doctor_reports_its_state_last_pass_and_findings(store):
    from scripts.doctor import loop

    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.create(SwarmConfig("sw-doctor", "/repo", 1, 0, state="paused"))
    store.set_peer("sw", "sw-doctor")
    store.redis.hset(store.key("sw-doctor", "doctor-timer"), mapping={"last": 42, "last_new": 40})
    store.redis.hset(loop.verdicts(store, "sw-doctor").key, mapping={"a/x": "{}", "b/y": "{}"})
    assert status.doctor_report(store, "sw") == {
        "slug": "sw-doctor",
        "state": "paused",
        "last_check": 42,
        "findings": 2,
    }


def test_a_doctor_before_its_first_pass_has_no_last_check(store):
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.create(SwarmConfig("sw-doctor", "/repo", 1, 0))
    store.set_peer("sw", "sw-doctor")
    assert status.doctor_report(store, "sw")["last_check"] == 0


def test_doctor_whose_swarm_is_gone_reads_not_running(store):
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.set_peer("sw", "sw-doctor")
    assert status.doctor_report(store, "sw")["state"] == "not running"


def test_compact_limit_is_the_swarm_setting_else_the_environment_else_six_hundred(monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_COMPACT_LIMIT", raising=False)
    assert status.compact_limit(SwarmConfig("sw", "/r", 1, 1)) == 600
    monkeypatch.setenv("AGENTIHOOKS_COMPACT_LIMIT", "450")
    assert status.compact_limit(SwarmConfig("sw", "/r", 1, 1)) == 450
    assert status.compact_limit(SwarmConfig("sw", "/r", 1, 1, compact_limit=300)) == 300


def test_status_report_carries_the_page_rows_without_handoff_text(store):
    store.create(SwarmConfig("sw", "/repo", 1, 1, compact_limit=250))
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t1", seat="eng-1@sw"))
    store.redis.hset(store.key("sw", "transfers"), "r1", json.dumps({**transfer("eng-1@sw", 5), "id": "r1"}))
    now = status.local_midnight_ms() + 1
    state = {
        "tasks": [{"id": "t1", "state": "done"}],
        "_meta": {"events": [{"kind": "task done", "target": "tasks/t1", "at": now, "by": "sw-eng-1"}]},
    }
    report = status.status_report(store, "sw", state)
    assert report["compact_limit"] == 250
    assert report["transfers"][0]["seat"] == "eng-1@sw"
    assert report["done_today"] == 1
    assert report["quota"] == {"probed_at": None, "rows": []}
    assert report["doctor"]["state"] == "not running"
    assert report["handoffs"][0]["seat"] == "eng-1@sw"
    assert "long text" not in json.dumps(report["handoffs"])


@pytest.mark.feature("ledger-quota-panel-accounts")
def test_status_quota_lists_every_capacity_account_with_no_account_token_or_cache(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The published quota table reads the live capacity decision alone: even where the process has no account
    token and no local quota cache, as on a cluster controller, every account the decision holds still lists, with
    its week left and reset, under balance's own account spelling."""
    for name in [n for n in os.environ if n.startswith(("AH_CC_TOKEN_", "AH_CX_TOKEN_"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    decision = {
        "autoscale": {},
        "accounts": [
            {
                "harness": "claude",
                "name": "home",
                "state": "OPEN",
                "sessions": 2,
                "five_left": 40.0,
                "week_left": 60.0,
                "cap": 4,
                "five_resets_at": 2_000,
                "week_resets_at": 3_000,
                "observed_at": 900.0,
            },
            {
                "harness": "codex",
                "name": "nestorcoltathotmail-com",
                "state": "UNKNOWN",
                "sessions": 0,
                "five_left": None,
                "week_left": None,
            },
        ],
    }
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(decision))
    report = status.status_report(store, "sw", {"tasks": []})
    assert [row["account"] for row in report["quota"]["rows"]] == ["home", "nestorcoltathotmail_com"]
    assert report["quota"]["rows"][0]["seven_day_left"] == 60.0
    assert report["quota"]["rows"][0]["seven_day_resets_at"] == 3_000
    assert report["quota"]["probed_at"] == 900.0


def test_status_agent_list_omits_gone_processes_and_keeps_live_processes(store, monkeypatch):
    from scripts.swarm.runtime import HerdrRuntime

    store.create(SwarmConfig("sw", "/repo", 1, 1))
    store.put_agent("sw", AgentRecord("live", "eng", "t1", seat="eng-1@sw"))
    store.put_agent("sw", AgentRecord("gone", "ci", "t2", seat="ci-1@sw"))
    monkeypatch.setattr(HerdrRuntime, "live_names", lambda self: {"live"})
    report = status.status_report(store, "sw", {"tasks": []})
    assert [agent["name"] for agent in report["agents"]] == ["live"]
    assert {agent.name for agent in store.agents("sw")} == {"live", "gone"}


@pytest.mark.parametrize(
    ("backend", "target"),
    [("kubernetes", {"pod_namespace": "workers", "pod_name": "worker"}), ("local", {"host_id": "other-hive"})],
)
def test_status_keeps_remote_agents_outside_the_local_process_table(store, monkeypatch, backend, target):
    from scripts.swarm.runtime import HerdrRuntime

    store.create(SwarmConfig("sw", "/repo", 1, 1))
    name = store.next_name("sw", "eng", 1_000)
    store.start_execution(
        "sw", AgentRecord(name, "eng", "t1", seat="eng-1@sw", runtime_backend=backend, runtime_target=target)
    )
    monkeypatch.setattr(HerdrRuntime, "live_names", lambda self: set())
    report = status.status_report(store, "sw", {"tasks": []})
    assert [agent["name"] for agent in report["agents"]] == [name]


@pytest.mark.feature("swarm-status-lists-remote-hub-agents")
def test_status_keeps_a_hub_admitted_agent_on_a_remote_hive_without_a_runtime_target(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from scripts.swarm import commands
    from scripts.swarm.runtime import HerdrRuntime

    store.create(SwarmConfig("sw", "/repo", 1, 1))
    monkeypatch.setattr(commands, "hive_id", lambda: "root")
    monkeypatch.setattr(HerdrRuntime, "live_names", lambda self: set())
    names: list[str] = []
    for seat, hive in enumerate(("06db8fa06259f56a", "root", "", "06db8fa06259f56a"), 1):
        name = store.next_name("sw", "eng", 1_000)
        store.start_execution("sw", AgentRecord(name, "eng", f"t{seat}", seat=f"eng-{seat}@sw", hive=hive))
        names.append(name)
    ended = next(agent for agent in store.agents("sw") if agent.name == names[3])
    store.put_agent("sw", replace(ended, state="finished"))
    report = status.status_report(store, "sw", {"tasks": []})
    assert [agent["name"] for agent in report["agents"]] == names[:1]
    assert {agent.name for agent in store.agents("sw")} == set(names)


def test_status_raises_a_base_miss_as_a_finding(store: RedisStore) -> None:
    from types import SimpleNamespace
    from typing import cast

    from scripts.swarm import launch_check
    from scripts.tick.steps.claims import Runtime

    store.create(SwarmConfig("sw", "/repo", 1, 1))
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1")
    store.put_agent("sw", agent)
    found = {"base": {"expected": "package:engineer", "actual": "engineer"}}
    saved = launch_check.record(store, "sw", agent, found, 10, 60_000)
    runtime = cast(Runtime, SimpleNamespace(live_names=lambda: {agent.name}))
    report = status.status_report(store, "sw", {"tasks": []}, runtime=runtime)
    assert report["launch_checks"] == [saved]
    assert [f["id"].split("/")[1] for f in report["findings"]] == ["base"]
    assert report["findings"][0]["evidence"][0] == "agents engineer@a1b2c3-0001"


def test_status_reports_each_closed_failed_launch_pane_with_its_lines(store):
    store.create(SwarmConfig("sw", "/repo", 1, 1))
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "t1", started_at=10, pane_id="w1:p9")
    store_seed.record_launch(store, "sw", agent, "failed", "account not found")
    store.note_launch_pane("sw", agent.name, ["account not found", "$"])
    report = status.status_report(store, "sw", {"tasks": []})
    assert report["failed_launch_panes"] == [
        {
            "agent": agent.name,
            "task": "t1",
            "at": 10,
            "state": "failed",
            "error": "account not found",
            "pane_id": "w1:p9",
            "after": "",
            "head": "",
            "pane_lines": ["account not found", "$"],
        }
    ]
