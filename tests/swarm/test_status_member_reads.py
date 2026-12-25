"""The swarm status command reads the hive member records once per run and prints the same text."""

import time
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.gates import catalog, modes, progress
from scripts.hive import auth, registry
from scripts.swarm import capacity, cli, commands, idle, model_pick, stale_nudge, status
from scripts.swarm.health import merge_stall
from scripts.swarm.store import RedisStore
from tests.swarm.test_status_batched_reads import opened, started
from tests.swarm.test_tick import FakeLedger

pytestmark = pytest.mark.unit

NOW_S = 1_800_000_000
NOW_MS = NOW_S * 1000
MINUTE_MS = 60_000
LAB = "https://github.com/the-cloud-clockwork/agentihooks/runs/123"
EXPECTED = """\
swarm@a1b2c3  sw  running  eng 40  ci 0  plan 1  review 0  max agents 50  masters step 0  scaling auto  focus weight 50  effort medium to high  master model MODEL  repo agentihooks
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
