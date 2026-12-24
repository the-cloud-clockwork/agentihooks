from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

from scripts.hive import hive_names
from scripts.swarm_ledger.api import monitor
from scripts.swarm_ledger.api.errors import APIError

NOW = 1_000_000
HOST = {"cpus": 16, "load5": 6.0, "available_mb": 20000, "total_mb": 36000, "pending": 0, "measured_at": NOW}
POD = {
    "cpus": 8,
    "load5": 7.5,
    "available_mb": 9000,
    "total_mb": 16000,
    "pod_total_mb": 12000,
    "pod_available_mb": 4000,
    "pod_cpus": 4.0,
    "pod_load": 1.5,
    "pending": 0,
    "measured_at": NOW,
}
ROOT = {"id": "root", "name": "swarm-master", "ui": "yes", "live": True}
POD_HIVE = {"id": "pod", "name": "swarm-hive-001", "ui": "no", "live": True}
AUTOMATION = {
    "id": "068ce20686954481",
    "name": "swarm-master",
    "ui": "yes",
    "live": True,
    "members": {"automation-vm": {"heartbeat_at": NOW, "draining": "no"}},
}


@pytest.fixture(autouse=True)
def no_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor.ports, "presence", lambda: SimpleNamespace(read=lambda environ, now_s: None))


@pytest.fixture(autouse=True)
def no_stored_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor, "READINGS", monitor.Readings())
    monkeypatch.setattr(monitor, "FIRST_S", 10.0)


class Redis:
    pass


class Store:
    def __init__(self, swarms: dict[str, str], agents: dict[str, list[SimpleNamespace]] | None = None) -> None:
        self.swarms = swarms
        self.redis = Redis()
        self.registered = agents or {}

    def slugs(self) -> list[str]:
        return list(self.swarms)

    def config(self, slug: str) -> SimpleNamespace:
        return SimpleNamespace(state=self.swarms[slug])

    def agents(self, slug: str) -> list[SimpleNamespace]:
        return self.registered.get(slug, [])


def seat(name: str, harness: str = "claude", hive: str = "", state: str = "working", host: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        harness=harness,
        hive=hive,
        state=state,
        runtime_backend="local",
        runtime_target={"host_id": host} if host else {},
    )


def ports_for(
    hives: list[dict[str, Any]],
    readings: dict[str, dict],
    here: str = "root",
    published: dict | None = None,
    quotas: list[dict[str, str]] | None = None,
) -> tuple:
    from tests.store_double import StoreDouble

    registry = SimpleNamespace(
        hives=lambda redis: hives if isinstance(redis, Redis) else [],
        live=lambda hive, now: hive["live"] and now == NOW,
    )
    headroom = SimpleNamespace(
        read=lambda redis, hive, now: readings.get(hive) if isinstance(redis, Redis) and now == NOW else None
    )
    herdr_stats = SimpleNamespace(read=lambda redis, hive, now: published, MASTER="master")
    reports = SimpleNamespace(host=lambda agent: agent.runtime_target.get("host_id", ""))
    named = SimpleNamespace(
        UNNAMED=hive_names.UNNAMED,
        called=lambda redis, hive: hive_names.called(StoreDouble(), hive) if isinstance(redis, Redis) else "",
    )
    swarm = SimpleNamespace(
        commands=SimpleNamespace(hive_id=lambda: here),
        front_door=SimpleNamespace(quotas=lambda store: list(quotas or []) if isinstance(store, Store) else None),
    )
    return (
        mock.patch.object(
            monitor.ports,
            "hive",
            return_value=SimpleNamespace(
                registry=registry,
                headroom=headroom,
                herdr_stats=herdr_stats,
                reports=reports,
                hive_names=named,
            ),
        ),
        mock.patch.object(monitor.ports, "swarm", return_value=swarm),
    )


def viewed(store: Store, *patches: Any) -> dict:
    with patches[0], patches[1]:
        return monitor.view(store, NOW)


def test_a_bare_host_counts_its_load_and_free_memory() -> None:
    assert monitor.capacity(HOST) == (6.0, 16, 16000, 36000)


def test_a_pod_is_held_to_its_own_cpu_and_memory_limits() -> None:
    assert monitor.capacity(POD) == (1.5, 4.0, 8000, 12000)


def test_load_over_the_core_count_reads_as_every_core_busy() -> None:
    assert monitor.capacity({**HOST, "load5": 40.0})[0] == 16


def test_a_pod_without_a_load_reading_keeps_the_node_load_under_its_core_limit() -> None:
    assert monitor.capacity({**HOST, "load5": 2.0, "pod_cpus": 4.0})[:2] == (2.0, 4.0)


def test_a_pod_memory_limit_without_its_available_figure_keeps_the_node_memory() -> None:
    assert monitor.capacity({**HOST, "pod_total_mb": 1000}) == (6.0, 16, 16000, 36000)


def test_more_memory_available_than_the_total_reads_as_none_in_use() -> None:
    assert monitor.capacity({**HOST, "available_mb": 40000})[2] == 0


def test_the_monitor_route_answers_get_with_the_services_it_was_given(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger.api import routes

    services = object()
    monkeypatch.setattr(monitor, "route", lambda given: {"data": given})
    handler = SimpleNamespace(command="GET", path="/api/v1/monitor")
    assert routes.global_resource(handler, services, ["monitor"]) == {"data": services}


def test_no_reading_gives_zero_cpu_and_memory() -> None:
    data = viewed(Store({}), *ports_for([], {}))
    assert (data["cpu"], data["memory"]) == ({"used": 0, "cores": 0}, {"used_mb": 0, "total_mb": 0})


def test_cpu_figures_are_rounded_to_one_decimal() -> None:
    reading = {**POD, "pod_cpus": 4.25, "pod_load": 1.234}
    data = viewed(Store({}), *ports_for([POD_HIVE], {"pod": reading}))
    assert data["cpu"] == {"used": 1.2, "cores": 4.2}


def test_cpu_memory_and_running_swarms_come_from_live_hives_and_the_store() -> None:
    store = Store({"a": "running", "b": "stopped", "c": "running"})
    hives = [POD_HIVE, ROOT, {"id": "gone", "name": "gone", "live": False}]
    readings = {"root": HOST, "pod": POD, "gone": HOST}
    data = viewed(store, *ports_for(hives, readings))
    assert data["swarms"] == {"running": 2}
    assert data["hives"]["measured"] == 2
    assert data["cpu"] == {"used": 7.5, "cores": 20.0}
    assert data["memory"] == {"used_mb": 24000, "total_mb": 48000}


@pytest.mark.feature("home-master-quota")
@pytest.mark.parametrize(
    "quotas",
    [
        [{"swarm": "one", "quota": "nestor_home"}],
        [{"swarm": "one", "quota": "API"}],
        [],
        [{"swarm": "one", "quota": "API"}, {"swarm": "two", "quota": "nestor_home"}],
    ],
)
def test_the_monitor_carries_each_front_door_masters_quota_from_the_front_door_read(
    quotas: list[dict[str, str]],
) -> None:
    data = viewed(Store({"one": "running", "two": "running"}), *ports_for([ROOT], {}, quotas=quotas))
    assert data["masters"] == quotas


@pytest.mark.feature("home-master-quota")
def test_the_monitor_reads_the_login_account_or_api_from_each_front_door_launch_record() -> None:
    from scripts.swarm.store import AgentRecord
    from scripts.swarm_v2 import front_door

    login = AgentRecord(
        "master@a1b2c3-0001",
        "master",
        "master",
        harness="claude",
        account="home",
        seat="master@sw",
        route_kind="master-login",
    )
    token = replace(login, name="master@d4e5f6-0001", seat="master@other", account="beta", route_kind="subscription")
    agents = {"sw": [login], "other": [token]}
    store = SimpleNamespace(
        redis=Redis(),
        slugs=lambda: list(agents),
        config=lambda slug: SimpleNamespace(state="running"),
        agents=lambda slug: agents[slug],
    )
    seats = {"sw": ["master@sw"], "other": ["master@other"]}
    hive, _ = ports_for([], {})
    swarm = SimpleNamespace(commands=SimpleNamespace(hive_id=lambda: "root"), front_door=front_door)

    with (
        hive,
        mock.patch.object(monitor.ports, "swarm", return_value=swarm),
        mock.patch.object(front_door, "held_seats", lambda found, slug: seats[slug] if found is store else []),
    ):
        assert monitor.view(store, NOW)["masters"] == [
            {"swarm": "other", "quota": "API"},
            {"swarm": "sw", "quota": "home"},
        ]


def test_an_unreachable_store_answers_503() -> None:
    from scripts.storage.errors import StoreError

    services = SimpleNamespace(swarm=SimpleNamespace(store=mock.Mock(side_effect=StoreError("down"))))
    with pytest.raises(APIError) as caught:
        monitor.route(services)
    assert (caught.value.status, caught.value.code, str(caught.value)) == (
        503,
        "storage_error",
        "The swarm store is unreachable",
    )


def test_route_reads_the_view_at_the_current_millisecond(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []
    monkeypatch.setattr(monitor.time, "time", lambda: 1234.5)
    monkeypatch.setattr(monitor, "view", lambda store, now_ms: seen.append((store, now_ms)) or {"agents": 1})
    reply = monitor.route(SimpleNamespace(swarm=SimpleNamespace(store=lambda: "store")))
    assert seen == [("store", 1_234_500)]
    assert reply["data"] == {"agents": 1}
    assert reply["revision"] == monitor.resources.revision({"agents": 1})


SERVICES: Any = SimpleNamespace(swarm=SimpleNamespace(store=lambda: "store"))


@pytest.mark.feature("monitor-answers-stored-reading")
def test_a_slow_host_read_answers_with_the_stored_rows_and_their_age(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = {"hives": {"rows": [{"name": "swarm-master", "agents": 40}]}}
    started, release, reads = Event(), Event(), []

    def slow(store: object, now_ms: int) -> dict[str, Any]:
        reads.append(now_ms)
        if len(reads) == 1:
            return rows
        started.set()
        release.wait(10)
        return {"hives": {"rows": []}}

    monkeypatch.setattr(monitor, "EVERY_S", 0.0)
    monkeypatch.setattr(monitor, "view", slow)
    monitor.route(SERVICES)
    try:
        replies = [monitor.route(SERVICES), monitor.route(SERVICES)]
        assert started.wait(10)
    finally:
        release.set()
    assert [reply["data"] for reply in replies] == [rows, rows]
    assert all(0 <= reply["age_ms"] < 10_000 for reply in replies)
    assert len(reads) == 2


@pytest.mark.feature("monitor-answers-stored-reading")
def test_a_reading_is_taken_again_only_once_it_is_old_and_its_age_counts_from_its_start() -> None:
    now = [100.0]
    readings = monitor.Readings(clock=lambda: now[0])
    reads: list[float] = []

    def read() -> dict[str, Any]:
        reads.append(now[0])
        now[0] += 2.0
        return {"agents": 1}

    readings.take(read, monitor.Attempt())
    now[0] = 100.0 + monitor.EVERY_S - 0.5
    assert readings.answer(read) == ({"agents": 1}, int((monitor.EVERY_S - 0.5) * 1000))
    assert reads == [100.0]
    again = Event()
    now[0] = 100.0 + monitor.EVERY_S
    assert readings.answer(lambda: {"again": again.set()})[0] == {"agents": 1}
    assert again.wait(10)


@pytest.mark.feature("monitor-answers-stored-reading")
@pytest.mark.parametrize("error", [monitor.StoreError("nats did not answer"), KeyError("name")])
def test_a_failed_read_keeps_the_stored_rows_and_is_logged(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    readings, attempt = monitor.Readings(), monitor.Attempt()
    readings.take(lambda: {"agents": 40}, monitor.Attempt())
    readings.take(mock.Mock(side_effect=error), attempt)
    assert attempt.ended.is_set()
    assert readings.answer(mock.Mock())[0] == {"agents": 40}
    logged = capsys.readouterr().err.splitlines()
    assert "monitor reading took" in logged[0]
    assert f"monitor reading failed with {type(error).__name__}" in logged[1]


@pytest.mark.feature("monitor-answers-stored-reading")
def test_a_read_that_dies_ends_its_attempt_so_the_next_request_reads_again() -> None:
    readings, attempt = monitor.Readings(), monitor.Attempt()
    with pytest.raises(SystemExit):
        readings.take(mock.Mock(side_effect=SystemExit), attempt)
    assert attempt.ended.is_set()
    assert readings.answer(lambda: {"agents": 40})[0] == {"agents": 40}


@pytest.mark.feature("monitor-answers-stored-reading")
def test_each_failed_first_read_answers_its_own_waiters_with_its_reason() -> None:
    readings = monitor.Readings()
    for error, status in ((monitor.StoreError("down"), 503), (KeyError("name"), 500), (monitor.SwarmError("no"), 503)):
        with pytest.raises(APIError) as caught:
            readings.answer(mock.Mock(side_effect=error))
        assert (caught.value.status, caught.value.code) == (status, "storage_error")


@pytest.mark.feature("monitor-answers-stored-reading")
def test_a_slow_first_read_answers_503_within_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    release = Event()
    monkeypatch.setattr(monitor, "FIRST_S", 0.01)
    monkeypatch.setattr(monitor, "view", lambda store, now_ms: {"late": release.wait(10)})
    try:
        with pytest.raises(APIError) as caught:
            monitor.route(SERVICES)
    finally:
        release.set()
    assert (caught.value.status, caught.value.code) == (503, "storage_error")
    assert str(caught.value) == "The first reading of the swarm store is still being taken"


def test_a_swarm_store_error_answers_503_storage_error() -> None:
    services = SimpleNamespace(swarm=SimpleNamespace(store=mock.Mock(side_effect=monitor.SwarmError("no store"))))
    with pytest.raises(APIError) as caught:
        monitor.route(services)
    assert (caught.value.status, caught.value.code, str(caught.value)) == (503, "storage_error", "no store")


@pytest.mark.feature("monitor-counts-registered-seats")
@pytest.mark.parametrize("operator_panes", [1, 2, 3])
def test_every_row_counts_registered_seats_masters_included_never_an_unregistered_pane(operator_panes: int) -> None:
    machine = {"claude": 3 + operator_panes, "codex": 1}
    published = {"machines": {"master": machine}, "silent": [], "measured_at": NOW}
    readings = {"root": {**HOST, "agents": {"claude": 5}}, AUTOMATION["id"]: {**HOST, "agents": {"claude": 9}}}
    registered = {
        "one": [
            seat("master@one", hive="root"),
            seat("engineer@1", hive="root"),
            seat("ci@1", "codex", "root"),
            seat("engineer@2", hive=AUTOMATION["id"]),
            seat("engineer@3", hive="root", state="finished"),
        ],
        "two": [seat("master@two"), seat("engineer@4", "codex", "pod")],
    }
    store = Store({"one": "running", "two": "running"}, registered)
    data = viewed(store, *ports_for([ROOT, AUTOMATION, POD_HIVE], readings, published=published))
    assert data["hives"]["rows"] == [
        {"name": "automation-vm", "agents": 1, "starting": 0},
        {"name": "swarm-master", "agents": 4, "starting": 0},
        {"name": "swarm-hive-001", "agents": 1, "starting": 0},
    ]
    assert data["agents"] == {"total": 6, "of": 3, "starting": 0, "claude": 4, "codex": 2}


@pytest.mark.feature("monitor-counts-registered-seats")
def test_a_live_hive_with_no_seat_shows_zero_never_a_missing_count() -> None:
    data = viewed(Store({"one": "running"}, {"one": [seat("master@one")]}), *ports_for([ROOT, POD_HIVE], {}))
    assert data["hives"]["rows"] == [
        {"name": "swarm-master", "agents": 1, "starting": 0},
        {"name": "swarm-hive-001", "agents": 0, "starting": 0},
    ]
    assert data["hives"]["live"] == 2


@pytest.mark.feature("monitor-counts-registered-seats")
def test_a_seat_on_a_hive_no_longer_live_keeps_its_registered_name_and_an_unknown_hive_is_unnamed() -> None:
    gone = {"id": "gone-id", "name": "old-hive", "ui": "no", "live": False}
    registered = {"one": [seat("engineer@1", hive="gone-id"), seat("engineer@2", hive="stray")]}
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT, gone], {}))
    assert data["hives"]["rows"] == [
        {"name": "swarm-master", "agents": 0, "starting": 0},
        {"name": "old-hive", "agents": 1, "starting": 0},
        {"name": "unnamed hive", "agents": 1, "starting": 0},
    ]
    assert data["agents"]["total"] == 2


@pytest.mark.feature("hive-names-on-page")
def test_live_hives_named_by_their_ids_read_unnamed_each_on_its_own_row_without_member_names() -> None:
    beat = {"heartbeat_at": NOW, "draining": "no"}
    bare = [
        {"id": hive_id, "name": hive_id, "ui": "no", "live": True, "members": {f"pod-{hive_id}": beat}}
        for hive_id in ("06db8fa06259f56a", "0e6c139894bc3d24")
    ]
    registered = {"one": [seat("engineer@1", hive="0e6c139894bc3d24")]}
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT, *bare], {}))
    assert data["hives"]["rows"] == [
        {"name": "swarm-master", "agents": 0, "starting": 0},
        {"name": "unnamed hive", "agents": 0, "starting": 0},
        {"name": "unnamed hive", "agents": 1, "starting": 0},
    ]


@pytest.mark.feature("monitor-counts-registered-seats")
@pytest.mark.parametrize(
    ("hive", "host", "rows"),
    [
        ("pod", "", [1, 1]),
        ("pod", "root", [1, 1]),
        ("", "pod", [1, 1]),
        ("", "", [2, 0]),
    ],
)
def test_a_seat_is_placed_by_its_hive_then_its_runtime_target_then_this_hive(
    hive: str, host: str, rows: list[int]
) -> None:
    registered = {"one": [seat("master@one", hive="root"), seat("engineer@1", hive=hive, host=host)]}
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT, POD_HIVE], {}))
    assert [row["agents"] for row in data["hives"]["rows"]] == rows


@pytest.mark.feature("monitor-counts-registered-seats")
@pytest.mark.parametrize(("harness", "claude", "codex"), [("claude", 1, 0), ("codex", 0, 1)])
def test_a_seat_counts_in_its_row_and_the_total_and_in_the_split_only_for_claude_or_codex(
    harness: str, claude: int, codex: int
) -> None:
    data = viewed(Store({"one": "running"}, {"one": [seat("engineer@1", harness)]}), *ports_for([ROOT], {}))
    assert data["agents"] == {"total": 1, "of": 1, "starting": 0, "claude": claude, "codex": codex}
    assert data["hives"]["rows"] == [{"name": "swarm-master", "agents": 1, "starting": 0}]


@pytest.mark.feature("monitor-running-beside-starting")
@pytest.mark.parametrize(
    ("state", "harness", "running", "starting"),
    [
        ("working", "claude", 1, 0),
        ("suspect", "claude", 1, 0),
        ("retiring", "claude", 1, 0),
        ("starting", "", 0, 1),
        ("starting", "claude", 0, 1),
        ("launching", "claude", 0, 1),
        ("working", "", 0, 1),
        ("awaiting-decision", "claude", 0, 0),
        ("fenced", "claude", 0, 0),
        ("ended", "claude", 0, 0),
        ("finished", "claude", 0, 0),
        ("finished", "", 0, 0),
    ],
)
def test_a_seat_counts_as_running_or_starting_and_as_neither_once_its_session_is_gone(
    state: str, harness: str, running: int, starting: int
) -> None:
    registered = {"one": [seat("engineer@1", harness, state=state), seat("engineer@2")]}
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT], {}))
    assert (data["agents"]["total"], data["agents"]["starting"]) == (running + 1, starting)
    assert data["hives"]["rows"] == [{"name": "swarm-master", "agents": running + 1, "starting": starting}]


@pytest.mark.feature("monitor-running-beside-starting")
def test_two_running_and_three_starting_seats_read_two_and_three_starting_and_the_split_adds_up() -> None:
    registered = {
        "one": [
            seat("engineer@1", hive="root"),
            seat("ci@1", "codex", "pod"),
            seat("engineer@2", "", "root", "starting"),
            seat("engineer@3", "", "pod", "starting"),
            seat("engineer@4", "codex", "pod", "launching"),
        ]
    }
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT, POD_HIVE], {}))
    assert data["agents"] == {"total": 2, "of": 2, "starting": 3, "claude": 1, "codex": 1}
    assert data["hives"]["rows"] == [
        {"name": "swarm-master", "agents": 1, "starting": 1},
        {"name": "swarm-hive-001", "agents": 1, "starting": 2},
    ]


@pytest.mark.feature("monitor-running-beside-starting")
def test_claude_and_codex_add_up_to_the_total_and_the_rows_over_every_state_and_harness() -> None:
    states = ("working", "suspect", "retiring", "starting", "launching", "awaiting-decision", "fenced", "ended")
    mixed = [
        seat(f"{state}@{harness}@{hive}", harness, hive, state)
        for state in states
        for harness in ("claude", "codex", "")
        for hive in ("root", "pod")
    ]
    data = viewed(Store({"one": "running"}, {"one": mixed}), *ports_for([ROOT, POD_HIVE], {}))
    agents, rows = data["agents"], data["hives"]["rows"]
    assert agents == {"total": 12, "of": 2, "starting": 18, "claude": 6, "codex": 6}
    assert [(row["agents"], row["starting"]) for row in rows] == [(6, 9), (6, 9)]


@pytest.mark.feature("monitor-counts-registered-seats")
@pytest.mark.parametrize("lane", ["master", "dispatch", "plan", "eng", "ci"])
def test_a_seat_counts_whatever_its_lane_masters_included(lane: str) -> None:
    agent = SimpleNamespace(**vars(seat(f"{lane}@one")), lane=lane)
    data = viewed(Store({"one": "running"}, {"one": [agent]}), *ports_for([ROOT], {}))
    assert data["hives"]["rows"] == [{"name": "swarm-master", "agents": 1, "starting": 0}]


@pytest.mark.feature("monitor-row-per-live-hive")
def test_two_live_interface_hives_without_members_keep_a_row_each() -> None:
    second = {"id": "old-id", "name": "swarm-master", "ui": "yes", "live": True}
    registered = {"one": [seat(f"engineer@{n}", hive="root") for n in range(6)]}
    data = viewed(Store({"one": "running"}, registered), *ports_for([ROOT, second], {}))
    assert data["hives"]["rows"] == [
        {"name": "swarm-master", "agents": 0, "starting": 0},
        {"name": "swarm-master", "agents": 6, "starting": 0},
    ]
    assert data["hives"]["live"] == 2
    assert data["agents"] == {"total": 6, "of": 2, "starting": 0, "claude": 6, "codex": 0}


@pytest.mark.feature("monitor-row-per-live-hive")
@pytest.mark.parametrize("order", ["workstation first", "automation first"])
def test_two_interface_hives_sharing_a_name_show_a_row_each_from_their_seats(order: str) -> None:
    interface = [ROOT, AUTOMATION]
    hives = [*(interface if order == "workstation first" else interface[::-1]), POD_HIVE]
    registered = {
        "one": [
            *(seat(f"engineer@w{n}", hive="root") for n in range(2)),
            *(seat(f"engineer@a{n}", hive=AUTOMATION["id"]) for n in range(9)),
            seat("ci@1", "codex", "pod"),
        ]
    }
    data = viewed(Store({"one": "running"}, registered), *ports_for(hives, {}))
    assert data["hives"]["rows"] == [
        {"name": "automation-vm", "agents": 9, "starting": 0},
        {"name": "swarm-master", "agents": 2, "starting": 0},
        {"name": "swarm-hive-001", "agents": 1, "starting": 0},
    ]
    assert data["agents"] == {"total": 12, "of": 3, "starting": 0, "claude": 11, "codex": 1}


@pytest.mark.feature("monitor-row-per-live-hive")
def test_only_a_hive_whose_name_another_shares_is_shown_by_its_sorted_member_names() -> None:
    beat = {"heartbeat_at": NOW, "draining": "no"}
    live = [
        {"id": "a", "name": "twin", "ui": "no", "members": {"vm-b": beat, "vm-a": beat}},
        {"id": "b", "name": "twin", "ui": "no"},
        {"id": "c", "name": "solo", "ui": "no", "members": {"pod-c": beat}},
        {"id": "d", "name": "swarm-master", "ui": "yes"},
    ]
    assert monitor.labels(live) == {"a": "vm-a, vm-b", "b": "twin", "c": "solo", "d": "swarm-master"}


@pytest.mark.feature("monitor-hive-names-match-registry")
def test_each_live_hive_row_reads_the_registry_name_hive_list_prints() -> None:
    live = [
        {"id": "root", "name": "hive-zt42", "ui": "yes"},
        {"id": "vm", "name": "hive-jr63", "ui": "yes"},
        {"id": "pod", "name": "hive-ab23", "ui": "no"},
    ]
    assert monitor.labels(live) == {"root": "hive-zt42", "vm": "hive-jr63", "pod": "hive-ab23"}
    machines = [(hive["id"], name, {}) for hive, name in zip(live, monitor.labels(live).values(), strict=True)]
    assert [row["name"] for row in monitor.tally(machines, monitor.headed(live))[1]] == [
        "hive-jr63",
        "hive-zt42",
        "hive-ab23",
    ]
