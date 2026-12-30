import json
from argparse import Namespace
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import lanes
from scripts.inbox.store import InboxStore
from scripts.swarm import cli, master_retire
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig, SwarmError
from tests.store_double import StoreDouble
from tests.swarm import test_cli
from tests.swarm.test_tick import FakeLedger, FakeRuntime

env = test_cli.env
pytestmark = pytest.mark.unit
SLUG = "sw"
NOW = 1_800_000_000_000


def seeded() -> tuple[RedisStore, FakeLedger, FakeRuntime]:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=5, max_ci=0, max_agents=5))
    records = [AgentRecord(f"engineer-{n}", "eng", f"t{n}", started_at=n, seat=f"eng-{n}@sw") for n in range(5)]
    ledger = FakeLedger([{"id": a.task, "state": "claimed", "claimed_by": a.name, "rank": "normal"} for a in records])
    runtime = FakeRuntime()
    for agent in records:
        store.put_agent(SLUG, agent)
        runtime.live.add(agent.name)
    return store, ledger, runtime


def asks(store: RedisStore) -> list[Any]:
    inbox = InboxStore(store.redis)
    return [item for agent in store.agents(SLUG) for item in inbox.open_items(agent.name) if "Handoff v2" in item.text]


@pytest.mark.feature("forced-downscale")
def test_plain_command_changes_only_the_cap(
    env: Any, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    store.create(SwarmConfig(SLUG, "/repo", max_eng=5, max_ci=0, max_agents=5))
    monkeypatch.setattr(cli, "_master_or_operator", lambda *a, **kw: "operator")
    assert cli.main([SLUG, "downscale", "2"]) == 0
    assert store.config(SLUG).max_agents == 2
    assert json.loads(capsys.readouterr().out)["asked"] == []
    assert not master_retire.asked(store, SLUG, [a.name for a in store.agents(SLUG)])


@pytest.mark.parametrize("caller", ["operator", "master@a1b2c3-0001", "slave@a1b2c3-0001"])
@pytest.mark.feature("forced-downscale")
def test_authorized_command_reports_exactly_three_departures(
    env: Any, caller: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    if caller != "operator":
        store.drop_agent(SLUG, "engineer-0")
        store.put_agent(SLUG, AgentRecord(caller, caller.split("@")[0], "", seat=f"{caller.split('@')[0]}@sw"))
    monkeypatch.setattr(cli.clearance, "is_operator", lambda *a: caller == "operator")
    monkeypatch.setattr(downscale.slave_seats, "home_seat", lambda *a: "master@sw")
    monkeypatch.setattr(downscale, "LedgerClient", lambda: ledger)
    downscale.command(store, Namespace(slug=SLUG, name=caller, number=2, force=True))
    found = json.loads(capsys.readouterr().out)
    assert found["asked"] == ["engineer-4", "engineer-3", "engineer-2"]
    assert downscale.report(store, SLUG)["remaining"] == 3
    assert len(asks(store)) == 3


@pytest.mark.feature("forced-downscale")
def test_unauthorized_caller_cannot_change_the_cap() -> None:
    from scripts.swarm import downscale

    store, _, _ = seeded()
    with pytest.raises(SwarmError, match="requires"):
        downscale.command(store, Namespace(slug=SLUG, name="engineer-0", number=2, force=True))
    assert store.config(SLUG).max_agents == 5
    assert not asks(store)


@pytest.mark.feature("forced-downscale")
def test_waiting_then_rank_then_newest_with_experts_last(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    ledger.rows["t0"]["rank"] = "urgent"
    ledger.rows["t1"]["rank"] = "low"
    store.put_agent(SLUG, replace(store.agents_named(SLUG, ["engineer-4"])[0], lane="expert"))
    monkeypatch.setattr(downscale, "waiting", lambda *a: frozenset({"engineer-0"}))
    selected = downscale.select(store, SLUG, ledger.state(SLUG), NOW)
    assert [a.name for a in selected] == ["engineer-0", "engineer-1", "engineer-3", "engineer-2", "engineer-4"]


@pytest.mark.feature("forced-downscale")
def test_front_door_and_its_slave_are_counted_but_not_selected() -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    store.put_agent(SLUG, AgentRecord("master@1", "master", "", seat="master@sw"))
    store.put_agent(SLUG, AgentRecord("slave@1", "slave", "", seat="slave@sw"))
    assert lanes.swarm_room(store, SLUG, None)[0] == 7
    assert {a.lane for a in downscale.select(store, SLUG, ledger.state(SLUG), NOW)} == {"eng"}


@pytest.mark.feature("forced-downscale")
def test_pending_successor_counts_but_is_never_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    monkeypatch.setattr(lanes.time, "time", lambda: NOW / 1000)
    store.redis.hset(store.key(SLUG, "successor-admission:total"), "future", NOW)
    store.update(SLUG, max_agents=2)
    downscale.start(store, SLUG, 2, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    assert downscale.report(store, SLUG)["remaining"] == 4
    assert len(asks(store)) == 4
    assert all(item.address != "future" for item in asks(store))


@pytest.mark.feature("forced-downscale")
def test_two_ticks_ask_once_and_a_raised_cap_cancels_the_requests() -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    store.update(SLUG, max_agents=2)
    downscale.start(store, SLUG, 2, NOW)
    for at in (NOW, NOW + 1):
        downscale.reconcile(store, SLUG, ledger.state(SLUG), at)
    assert len(asks(store)) == 3
    store.update(SLUG, max_agents=3)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW + 2)
    assert downscale.report(store, SLUG)["remaining"] == 0
    assert not master_retire.asked(store, SLUG, [a.name for a in store.agents(SLUG)])


@pytest.mark.feature("forced-downscale")
def test_natural_departures_cancel_unneeded_requests() -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    store.update(SLUG, max_agents=2)
    downscale.start(store, SLUG, 2, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    for name in ("engineer-0", "engineer-1", "engineer-2"):
        store.drop_agent(SLUG, name)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW + 1)
    assert downscale.report(store, SLUG)["remaining"] == 0
    assert not master_retire.asked(store, SLUG, [a.name for a in store.agents(SLUG)])


@pytest.mark.feature("forced-downscale")
def test_deadline_keeps_worktree_and_stores_recovery_before_retirement(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    kept: list[str] = []
    monkeypatch.setattr(
        downscale, "preserve", lambda s, slug, a: kept.append(a.name) or {"worktree": "/kept", "pushed": False}
    )
    downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000 - 1, ledger, runtime)
    assert not runtime.killed
    downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000, ledger, runtime)
    assert kept == ["engineer-4"]
    assert runtime.killed == ["engineer-4"]
    assert "runtime" in store.handoff(SLUG, "t4").lower()
    assert "kept" in store.handoff(SLUG, "t4")
    assert ledger.rows["t4"]["state"] == "open"


@pytest.mark.feature("forced-downscale")
def test_unproven_preservation_does_not_end_the_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    monkeypatch.setattr(downscale, "preserve", lambda *a: {})
    downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000, ledger, runtime)
    assert not runtime.killed
    assert len(store.agents(SLUG)) == 5


@pytest.mark.feature("forced-downscale")
def test_a_new_forced_request_gets_its_own_deadline() -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    downscale.start(store, SLUG, 4, NOW + 24 * 60_000)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW + 24 * 60_000)
    assert downscale.requests(store, SLUG)["engineer-4"]["at"] == NOW + 24 * 60_000
    assert not runtime.killed


@pytest.mark.feature("forced-downscale")
def test_cap_raise_while_writing_recovery_prevents_retirement(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    monkeypatch.setattr(downscale, "preserve", lambda *a: {"worktree": "/kept", "pushed": False})
    monkeypatch.setattr(downscale, "recover", lambda *a: store.update(SLUG, max_agents=5))
    downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000, ledger, runtime)
    assert not runtime.killed
    assert ledger.rows["t4"]["state"] == "claimed"


@pytest.mark.feature("forced-downscale")
def test_replacement_during_preservation_is_not_retired(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, runtime = seeded()
    store.update(SLUG, max_agents=4)
    downscale.start(store, SLUG, 4, NOW)
    downscale.reconcile(store, SLUG, ledger.state(SLUG), NOW)
    old = store.agents_named(SLUG, ["engineer-4"])[0]

    def preserve(*args: Any) -> dict[str, Any]:
        replacement = replace(old, started_at=NOW + 1, generation=2, execution_id="replacement")
        monkeypatch.setattr(store, "agents_named", lambda *a: [replacement])
        return {"worktree": "/kept", "pushed": False}

    monkeypatch.setattr(downscale, "preserve", preserve)
    downscale.run(store, SLUG, ledger.state(SLUG), NOW + 25 * 60_000, ledger, runtime)
    assert not runtime.killed
    assert not store.handoff(SLUG, "t4")


@pytest.mark.feature("forced-downscale")
def test_recovery_replaces_an_old_same_name_handoff() -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    agent = store.agents_named(SLUG, ["engineer-4"])[0]
    store.put_handoff(SLUG, "t4", "obsolete", envelope={"agent": agent.name, "time": "1970-01-01T00:00:00+00:00"})
    downscale.recover(store, SLUG, agent, ledger.rows["t4"], {"worktree": "/kept", "head": "abc", "pushed": False}, NOW)
    assert store.handoff(SLUG, "t4") != "obsolete"
    built = store.handoff_envelope(SLUG, "t4")
    assert built is not None
    assert built["recovery"]["started_at"] == agent.started_at
    assert built["recovery"]["generation"] == agent.generation
    assert built["worktree"] == "/kept"


@pytest.mark.feature("forced-downscale")
def test_expert_worktree_is_preserved_without_losing_its_mission(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import downscale

    store, _, _ = seeded()
    expert = replace(store.agents_named(SLUG, ["engineer-4"])[0], lane="expert")
    monkeypatch.setattr(downscale.downscale_work.snapshot, "worktrees", lambda *a: {expert.name: str(tmp_path)})
    monkeypatch.setattr(
        downscale.downscale_work.subprocess, "run", lambda *a, **kw: Namespace(returncode=0, stdout="abc\n")
    )
    kept = downscale.preserve(store, SLUG, expert)
    assert kept["worktree"] == str(tmp_path)
    assert kept["head"] == "abc"


@pytest.mark.feature("forced-downscale")
def test_remote_preservation_requires_a_fresh_matching_host_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import reports
    from scripts.swarm import downscale

    store, _, _ = seeded()
    agent = replace(store.agents_named(SLUG, ["engineer-4"])[0], execution_id="remote", generation=3)
    report: dict[str, Any] = {
        "observed_at": NOW,
        "executions": {
            "remote": {
                "slug": SLUG,
                "name": agent.name,
                "generation": 3,
                "work": {"worktree": "/remote/kept", "head": "abc", "branch": "feature"},
            }
        },
    }
    monkeypatch.setattr(reports, "workspace_host", lambda *a: "remote-host")
    monkeypatch.setattr(reports.Reports, "read", lambda *a: report)
    monkeypatch.setattr(downscale.time, "time", lambda: NOW / 1000)
    assert downscale.preserve(store, SLUG, agent)["head"] == "abc"
    report["executions"]["remote"]["generation"] = 2
    assert not downscale.preserve(store, SLUG, agent)
    report["executions"]["remote"]["generation"] = 3
    report["observed_at"] = NOW - 120_000
    assert not downscale.preserve(store, SLUG, agent)


@pytest.mark.feature("forced-downscale")
def test_active_work_during_a_checked_wait_keeps_normal_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    ledger.rows["t0"]["rank"] = "urgent"
    monkeypatch.setattr(
        downscale.idle,
        "waits",
        lambda *a: {"engineer-0": {"on": [{"kind": "checks"}], "until": NOW + 1000, "at": NOW - 1000}},
    )
    downscale.idle.beat(store.redis, SLUG, "engineer-0", downscale.idle.WORKING, NOW)
    assert downscale.select(store, SLUG, ledger.state(SLUG), NOW)[-1].name == "engineer-0"


@pytest.mark.feature("forced-downscale")
def test_a_wait_declared_after_the_last_work_heartbeat_is_prioritized(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import downscale

    store, ledger, _ = seeded()
    ledger.rows["t0"]["rank"] = "urgent"
    downscale.idle.beat(store.redis, SLUG, "engineer-0", downscale.idle.WORKING, NOW - 2000)
    monkeypatch.setattr(
        downscale.idle,
        "waits",
        lambda *a: {"engineer-0": {"on": [{"kind": "checks"}], "until": NOW + 1000, "at": NOW - 1000}},
    )
    assert downscale.select(store, SLUG, ledger.state(SLUG), NOW)[0].name == "engineer-0"
