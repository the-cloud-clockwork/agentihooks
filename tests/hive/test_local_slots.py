from types import SimpleNamespace
from typing import Any

import pytest

from scripts import terminate_agent
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord, SwarmConfig
from tests.hive.test_controller_launch import setup as setup


def session(name, target="claude", status="alive"):
    return SimpleNamespace(name=name, target=target, status=status)


def test_live_processes_from_other_swarms_and_harnesses_consume_local_slots(setup, monkeypatch):
    rows = [
        session("engineer@aaaaaa-0001"),
        session("engineer@bbbbbb-0001", "codex"),
        session("ci@bbbbbb-0002", "codex"),
        session("planner@bbbbbb-0003"),
        session("dispatcher@bbbbbb-0004"),
    ]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    assert local_slots.running(setup.store, setup.config.slug, "task") == 5
    assert local_slots.held(setup.store, "workstation", setup.config.slug, "task") == 5
    assert local_slots.claim(setup.store, "workstation", setup.config.slug, "task", "new", 5) == 5
    assert setup.store.redis.hgetall(local_slots.key("workstation")) == {}


def test_processes_and_swarm_records_count_once_and_masters_do_not_consume_slots(setup, monkeypatch):
    setup.store.create(SwarmConfig("doctor", "agentihooks", 1, 1))
    setup.store.put_agent("doctor", AgentRecord("engineer@bbbbbb-0001", "eng", "other"))
    setup.store.put_agent(setup.config.slug, AgentRecord("engineer@aaaaaa-0001", "eng", "task"))
    rows = [
        session("engineer@bbbbbb-0001", "codex"),
        session("engineer@bbbbbb-0001", "codex"),
        session("engineer@aaaaaa-0001"),
        session("master@bbbbbb-0002"),
        session(""),
    ]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    assert local_slots.running(setup.store, setup.config.slug, "task") == 1
    assert local_slots.held(setup.store, "workstation", setup.config.slug, "task") == 1


def test_an_unregistered_local_lane_process_still_consumes_a_slot(setup, monkeypatch):
    rows = [session("engineer@bbbbbb-0001", "codex", "unregistered")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    assert local_slots.running(setup.store, setup.config.slug, "task") == 1


def test_agents_recorded_on_this_hive_consume_local_slots_but_remote_hives_do_not(setup, monkeypatch):
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    rows = [
        AgentRecord("local", "ci", "other", hive="workstation"),
        AgentRecord("remote", "eng", "remote", hive="anton"),
        AgentRecord("ended", "eng", "old", state="ended"),
    ]
    monkeypatch.setattr(setup.store, "agents", lambda _: rows)
    assert local_slots.running(setup.store, setup.config.slug, "task") == 1


def test_a_process_absorbs_its_pending_slot_before_the_swarm_record_arrives(setup, monkeypatch):
    from scripts.swarm import lease

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session("engineer@bbbbbb-0001", "codex")])
    setup.store.redis.hset(local_slots.key("workstation"), "doctor/engineer@bbbbbb-0001", lease.now_ms(setup.store))
    assert local_slots.held(setup.store, "workstation", setup.config.slug, "task") == 1


def test_root_hive_reports_all_local_lane_processes_against_its_limit(setup, monkeypatch):
    from scripts.hive import launch
    from scripts.swarm import commands
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session("engineer@bbbbbb-0001", "codex")])
    write_hive(setup, id="workstation", ui="yes", max_agents=1)
    root = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "workstation")
    assert root["agents"] == 1
    assert root["room"] == 0
    assert "max agents" in root["refusal"]


def test_a_hive_with_limit_two_two_masters_and_one_worker_admits_one_more_worker(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import launch
    from scripts.swarm import commands
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    rows = [session("master 1 · fixture"), session("master-bbbbbb-0002"), session("engineer@bbbbbb-0003")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    write_hive(setup, id="workstation", ui="yes", max_agents=2)
    root = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "workstation")
    assert (root["agents"], root["room"]) == (1, 1)
    assert local_slots.claim(setup.store, "workstation", setup.config.slug, "task", "engineer@bbbbbb-0004", 2) == 1
    assert "fixture/engineer@bbbbbb-0004" in setup.store.redis.hgetall(local_slots.key("workstation"))


@pytest.mark.feature("hive-worker-count-excludes-slave-seat")
def test_a_hive_with_limit_two_one_ci_agent_and_one_slave_admits_one_more_eng_agent(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import launch
    from scripts.swarm import commands
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    rows = [session("ci@bbbbbb-0001"), session("slave@bbbbbb-0002"), session("slave-bbbbbb-0003")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    slug = setup.config.slug
    slave = AgentRecord(
        setup.store.next_name(slug, "slave"), "slave", "slave", seat=f"slave@{slug}", hive="workstation"
    )
    setup.store.start_execution(slug, slave)
    write_hive(setup, id="workstation", ui="yes", max_agents=2)
    root = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "workstation")
    assert (root["agents"], root["room"]) == (1, 1)
    assert local_slots.claim(setup.store, "workstation", setup.config.slug, "task", "engineer@bbbbbb-0004", 2) == 1
    assert "fixture/engineer@bbbbbb-0004" in setup.store.redis.hgetall(local_slots.key("workstation"))


@pytest.mark.feature("hive-worker-count-excludes-slave-seat")
def test_a_remote_hive_reporting_a_slave_session_counts_only_its_ci_agent(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from scripts.hive import launch, registry
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    write_hive(setup, max_agents=2)
    started = [
        setup.store.start_execution(
            setup.config.slug,
            AgentRecord(
                setup.store.next_name(setup.config.slug, lane),
                lane,
                lane,
                seat=f"{lane}@{setup.config.slug}",
                state=state,
                harness="claude",
                account="account",
                hive="remote",
                runtime_target={"host_id": "remote"},
            ),
        )
        for lane, state in (("ci", "starting"), ("slave", "working"))
    ]
    seen = [agent.execution_id for agent in started]
    report = {"claude:account": 2, "_executions": {"claude:account": seen}}
    setup.store.redis.set(f"{registry.key('remote')}:sessions", json.dumps(report))
    remote = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "remote")
    assert (remote["agents"], remote["room"]) == (1, 1)


def test_whole_machine_occupancy_includes_pending_claims_without_excluding_any_task(setup, monkeypatch):
    from scripts.swarm import lease

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session("engineer@bbbbbb-0001", "codex")])
    setup.store.put_agent(setup.config.slug, AgentRecord("ended", "eng", "old", state="ended"))
    setup.store.redis.hset(local_slots.key("workstation"), "doctor/pending", lease.now_ms(setup.store))
    assert local_slots.occupancy(setup.store, "workstation") == (1, 2)


def test_one_live_worker_absorbs_its_claim_among_several_local_workers(setup, monkeypatch):
    from scripts.swarm import lease

    rows = [session("engineer@bbbbbb-0001", "codex"), session("ci@cccccc-0001")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    setup.store.redis.hset(local_slots.key("workstation"), "doctor/engineer@bbbbbb-0001", lease.now_ms(setup.store))
    assert local_slots.held(setup.store, "workstation", setup.config.slug, "task") == 2


def test_root_hive_room_includes_pending_claims_before_any_process_exists(setup, monkeypatch):
    from scripts.hive import launch
    from scripts.swarm import commands
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    write_hive(setup, id="workstation", ui="yes", max_agents=1)
    local_slots.claim(setup.store, "workstation", setup.config.slug, "other", "pending", 1)
    hives = {row["id"]: row for row in launch.loaded_hives(setup.store)}
    assert hives["workstation"]["agents"] == 0
    assert hives["workstation"]["room"] == 0
    assert hives["remote"]["room"] == 3


def test_each_loaded_hive_names_its_admission_limit_and_live_hives_drop_stale_ones(setup, monkeypatch):
    from scripts.hive import launch, registry
    from scripts.swarm import commands, lease
    from tests.hive.test_controller_launch import write_hive

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session("engineer@bbbbbb-0001", "codex")])
    write_hive(setup, id="workstation", ui="yes", max_agents=1)
    real = lease.now_ms(setup.store)
    write_hive(setup, id="stale", heartbeat_at=real - 2 * registry.LIVE_MS)
    monkeypatch.setattr(lease, "now_ms", lambda found: real if found is setup.store else 0)
    hives = {row["id"]: row for row in launch.loaded_hives(setup.store)}
    assert hives["remote"]["limit"] == (
        "ram: 22550 of 100000 MB available, 850 MB per agent, fits 3 more under the 80 percent line"
    )
    assert hives["workstation"]["limit"] == "max agents: 1 of 1 agents on the hive, fits 0 more"
    assert sorted(row["id"] for row in launch.live_hives(setup.store)) == ["remote", "workstation"]


def test_each_claim_journals_the_agent_names_it_counted(setup, monkeypatch, capsys):
    from scripts.swarm import lease

    rows = [session("engineer@bbbbbb-0001", "codex"), session("ci@cccccc-0001")]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: rows)
    setup.store.redis.hset(local_slots.key("workstation"), "doctor/pending", lease.now_ms(setup.store))
    slug = setup.config.slug
    assert local_slots.claim(setup.store, "workstation", slug, "task", "new", 6) == 3
    assert local_slots.claim(setup.store, "workstation", slug, "other", "late", 3) == 4
    assert capsys.readouterr().out.splitlines() == [
        f"{slug}: local slot claim new for task on workstation counted 3 of 6: "
        "ci@cccccc-0001, doctor/pending, engineer@bbbbbb-0001",
        f"{slug}: local slot claim late for other on workstation counted 4 of 3: "
        f"ci@cccccc-0001, doctor/pending, engineer@bbbbbb-0001, {slug}/new",
    ]


def test_the_claim_line_is_flushed_so_the_journal_keeps_it_at_the_claim(setup, monkeypatch):
    printed = []
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(local_slots, "print", lambda *args, **kwargs: printed.append(kwargs), raising=False)
    local_slots.claim(setup.store, "workstation", setup.config.slug, "task", "new", 6)
    assert printed == [{"flush": True}]


def test_a_hive_at_its_cap_launches_nothing_when_its_session_report_misses_recorded_agents(setup, monkeypatch):
    import json

    from scripts.hive import launch, placement, registry
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    setup.store.create(SwarmConfig("doctor", "agentihooks", 1, 1))
    rows = [
        (setup.config.slug, "eng", "pinned", "working"),
        (setup.config.slug, "ci", "free", "starting"),
        ("doctor", "eng", "other", "retiring"),
        ("doctor", "master", "master", "working"),
        ("doctor", "eng", "gone", "ended"),
    ]
    started = [
        setup.store.start_execution(
            slug,
            AgentRecord(
                setup.store.next_name(slug, lane),
                lane,
                task,
                seat=f"{lane}-{index + 1}@{slug}",
                state=state,
                harness="claude",
                account="account",
                hive="remote",
                runtime_target={"host_id": "remote"},
            ),
        )
        for index, (slug, lane, task, state) in enumerate(rows)
    ]
    seen = [agent.execution_id for agent in started[:2]]
    report = {"claude:account": 3, "interactive:claude:account": 3, "_executions": {"claude:account": seen}}
    setup.store.redis.set(f"{registry.key('remote')}:sessions", json.dumps(report))
    remote = next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "remote")
    assert remote["agents"] == 3
    assert remote["room"] == 0
    assert "max agents" in remote["refusal"]
    assert setup.launcher.select(setup.config, "eng", {"id": "task"}) == placement.Wait(
        "no hive for eng has room: remote max agents: 3 of 3 agents on the hive, fits 0 more"
    )


def _remote_agents(
    setup: Any, monkeypatch: pytest.MonkeyPatch, states: list[str], report: dict[str, int], account: str = "account"
) -> int:
    import json

    from scripts.hive import launch, registry
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    for index, state in enumerate(states):
        setup.store.start_execution(
            setup.config.slug,
            AgentRecord(
                setup.store.next_name(setup.config.slug, "eng"),
                "eng",
                f"task-{index}",
                seat=f"eng-{index + 1}@{setup.config.slug}",
                state=state,
                harness="claude",
                account=account,
                hive="remote",
                runtime_target={"host_id": "remote"},
            ),
        )
    setup.store.redis.set(f"{registry.key('remote')}:sessions", json.dumps(report))
    return next(hive for hive in launch.loaded_hives(setup.store) if hive["id"] == "remote")["agents"]


def test_finished_and_ended_agents_do_not_count_on_their_hive(setup, monkeypatch):
    assert _remote_agents(setup, monkeypatch, ["working", "finished", "ended"], {}) == 1


@pytest.mark.feature("seat-reservation-release")
@pytest.mark.parametrize("state", ["finished", "ended"])
def test_a_terminal_record_releases_its_local_place_while_its_process_is_still_scanned(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    name = "engineer@bbbbbb-0001"
    setup.store.put_agent(setup.config.slug, AgentRecord(name, "eng", "old", state=state))
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session(name)])
    assert local_slots.occupancy(setup.store, "workstation") == (0, 0)
    assert local_slots.claim(setup.store, "workstation", setup.config.slug, "new", "next", 1) == 0


@pytest.mark.feature("seat-reservation-release")
def test_retrying_its_own_pending_local_claim_keeps_the_last_slot_and_refuses_another_agent(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    slug = setup.config.slug
    assert local_slots.claim(setup.store, "workstation", slug, "task", "self", 1) == 0
    assert local_slots.claim(setup.store, "workstation", slug, "task", "self", 1) == 0
    assert set(setup.store.redis.hgetall(local_slots.key("workstation"))) == {f"{slug}/self"}
    assert local_slots.claim(setup.store, "workstation", slug, "other", "other", 1) == 1
    assert set(setup.store.redis.hgetall(local_slots.key("workstation"))) == {f"{slug}/self"}


def test_each_unreported_live_agent_adds_to_the_processes_its_hive_reports(setup, monkeypatch):
    states = ["launching", "working", "suspect", "retiring"]
    assert _remote_agents(setup, monkeypatch, states, {"codex:other": 2}) == 5


@pytest.mark.parametrize(("account", "reported"), [("one-x", "claude:one_x"), ("one_x", "claude:one-x")])
def test_an_unreported_agent_is_claimed_by_its_hive_process_under_either_account_spelling(
    setup: Any, monkeypatch: pytest.MonkeyPatch, account: str, reported: str
) -> None:
    assert _remote_agents(setup, monkeypatch, ["working"], {reported: 1}, account) == 1


def test_running_and_held_reuse_one_fleet_scan_through_a_shared_cache(setup, monkeypatch):
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    scans: list[str] = []
    original = setup.store.agents

    def counting(slug: str) -> list[AgentRecord]:
        scans.append(slug)
        return original(slug)

    monkeypatch.setattr(setup.store, "agents", counting)
    cache = local_slots.PassCache()
    local_slots.running(setup.store, setup.config.slug, "task", cache)
    local_slots.held(setup.store, "workstation", setup.config.slug, "task", cache)
    assert len(scans) == 1
    scans.clear()
    local_slots.running(setup.store, setup.config.slug, "task")
    local_slots.held(setup.store, "workstation", setup.config.slug, "task")
    assert len(scans) == 2
