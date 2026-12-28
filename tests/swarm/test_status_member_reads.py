"""The swarm status command reads the hive member records once per run and prints the same text."""

import json
import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events import state
from scripts.feature_checks import refused_links_once
from scripts.gates import catalog, modes, progress
from scripts.hive import auth, fold, registry
from scripts.routing import master_account
from scripts.storage.errors import NotPermitted
from scripts.swarm import (
    agent_reads,
    capacity,
    cli,
    commands,
    fresh_proof,
    hash_pages,
    idle,
    ledger_events,
    model_pick,
    stale_nudge,
    status,
)
from scripts.swarm.execution import ExecutionRegistry
from scripts.swarm.health import merge_stall, rows, verdicts
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_status_batched_reads import opened, started
from tests.swarm.test_tick import FakeLedger

pytestmark = pytest.mark.unit

NOW_S = 1_800_000_000
NOW_MS = NOW_S * 1000
MINUTE_MS = 60_000
LAB = "https://github.com/the-cloud-clockwork/agentihooks/runs/123"
EXPECTED = """\
swarm@a1b2c3  sw  running  eng 40  ci 0  plan 1  review 0  max agents 50  masters step 0  scaling auto  focus weight 50  lane weights 60,20,20  effort medium to high  master model MODEL  repo agentihooks
gate modes  GATE MODES
tasks  open 0  claimed 6  blocked 0  pr 0  done 0
spawns last hour  none
Critical path: 1 tasks (t0)
Parallel width: 6 tasks; engineer width: 6
Dependency limits for remaining tasks; territories and agent caps may reduce concurrency.
quota capacity has not been observed
hive-jr63  admission room 0  missing telemetry: no fresh headroom reading
hive-k7m2  admission room 0  missing telemetry: no fresh headroom reading
binding limit hive admission, room 0: hive-jr63 missing telemetry: no fresh headroom reading; hive-k7m2 missing telemetry: no fresh headroom reading
bottleneck not measured yet: the metrics sink is off or no tick has run
top stages not measured yet: the metrics sink is off or no tick has run
Top bottleneck none; trend unknown; measured never; last action none recorded
snapshots  no automatic snapshot yet  every 30 min
master affinity  desired auto  live none
Agent\tLane\tHarness\tProfile\tModel\tAccount\tPane\tTask\tState\tConversation\tPush inbox\tNative terminal\tModel source\tConfidence\tHive\tWait
engineer@a1b2c3-0001\teng\t\tunknown\tunknown\t-\t\tt0\tworking\t-\tno\tno\t-\t-\t-\t-
engineer@a1b2c3-0002\teng\t\tunknown\tunknown\t-\t\tt1\tworking\t-\tno\tno\t-\t-\thive-jr63\tlab https://github.com/the-cloud-clockwork/agentihooks/runs/123
engineer@a1b2c3-0003\teng\t\tunknown\tunknown\t-\t\tt2\tworking\t-\tno\tno\t-\t-\thive-k7m2\tbare
engineer@a1b2c3-0004\teng\t\tunknown\tunknown\t-\t\tt3\tworking\t-\tno\tno\t-\t-\tunnamed hive\t-
engineer@a1b2c3-0005\teng\t\tunknown\tunknown\t-\t\tt4\tworking\t-\tno\tno\t-\t-\tunnamed hive\t-
engineer@a1b2c3-0006\teng\t\tunknown\tunknown\t-\t\tt5\tworking\t-\tno\tno\t-\t-\tunnamed hive\t-
hive join  engineer@a1b2c3-0002\tcomplete\tmisses=none\theartbeat=3001
hive join  engineer@a1b2c3-0003\tcomplete\tmisses=none\theartbeat=3002
hive join  engineer@a1b2c3-0004\tcomplete\tmisses=none\theartbeat=3003
hive join  engineer@a1b2c3-0005\tcomplete\tmisses=none\theartbeat=3004
hive join  engineer@a1b2c3-0006\tcomplete\tmisses=none\theartbeat=3005
findings  ceremony 1  stale claim 1
"""


def swarm(monkeypatch: pytest.MonkeyPatch, count: int, age_s: int = 0) -> RedisStore:
    """A swarm seen from a host that is no hive member, with ``count`` agents started ``age_s`` ago over seven hives and
    two waits."""
    for name in ("AGENTIHOOKS_HIVE_ID", "AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_REDIS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(time, "time", lambda: float(NOW_S - age_s))
    store = opened()
    store.update("sw", code="a1b2c3")
    agents = [started(store, number) for number in range(count)]
    monkeypatch.setattr(time, "time", lambda: float(NOW_S))
    for hive, name in (("m1", "hive-jr63"), ("m2", "hive-k7m2")):
        registry.update(store.redis, hive, [f"name={name}"])
        registry.beat(store.redis, hive, {"heartbeat_at": NOW_MS, "beat_at": NOW_MS})
    store.names.alias("sw-eng-90", agents[1].name)
    on = {"kind": "lab", "target": LAB}
    idle.declare_wait(store.redis, "sw", "sw-eng-90", NOW_MS + 600_000, "lab grade", NOW_MS, on=on)
    idle.declare_wait(store.redis, "sw", agents[2].name, NOW_MS + 600_000, "a short pause", NOW_MS)
    rows = [{"id": agent.task, "state": "claimed", "claimed_by": agent.name} for agent in agents]
    seen = {"repo": "", "queue": 0, "merged": 0, "failed": "none observed", "at": NOW_MS}
    no_accounts: list[Any] = []
    monkeypatch.setattr(merge_stall, "observe", lambda repo, at: seen)
    monkeypatch.setattr(capacity, "accounts", lambda *_, **__: no_accounts)
    monkeypatch.setattr(commands, "hive_id", lambda: "")
    monkeypatch.setattr(cli, "LedgerClient", lambda: FakeLedger(rows))
    monkeypatch.setattr(status.HerdrRuntime, "live_names", lambda _: {agent.name for agent in agents})
    return store


@pytest.fixture
def member_reads(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """One entry per read of the hive member records."""
    asked: list[Any] = []
    real = auth.members

    def members(client: Any) -> dict[str, dict[str, Any]]:
        asked.append(client)
        return real(client)

    monkeypatch.setattr(auth, "members", members)
    return asked


@pytest.mark.feature("swarm-status-reads-members-once")
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("count", [3, 9])
def test_one_status_run_reads_the_hive_members_once_for_every_agent(
    monkeypatch: pytest.MonkeyPatch, member_reads: list[Any], count: int, as_json: bool
) -> None:
    store = swarm(monkeypatch, count)
    asked = SimpleNamespace(slug="sw", json=as_json)
    member_reads.clear()
    cli.cmd_status(store, asked)
    assert len(member_reads) == 1
    cli.cmd_status(store, asked)
    assert len(member_reads) == 2


@pytest.mark.feature("swarm-status-asks-refused-links-once")
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_one_status_run_asks_a_store_that_refuses_the_member_links_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    store = swarm(monkeypatch, 3)
    auth.link(store.redis, {"m2": "m1"})
    asked: list[Any] = []

    def refused(client: Any) -> dict[str, str]:
        asked.append(client)
        threading.Event().wait(0.2)
        raise NotPermitted("no permission to read the links")

    monkeypatch.setattr(auth, "parts", refused)
    given = SimpleNamespace(slug="sw", json=as_json)
    cli.cmd_status(store, given)
    assert asked == [store.redis]
    shown = capsys.readouterr().out
    assert "hive-jr63" in shown
    assert "hive-k7m2" in shown
    cli.cmd_status(store, given)
    assert asked == [store.redis] * 2


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_the_registered_check_passes_and_fails_once_a_refusal_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["status-asks-refused-links-once"]
    assert check is refused_links_once.once
    assert check()

    def forgetful(client: Any, _hives: Any) -> dict[str, str]:
        try:
            return auth.parts(client)
        except state.refused():
            return {}

    monkeypatch.setattr(fold, "owners", forgetful)
    assert not check()


@pytest.mark.feature("swarm-status-text-batched-agent-reads")
def test_plain_status_over_forty_agents_makes_no_more_requests_than_over_ten() -> None:
    made: dict[int, int] = {}
    for count in (10, 40):
        with pytest.MonkeyPatch.context() as patched:
            store = swarm(patched, count)
            asked = SimpleNamespace(slug="sw", json=False)
            cli.cmd_status(store, asked)
            server: Any = cast(Any, store.redis).server
            before = server.requests
            cli.cmd_status(store, asked)
            made[count] = server.requests - before
    print("store requests of one plain status by agents", made)
    assert made[40] == made[10]


@pytest.mark.feature("swarm-status-lists-agents-once")
def test_one_plain_status_run_lists_each_swarms_agents_once(monkeypatch: pytest.MonkeyPatch) -> None:
    store = swarm(monkeypatch, 6)
    store.create(SwarmConfig("empty", "agentihooks", 1, 0))
    listed: list[str] = []
    real = ExecutionRegistry.agents

    def agents(registered: ExecutionRegistry, slug: str) -> list[AgentRecord]:
        listed.append(slug)
        return real(registered, slug)

    monkeypatch.setattr(ExecutionRegistry, "agents", agents)
    asked = SimpleNamespace(slug="sw", json=False)
    cli.cmd_status(store, asked)
    assert sorted(listed) == ["empty", "sw"]
    cli.cmd_status(store, asked)
    assert sorted(listed) == ["empty", "empty", "sw", "sw"]


@pytest.mark.feature("swarm-status-lists-agents-once")
def test_agents_are_listed_afresh_outside_a_status_run(monkeypatch: pytest.MonkeyPatch) -> None:
    store = swarm(monkeypatch, 3)
    with agent_reads.one_listing():
        shown = store.agents("sw")
        shown.clear()
        store.drop_agent("sw", store.execution_registry.agents("sw")[0].name)
        assert len(store.agents("sw")) == 3
    assert len(store.agents("sw")) == 2


@pytest.mark.feature("swarm-status-first-reads-together")
def test_one_plain_status_run_reads_each_heavy_hash_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = swarm(monkeypatch, 3)
    missed = {"profile": {"expected": "frontend", "actual": "master", "reason": {}}}
    report = {"agent": "engineer@a1b2c3-0001", "task": "t0", "at": NOW_MS, "state": "failed", "elapsed_ms": 9}
    key = store.key("sw", "launch-check-reports")
    store.redis.hset(key, "t0", json.dumps({**report, "misses": missed}))
    store.redis.hset(key, "unrelated", json.dumps({**report, "agent": "gone", "task": "unrelated", "misses": missed}))
    scanned: list[str] = []
    picked: list[list[str]] = []
    fields, select = hash_pages.fields, hash_pages.picked

    def counted(client: Any, key: str, *given: Any) -> dict[Any, Any]:
        scanned.append(key)
        return fields(client, key, *given)

    def wanted(client: Any, name: str, names: Any) -> dict[Any, Any]:
        tasks = list(names)
        if name == key:
            picked.append(tasks)
        return select(client, name, tasks)

    monkeypatch.setattr(hash_pages, "fields", counted)
    monkeypatch.setattr(hash_pages, "picked", wanted)
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    assert scanned.count(key) == 0
    assert picked and all(set(tasks) == {"t0", "t1", "t2"} for tasks in picked)
    shown = capsys.readouterr().out
    assert "launch  engineer@a1b2c3-0001  failed  9ms\n  profile  enforced  expected frontend; observed master" in shown
    assert "launch check 1" in shown
    assert "launch  gone" not in shown


@pytest.mark.feature("swarm-status-first-reads-together")
def test_one_plain_status_run_looks_the_live_masters_up_once(monkeypatch: pytest.MonkeyPatch) -> None:
    store = swarm(monkeypatch, 3)
    looked: list[Any] = []

    def live(environ: Any) -> tuple[master_account.MasterAccount, ...]:
        looked.append(environ)
        return (master_account.MasterAccount("claude", "one"),)

    def accounts(environ: Any, *_: Any, **__: Any) -> list[Any]:
        master_account.load_live(environ)
        master_account.load_live(environ)
        return []

    monkeypatch.setattr(master_account, "_live", live)
    monkeypatch.setattr(capacity, "accounts", accounts)
    asked = SimpleNamespace(slug="sw", json=False)
    cli.cmd_status(store, asked)
    assert len(looked) == 1
    cli.cmd_status(store, asked)
    assert len(looked) == 2


@pytest.mark.feature("swarm-status-first-reads-together")
def test_the_pull_view_and_the_launches_are_read_while_the_admission_read_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = swarm(monkeypatch, 3)
    viewed, launched = threading.Event(), threading.Event()
    tick_view, launches, admission = ledger_events.tick_view, RedisStore.launches, cli.hive_admission
    waited: list[bool] = []

    def view(*given: Any) -> Any:
        viewed.set()
        return tick_view(*given)

    def rows(held: RedisStore, *given: Any) -> list[dict[str, Any]]:
        launched.set()
        return launches(held, *given)

    def slow(*given: Any) -> dict[str, Any]:
        waited.extend([viewed.wait(10), launched.wait(10)])
        return admission(*given)

    monkeypatch.setattr(ledger_events, "tick_view", view)
    monkeypatch.setattr(RedisStore, "launches", rows)
    monkeypatch.setattr(cli, "hive_admission", slow)
    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))
    assert waited == [True, True]


def stale(number: int) -> Finding:
    return Finding(
        "stale claim", f"eng-{number}@sw", "no change for 40 minutes", (f"task t{number}",), "30 minutes", 40
    )


@pytest.mark.feature("swarm-findings-one-write")
def test_changed_findings_are_saved_in_one_store_request() -> None:
    store = opened()
    held = verdicts.VerdictStore(store.redis, store.key("sw", "findings"))
    server: Any = cast(Any, store.redis).server
    made: dict[int, int] = {}
    for count in (2, 30):
        store.redis.delete(held.key)
        before = server.requests
        shown = held.visible([stale(number) for number in range(count)], NOW_MS, MINUTE_MS)
        made[count] = server.requests - before
        assert [row["subject"] for row in shown] == [f"eng-{number}@sw" for number in range(count)]
    assert made[30] == made[2]
    saved = store.redis.hgetall(held.key)
    assert set(saved) == {stale(number).id for number in range(30)}

    kept = saved[stale(3).id]
    before = server.requests
    again = held.visible([stale(number) for number in range(30)], NOW_MS + MINUTE_MS, MINUTE_MS)
    assert server.requests - before == made[30] - 1
    assert {row["seen_at"] for row in again} == {NOW_MS}
    assert store.redis.hget(held.key, stale(3).id) == kept


class Scanned(list[dict[str, Any]]):
    """Events that count how often they are gone through from the first."""

    scans = 0

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self.scans += 1
        return super().__iter__()


@pytest.mark.feature("swarm-health-finding-rows")
def test_the_events_are_gone_through_as_often_for_many_findings_as_for_two() -> None:
    made: dict[int, int] = {}
    for count in (2, 30):
        events = Scanned(
            {"kind": "comment added", "target": f"tasks/t{number}", "by": f"eng-{number}@sw", "at": NOW_MS + number}
            for number in range(count)
        )
        found = rows.attach([stale(number) for number in range(count)], events, {}, [])
        assert [finding.rows_total for finding in found] == [1] * count
        made[count] = events.scans
    assert made[30] == made[2]


@pytest.mark.feature("swarm-status-reads-members-once")
def test_plain_status_prints_every_line_for_agents_on_several_hives(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = swarm(monkeypatch, 6, age_s=3 * 3600)
    names = [f"engineer@a1b2c3-000{number}" for number in range(1, 7)]
    marks = progress.Progress(store.redis, "sw")
    marks.outcome(names[0], "commit", NOW_MS - 50 * MINUTE_MS)
    marks.outcome(names[3], "commit", NOW_MS - 5 * MINUTE_MS)
    for _ in range(40):
        marks.talk(names[3])
    store.redis.set(idle.key("sw", stale_nudge.LAST, names[0]), NOW_MS - 9 * MINUTE_MS)
    for name in names:
        store.redis.set(store.key("sw", "pane-state", name), "working")
    config: Any = store.config("sw")
    shown_modes = "  ".join(f"{name}={modes.label(mode)}" for name, mode in catalog.current(config.gates).items())
    capsys.readouterr()

    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))

    shown = capsys.readouterr().out
    shown = shown.replace(shown_modes, "GATE MODES")
    shown = shown.replace(f"master model {model_pick.master_model(config, 'claude')}", "master model MODEL")
    assert shown == EXPECTED
