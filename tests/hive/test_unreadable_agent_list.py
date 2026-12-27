"""A hive counts its live agents past one swarm whose agent list cannot be read, and never past its cap."""

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from scripts import terminate_agent
from scripts.hive import lanes, launch, placement, registry
from scripts.routing import aggregate
from scripts.routing.reservation import LaunchSlots, SlotReading
from scripts.storage.errors import LoginMalformed, StoreGone, StoreSilent
from scripts.swarm import agent_lists, commands, lease, local_slots, readiness
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.swarm_ledger.api import hives
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive
from tests.hive.test_local_slots import session
from tests.hub.test_admission import SLUG as HUB_SLUG
from tests.hub.test_admission import _hive_sessions, _refused_give_back, again, ask
from tests.hub.test_admission import rig as rig

pytestmark = [pytest.mark.unit]
HIVE = "remote"


class Broken:
    """A swarm of its own name in the store whose agent list can be made unreadable and mended again."""

    def __init__(self, store: Any) -> None:
        self.store, self.slug, self.executions = store, f"broken-{uuid4().hex[:8]}", list[str]()
        store.create(SwarmConfig(self.slug, "agentihooks", 9, 9))

    def works(self, hive: str, lane: str = "eng") -> str:
        name: str = self.store.next_name(self.slug, lane)
        number = len(self.executions) + 1
        record = AgentRecord(
            name,
            lane,
            f"t{number}",
            seat=f"{lane}-{number}@{self.slug}",
            state="working",
            harness="claude",
            account="account",
            hive=hive,
            runtime_target={"host_id": hive},
        )
        self.executions.append(self.store.start_execution(self.slug, record).execution_id)
        return name

    def breaks(self) -> None:
        self.store.redis.hset(self.store.key(self.slug, "agents"), "torn", "{")

    def said(self, err: str) -> list[str]:
        return [line for line in err.splitlines() if f"swarm={self.slug} unreadable" in line]


def reports_processes(store: Any, hive: str, executions: list[str]) -> None:
    report = {"claude:account": len(executions), "_executions": {"claude:account": executions}}
    store.redis.set(f"{registry.key(hive)}:sessions", json.dumps(report))


def on_hive(store: Any, hive: str) -> dict[str, Any]:
    return next(each for each in launch.loaded_hives(store) if each["id"] == hive)


@pytest.fixture(autouse=True)
def nothing_said(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_lists, "_SAID", {})


@pytest.fixture
def elsewhere(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("known", ["last good list", "running processes"])
@pytest.mark.parametrize("cap, starts", [(3, True), (2, False)])
def test_a_healthy_swarm_launches_below_the_cap_beside_an_unreadable_list(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str], known: str, cap: int, starts: bool
) -> None:
    write_hive(setup, max_agents=cap)
    broken = Broken(setup.store)
    for _ in range(2):
        broken.works(HIVE)
    if known == "last good list":
        assert on_hive(setup.store, HIVE)["agents"] == 2
    else:
        reports_processes(setup.store, HIVE, broken.executions)
    broken.breaks()

    found = setup.launcher.select(setup.config, "eng", {"id": "healthy"})

    assert isinstance(found, launch.Selection if starts else placement.Wait)
    if isinstance(found, placement.Wait):
        assert f"2 of {cap} agents on the hive" in found.reason
    [line] = broken.said(capsys.readouterr().err)
    assert " 2 " in line
    assert "JSONDecodeError" in line


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
def test_an_unreadable_list_with_no_count_at_all_fills_the_hive(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    write_hive(setup, max_agents=3)
    broken = Broken(setup.store)
    broken.works(HIVE)
    broken.breaks()

    assert isinstance(setup.launcher.select(setup.config, "eng", {"id": "healthy"}), placement.Wait)
    assert len(broken.said(capsys.readouterr().err)) == 1


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
def test_processes_of_listed_agents_are_not_counted_a_second_time(setup: SimpleNamespace) -> None:
    write_hive(setup, max_agents=9)
    broken, healthy = Broken(setup.store), Broken(setup.store)
    broken.works(HIVE)
    healthy.works(HIVE)
    healthy.works(HIVE, "master")
    reports_processes(setup.store, HIVE, [*broken.executions, *healthy.executions])
    broken.breaks()

    assert on_hive(setup.store, HIVE)["agents"] == 2


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
def test_a_mended_list_counts_again_and_a_later_break_is_named_again(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    write_hive(setup, max_agents=9)
    broken = Broken(setup.store)
    broken.works(HIVE)
    on_hive(setup.store, HIVE)
    broken.breaks()
    for _ in range(3):
        assert on_hive(setup.store, HIVE)["agents"] == 1
    assert len(broken.said(capsys.readouterr().err)) == 1

    setup.store.redis.hdel(setup.store.key(broken.slug, "agents"), "torn")
    broken.works(HIVE)
    assert on_hive(setup.store, HIVE)["agents"] == 2
    broken.breaks()

    assert on_hive(setup.store, HIVE)["agents"] == 2
    assert len(broken.said(capsys.readouterr().err)) == 1


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("outage", [StoreGone, StoreSilent])
def test_a_store_that_is_down_still_ends_the_count(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outage: type[Exception]
) -> None:
    on_hive(setup.store, HIVE)

    def down(slug: str) -> list[AgentRecord]:
        raise outage("no answer")

    monkeypatch.setattr(setup.store, "agents", down)

    with pytest.raises(outage):
        launch.loaded_hives(setup.store)


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
def test_the_hives_read_in_few_rounds_go_past_an_unreadable_list(setup: SimpleNamespace) -> None:
    write_hive(setup, max_agents=3)
    broken = Broken(setup.store)
    broken.works(HIVE)
    reports_processes(setup.store, HIVE, broken.executions)
    broken.breaks()

    hives = launch.in_few_rounds(setup.store, {}, lambda count: launch.loaded_hives(setup.store, count))

    assert {hive["id"]: hive["agents"] for hive in hives}[HIVE] == 1


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.parametrize("listed_before", [True, False])
@pytest.mark.parametrize("bound, taken", [(2, True), (1, False)])
def test_a_workstation_slot_is_claimed_below_the_cap_beside_an_unreadable_list(
    setup: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    listed_before: bool,
    bound: int,
    taken: bool,
) -> None:
    root = readiness.ROOT
    monkeypatch.setattr(commands, "hive_id", lambda: root)
    broken = Broken(setup.store)
    name = broken.works(root)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [] if listed_before else [session(name)])
    write_hive(setup, id=root, ui="yes", max_agents=bound)
    if listed_before:
        assert local_slots.held(setup.store, root, setup.config.slug, "healthy") == 1
    else:
        reports_processes(setup.store, root, broken.executions)
    broken.breaks()

    mine = setup.store.next_name(setup.config.slug, "eng")
    assert local_slots.workstation_bound(setup.store, root, "eng", bound, 1, None) == bound
    assert on_hive(setup.store, root)["agents"] == 1
    assert local_slots.claim(setup.store, root, setup.config.slug, "healthy", mine, bound) == 1

    claims = setup.store.redis.hgetall(local_slots.key(root))
    assert (f"{setup.config.slug}/{mine}" in claims) is taken
    assert broken.said(capsys.readouterr().err)


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("known", ["last good list", "running processes"])
@pytest.mark.parametrize("cap, left", [(3, 1), (2, 0)])
def test_a_hive_leaves_its_slots_to_healthy_swarms_beside_an_unreadable_list(
    setup: SimpleNamespace, known: str, cap: int, left: int
) -> None:
    write_hive(setup, max_agents=cap)
    broken = Broken(setup.store)
    for _ in range(2):
        broken.works(HIVE)
    count = lanes.HiveCount(setup.store, HIVE)
    if known == "last good list":
        count.left(None)
        count.renew()
    else:
        reports_processes(setup.store, HIVE, broken.executions)
    broken.breaks()

    found = count.left(None)

    assert found is not None
    assert (found.other, found.detail) == (left, f"2 of {cap} agents on the hive")
    with pytest.raises(ValueError):
        count.agents(broken.slug)


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.parametrize("known", ["last good list", "running processes"])
@pytest.mark.parametrize("cap, starts", [(3, True), (2, False)])
def test_the_hub_admits_a_healthy_swarm_below_the_cap_beside_an_unreadable_list(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, known: str, cap: int, starts: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000})
    registry.update(rig.store.redis, "hive-a", [f"max-agents={cap}"])
    broken = Broken(rig.store)
    for _ in range(2):
        broken.works("hive-a")
    if known == "last good list":
        rig.admitter._full("hive-a", 0)
    else:
        reports_processes(rig.store, "hive-a", broken.executions)
    broken.breaks()

    admitted = rig.admitter.admit(HUB_SLUG, ask())

    assert admitted is not None
    assert admitted.get("held") == (None if starts else f"2 of {cap} agents on the hive")
    assert (rig.store.claimant(HUB_SLUG, "t1") is not None) is starts


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.usefixtures("elsewhere")
def test_agents_started_after_the_last_good_read_count_on_the_hive_and_its_lanes(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    write_hive(setup, max_agents=3)
    broken = Broken(setup.store)
    count = lanes.HiveCount(setup.store, HIVE)
    broken.works(HIVE)
    assert on_hive(setup.store, HIVE)["agents"] == 1
    for _ in range(2):
        broken.works(HIVE)
    reports_processes(setup.store, HIVE, broken.executions)
    broken.breaks()

    assert on_hive(setup.store, HIVE)["agents"] == 3
    found = count.left(None)
    assert found is not None
    assert (found.other, found.detail) == (0, "3 of 3 agents on the hive")
    assert any(
        f" 2 processes beside the listed agents of hive {HIVE}" in line for line in broken.said(capsys.readouterr().err)
    )


@pytest.mark.feature("hive-count-past-unreadable-list")
def test_the_hub_counts_agents_started_after_the_last_good_read_against_the_cap(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000})
    registry.update(rig.store.redis, "hive-a", ["max-agents=2"])
    broken = Broken(rig.store)
    broken.works("hive-a")
    assert rig.admitter._full("hive-a", 0) == ""
    broken.works("hive-a")
    reports_processes(rig.store, "hive-a", broken.executions)
    broken.breaks()

    assert rig.admitter.admit(HUB_SLUG, ask()) == {"held": "2 of 2 agents on the hive"}


SPARE = "spare"
TORN = [
    "{",
    "[]",
    '{"claude:account": "two"}',
    '{"_executions": []}',
    '{"_executions": {"claude:account": null}}',
    '{"_executions": {"claude:account": [["one"]]}}',
]


def tears_report(store: Any, hive: str, text: str = "{") -> None:
    store.redis.set(f"{registry.key(hive)}:sessions", text)


def named(err: str) -> list[str]:
    return [line for line in err.splitlines() if "process report" in line]


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("text", TORN)
def test_a_torn_process_report_fills_its_own_hive_and_the_launch_takes_the_next(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    write_hive(setup, max_agents=3)
    write_hive(setup, id=SPARE, max_agents=3)
    tears_report(setup.store, HIVE, text)

    found = setup.launcher.select(setup.config, "eng", {"id": "healthy"})

    assert isinstance(found, launch.Selection)
    assert found.hive == SPARE
    assert {hive["id"]: (hive["agents"], hive["room"]) for hive in launch.loaded_hives(setup.store)} == {
        HIVE: (3, 0),
        SPARE: (0, 3),
    }
    [line] = named(capsys.readouterr().err)
    assert f"hive {HIVE} " in line


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("cap", ["3", "auto"])
def test_a_hive_with_a_torn_process_report_takes_no_launch_with_or_without_a_cap(
    setup: SimpleNamespace, cap: str
) -> None:
    write_hive(setup, max_agents=3)
    registry.update(setup.store.redis, HIVE, [f"max-agents={cap}"])
    assert on_hive(setup.store, HIVE)["room"] == 3
    tears_report(setup.store, HIVE)

    found = on_hive(setup.store, HIVE)

    assert found["agents"] == found["max_agents"] > 0
    assert found["room"] == 0
    assert isinstance(setup.launcher.select(setup.config, "eng", {"id": "healthy"}), placement.Wait)


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
def test_a_mended_process_report_counts_again_and_a_later_break_is_named_again(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    write_hive(setup, max_agents=3)
    tears_report(setup.store, HIVE)
    for _ in range(3):
        assert on_hive(setup.store, HIVE)["agents"] == 3
    assert len(named(capsys.readouterr().err)) == 1

    reports_processes(setup.store, HIVE, ["one"])
    assert on_hive(setup.store, HIVE)["agents"] == 1
    assert not named(capsys.readouterr().err)
    tears_report(setup.store, HIVE)

    assert on_hive(setup.store, HIVE)["agents"] == 3
    assert len(named(capsys.readouterr().err)) == 1


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("outage", [StoreGone, StoreSilent, LoginMalformed])
def test_a_store_that_is_down_at_the_process_report_still_ends_the_count(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, outage: type[Exception]
) -> None:
    write_hive(setup, max_agents=3)
    read = setup.store.redis.get

    def down(key: str) -> Any:
        if key == f"{registry.key(HIVE)}:sessions":
            raise outage("no answer")
        return read(key)

    monkeypatch.setattr(setup.store.redis, "get", down)

    with pytest.raises(outage):
        launch.loaded_hives(setup.store)


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
def test_a_torn_process_report_leaves_the_master_seats_of_the_root_hive_open(setup: SimpleNamespace) -> None:
    write_hive(setup, id=readiness.ROOT, ui="yes", max_agents=3)
    tears_report(setup.store, readiness.ROOT)

    found = on_hive(setup.store, readiness.ROOT)

    assert found["room"] == 0
    assert found[placement.SEAT_ROOMS]["room"] == 3


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere")
@pytest.mark.parametrize("listed_before", [True, False])
def test_a_torn_process_report_beside_an_unreadable_list_leaves_no_slot(
    setup: SimpleNamespace, listed_before: bool
) -> None:
    write_hive(setup, max_agents=3)
    broken = Broken(setup.store)
    broken.works(HIVE)
    if listed_before:
        assert on_hive(setup.store, HIVE)["agents"] == 1
    broken.breaks()
    tears_report(setup.store, HIVE)

    found = lanes.HiveCount(setup.store, HIVE).left(None)

    assert found is not None
    assert found.other == 0
    assert on_hive(setup.store, HIVE)["room"] == 0


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("listed_before", [True, False])
def test_the_hub_holds_an_offer_for_a_hive_with_neither_a_list_nor_a_process_report_to_read(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, listed_before: bool
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000})
    registry.update(rig.store.redis, "hive-a", ["max-agents=3"])
    broken = Broken(rig.store)
    broken.works("hive-a")
    if listed_before:
        assert rig.admitter._full("hive-a", 0) == ""
    broken.breaks()
    tears_report(rig.store, "hive-a")

    assert rig.admitter._full("hive-a", 0).endswith(" of 3 agents on the hive")


@pytest.fixture
def slots(setup: SimpleNamespace) -> LaunchSlots:
    """The launch slots beside a hive with a torn report, which runs one agent, and one that reports two."""
    for hive in (HIVE, SPARE):
        write_hive(setup, id=hive, max_agents=3)
    found = LaunchSlots(setup.store.redis)
    assert found.reserve("claude:account", "mine", 9, 60_000)
    assert found.acknowledge("mine")
    reports_processes(setup.store, SPARE, ["one", "two"])
    return found


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("text", TORN)
def test_an_account_counts_the_launch_slots_of_a_hive_with_a_torn_process_report(
    setup: SimpleNamespace, slots: LaunchSlots, text: str
) -> None:
    quota = {"observed_at": 5}
    setup.store.redis.set(f"{registry.key(HIVE)}:quota", json.dumps({"claude:account": quota}))
    tears_report(setup.store, HIVE, text)

    row = aggregate.read(setup.store.redis, lease.now_ms(setup.store) / 1000)["claude:account"]

    assert (row["sessions"], row["quota"]) == (3, quota)


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("text", TORN)
@pytest.mark.parametrize("cap, accepted", [(4, True), (3, False)])
def test_a_launch_reserves_its_account_below_the_cap_beside_a_torn_process_report(
    setup: SimpleNamespace, slots: LaunchSlots, text: str, cap: int, accepted: bool
) -> None:
    tears_report(setup.store, HIVE, text)

    assert slots.reserve_reading("claude:account", "next", cap, 60_000) == SlotReading(accepted, 3)


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("text", TORN)
def test_a_local_launch_counts_the_launch_slots_of_a_hive_with_a_torn_process_report(
    setup: SimpleNamespace, slots: LaunchSlots, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    tears_report(setup.store, HIVE, text)

    found = aggregate.elsewhere(setup.store.redis, "claude", lease.now_ms(setup.store) / 1000, "desk")

    assert found == {"account": 3}
    assert len(named(capsys.readouterr().err)) == 1


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("text", TORN)
def test_the_tick_keeps_the_launch_slots_of_the_agents_on_a_hive_with_a_torn_process_report(
    setup: SimpleNamespace, slots: LaunchSlots, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    redis, swarm = setup.store.redis, Broken(setup.store)
    for hive in (HIVE, SPARE, "gone"):
        swarm.works(hive)
    rows = [f"{ROOT}:launch-slot:{execution}" for execution in swarm.executions]
    for execution, row in zip(swarm.executions, rows, strict=True):
        assert slots.acknowledge(execution, "claude:account")
        redis.pexpire(row, 5_000)
    reports_processes(setup.store, SPARE, [swarm.executions[1]])
    tears_report(setup.store, HIVE, text)

    slots.refresh_reported(lease.now_ms(setup.store))

    assert [redis.pttl(row) > 5_000 for row in rows] == [True, True, False]
    assert len(named(capsys.readouterr().err)) == 1


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("text", TORN)
def test_a_refusal_hold_stays_while_the_process_report_of_its_hive_is_torn(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    _hive_sessions(rig, {"claude:a": 6})
    _refused_give_back(rig)
    tears_report(rig.store, "hive-a", text)

    assert "held" in rig.admitter.admit(HUB_SLUG, again(rig))
    assert len(named(capsys.readouterr().err)) == 1
    _hive_sessions(rig, {"claude:a": 6})
    assert "held" in rig.admitter.admit(HUB_SLUG, again(rig))
    _hive_sessions(rig, {"claude:a": 5})
    assert rig.admitter.admit(HUB_SLUG, again(rig))["hive"] == "hive-a"


@pytest.mark.feature("hive-count-past-unreadable-report")
def test_a_refusal_beside_a_torn_process_report_holds_the_task_until_the_report_is_mended(
    rig: SimpleNamespace,
) -> None:
    tears_report(rig.store, "hive-a")
    _refused_give_back(rig)

    assert "held" in rig.admitter.admit(HUB_SLUG, again(rig))
    _hive_sessions(rig, {"claude:a": 6})
    assert rig.admitter.admit(HUB_SLUG, again(rig))["hive"] == "hive-a"


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.usefixtures("elsewhere", "slots")
@pytest.mark.parametrize("text", TORN)
def test_the_hives_page_shows_no_slot_count_for_a_torn_process_report_and_lists_the_others(
    setup: SimpleNamespace, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    tears_report(setup.store, HIVE, text)

    rows = hives.view(setup.store, lease.now_ms(setup.store))

    assert {row["id"]: row["slots"][0]["agents"] for row in rows} == {HIVE: None, SPARE: 2}
    assert len(named(capsys.readouterr().err)) == 1
