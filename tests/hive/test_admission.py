import json
import threading
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, cast

import pytest

from scripts.hive import admission, headroom
from tests.hive import member_login
from tests.swarm.test_cli import env as env

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

GB = 1024


def reading(cpus=16, load5=0.0, available_mb=60 * GB, total_mb=64 * GB, **fields):
    return {"cpus": cpus, "load5": load5, "available_mb": available_mb, "total_mb": total_mb, **fields}


@pytest.fixture
def server():
    from tests.store_double import StoreServer

    return StoreServer()


@pytest.fixture
def redis(server):
    from tests.store_double import StoreDouble

    return StoreDouble(server)


def test_an_idle_hive_has_room_until_projected_cpu_passes_eighty_percent():
    found = admission.room(reading(cpus=16, load5=0.0))
    assert found == admission.Room(
        25,
        admission.CPU,
        "five minute load 0.00 on 16 CPUs, 0.5 CPU per agent by default, fits 25 more under the 80 percent line",
    )


def test_a_loaded_hive_refuses_on_cpu():
    found = admission.room(reading(cpus=8, load5=6.2))
    assert (found.room, found.reason) == (0, admission.CPU)
    assert admission.refusal(found) == (
        "cpu: five minute load 6.20 on 8 CPUs, 0.5 CPU per agent by default, fits 0 more under the 80 percent line"
    )


def test_a_hive_short_of_memory_refuses_on_ram():
    found = admission.room(reading(cpus=64, available_mb=13 * GB, total_mb=64 * GB))
    assert found == admission.Room(
        0,
        admission.RAM,
        "13312 of 65536 MB available, 850 MB per agent, fits 0 more under the 80 percent line",
    )
    assert admission.refusal(found).startswith("ram: 13312 of 65536 MB available")


def test_ram_room_counts_whole_agents_above_the_twenty_percent_floor():
    found = admission.room(reading(cpus=64, available_mb=13108 + 2550, total_mb=65536))
    assert (found.room, found.reason) == (3, admission.RAM)


def test_cpu_room_rounds_down_to_whole_agents():
    found = admission.room(reading(cpus=4, load5=2.1, total_mb=10**6, available_mb=10**6))
    assert (found.room, found.reason) == (2, admission.CPU)


@pytest.mark.parametrize("measured", [None, {"available_mb": 1000, "total_mb": 2000}, {"cpus": 4}, {"load5": 0.0}])
def test_a_machine_without_cpu_or_load_refuses_on_missing_telemetry(measured):
    found = admission.room(measured)
    assert found == admission.Room(0, admission.MISSING, "no fresh headroom reading")
    assert admission.refusal(found) == "missing telemetry: no fresh headroom reading"


def test_a_hive_below_its_worktree_floor_refuses_on_disk():
    found = admission.room(reading(disk_free_gb=9, disk_floor_gb=50), 0, 0, 6)
    assert found == admission.Room(0, admission.DISK, "9 GB free on the agent home, below the 50 GB worktree floor")
    assert admission.refusal(found) == "disk: 9 GB free on the agent home, below the 50 GB worktree floor"
    assert admission.category(f"no hive for eng has room: anton {admission.refusal(found)}") == admission.DISK


def test_a_hive_at_its_worktree_floor_or_without_a_disk_reading_keeps_its_room():
    assert admission.room(reading(disk_free_gb=50, disk_floor_gb=50)) == admission.room(reading())
    assert admission.room(reading(disk_free_gb=9)).room == admission.room(reading(disk_floor_gb=50)).room == 25


def test_a_reading_from_a_hive_not_yet_republishing_total_mb_is_read_on_cpu_alone():
    found = admission.room({"cpus": 4, "load5": 0.0, "available_mb": 1000})
    assert (found.room, found.reason) == (6, admission.CPU)
    assert admission.refusal(found) == ""


def test_swarm_share_is_skipped_on_a_reading_without_total_mb():
    found = admission.room({"cpus": 16, "load5": 0.0, "available_mb": 1000}, swarm_agents=10)
    assert (found.room, found.reason) == (25, admission.CPU)


def test_the_workstation_keeps_swarm_agents_to_forty_percent_of_its_cpu():
    found = admission.room(reading(cpus=16, load5=0.0), swarm_agents=10)
    assert found == admission.Room(
        2,
        admission.CPU,
        "10 swarm agents at 0.5 CPU each by default on 16 CPUs, fits 2 more under the 40 percent swarm share",
    )


def test_the_workstation_keeps_swarm_agents_to_forty_percent_of_its_ram():
    found = admission.room(reading(cpus=256, available_mb=30 * GB, total_mb=32 * GB), swarm_agents=13)
    assert found == admission.Room(
        2,
        admission.RAM,
        "13 swarm agents at 850 MB each in 32768 MB, fits 2 more under the 40 percent swarm share",
    )


def test_the_workstation_host_line_wins_when_it_is_tighter_than_the_swarm_share():
    found = admission.room(reading(cpus=16, load5=12.0), swarm_agents=0)
    assert (found.room, found.reason) == (1, admission.CPU)
    assert "80 percent line" in found.detail


def test_the_workstation_swarm_share_never_goes_negative():
    assert admission.room(reading(cpus=16), swarm_agents=40).room == 0


def test_the_swarm_share_never_binds_below_the_hive_max_agents_on_a_quiet_host():
    found = admission.room(reading(cpus=16, load5=4.32), swarm_agents=12, max_agents=20)
    assert found == admission.Room(
        16,
        admission.CPU,
        "five minute load 4.32 on 16 CPUs, 0.5 CPU per agent by default, fits 16 more under the 80 percent line",
    )


def test_the_swarm_share_still_binds_when_it_equals_the_hive_slots_left():
    found = admission.room(reading(cpus=16), swarm_agents=10, max_agents=12)
    assert found == admission.Room(
        2,
        admission.CPU,
        "10 swarm agents at 0.5 CPU each by default on 16 CPUs, fits 2 more under the 40 percent swarm share",
    )


def test_the_host_cpu_line_still_binds_under_the_hive_max_agents():
    found = admission.room(reading(cpus=16, load5=12.0), swarm_agents=12, max_agents=20)
    assert (found.room, found.reason) == (1, admission.CPU)
    assert (
        found.detail
        == "five minute load 12.00 on 16 CPUs, 0.5 CPU per agent by default, fits 1 more under the 80 percent line"
    )


def test_the_host_ram_line_still_binds_under_the_hive_max_agents():
    found = admission.room(reading(cpus=64, available_mb=13 * GB, total_mb=64 * GB), swarm_agents=12, max_agents=20)
    assert found == admission.Room(
        0,
        admission.RAM,
        "13312 of 65536 MB available, 850 MB per agent, fits 0 more under the 80 percent line",
    )


def test_pending_reservations_use_up_the_room():
    found = admission.room(reading(cpus=8, load5=5.6))
    assert found.room == 1
    assert admission.refusal(found) == ""
    held = admission.room(reading(cpus=8, load5=5.6), pending=1)
    assert admission.refusal(held) == (
        "cpu: five minute load 5.60 on 8 CPUs, 0.5 CPU per agent by default with 1 pending launches, "
        "fits 0 more under the 80 percent line"
    )


def test_a_reservation_holds_until_the_room_is_spent(redis):
    assert admission.reserve(redis, "anton", "s/one", 2) == (True, 0)
    assert admission.reserve(redis, "anton", "s/two", 2) == (True, 1)
    assert admission.reserve(redis, "anton", "s/three", 2) == (False, 2)
    assert admission.reserve(redis, "anton", "s/one", 2) == (True, 2)
    assert admission.reserve(redis, "vm", "s/three", 2) == (True, 0)
    assert admission.pending(redis, "anton") == 2


def test_a_released_reservation_frees_its_room(redis):
    admission.reserve(redis, "anton", "s/one", 1)
    admission.release(redis, "anton", "s/one")
    assert admission.pending(redis, "anton") == 0
    assert admission.reserve(redis, "anton", "s/two", 1) == (True, 0)


def test_a_reservation_expires_after_its_lifetime(redis):
    assert admission.reserve(redis, "anton", "s/one", 1, ttl_ms=1) == (True, 0)
    import time

    time.sleep(0.01)
    assert admission.pending(redis, "anton") == 0
    assert admission.reserve(redis, "anton", "s/two", 1) == (True, 0)


class _Granted:
    """A Redis client logged in under a hive member's key patterns. It refuses a key as Redis 7.4 does: EVAL declares
    every key it names read and written and ZCOUNT only read, so a key the member may only read refuses EVAL."""

    def __init__(self, redis: "StoreDouble", patterns: tuple[str, ...]) -> None:
        self.redis = redis
        self.written = [pattern[1:] for pattern in patterns if pattern.startswith("~")]
        self.read = self.written + [pattern[3:] for pattern in patterns if pattern.startswith("%R~")]

    def _reach(self, key: str, patterns: list[str]) -> None:
        from redis.exceptions import NoPermissionError

        if not any(fnmatchcase(key, pattern) for pattern in patterns):
            raise NoPermissionError("No permissions to access a key")

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> Any:
        for key in keys_and_args[:numkeys]:
            self._reach(key, self.written)
        return self.redis.eval(script, numkeys, *keys_and_args)

    def time(self) -> Any:
        return self.redis.time()

    def zcount(self, name: str, low: str, high: str) -> Any:
        self._reach(name, self.read)
        return self.redis.zcount(name, low, high)


@pytest.mark.feature("hive-member-reads-every-hive-pending-admission")
def test_a_hive_member_reads_every_hives_pending_admission_through_its_read_only_grant(
    redis: "StoreDouble",
) -> None:
    admission.reserve(redis, "hive-two", "s/one", 2)
    admission.reserve(redis, "hive-one", "s/own", 2)
    admission.reserve(redis, "hive-one", "s/next", 2)
    member = cast("StoreClient", _Granted(redis, member_login.keys("hive-one")))
    assert admission.pending(member, "hive-two") == 1
    assert admission.pending(member, "hive-one") == 2


def test_pending_counts_the_reservations_that_expire_after_the_server_clock_millisecond(
    redis: "StoreDouble", monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(redis, "time", lambda: (1_000, 900_400))
    now = 1_000_900
    redis.zadd(admission.key("anton"), {"s/gone": now - 1, "s/edge": now, "s/late": now + 0.25, "s/live": now + 1})
    assert admission.pending(redis, "anton") == 2


def test_a_reservation_key_lives_in_the_swarm_keyspace():
    from scripts.swarm.keyspace import ROOT

    assert admission.key("anton") == f"{ROOT}:admission:anton"


def test_concurrent_reservations_never_pass_the_room(server):
    from tests.store_double import StoreDouble

    room, callers = 3, 12
    barrier = threading.Barrier(callers)
    results = []

    def launch(n):
        client = StoreDouble(server)
        barrier.wait()
        results.append(admission.reserve(client, "anton", f"s/agent-{n}", room)[0])

    threads = [threading.Thread(target=launch, args=(n,)) for n in range(callers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [False] * (callers - room) + [True] * room
    assert admission.pending(StoreDouble(server), "anton") == room


@pytest.mark.parametrize(
    ("reason", "category"),
    [
        ("no hive for eng has room: anton cpu: five minute load", admission.CPU),
        ("no hive for eng has room: anton ram: 10 of 64 MB", admission.RAM),
        ("no hive for eng has room: anton missing telemetry: no fresh headroom reading", admission.MISSING),
        ("no advertised Claude account has room", admission.QUOTA),
        ("account reservation is full", admission.QUOTA),
        ("worker pool node cap 40 reached", admission.NODE_CAP),
        ("no live hive takes qa", admission.PLACEMENT),
        ("no hive for eng lists the repo agentihooks", admission.PLACEMENT),
        ("no hive for eng lists the repo quota-tools", admission.PLACEMENT),
        ("quota: every account is past its handoff line", admission.QUOTA),
        ("no hive for eng advertises the claude slot account-two", admission.PLACEMENT),
    ],
)
def test_every_refusal_falls_in_one_reason(reason, category):
    assert admission.category(reason) == category


def test_status_counts_refusals_by_reason_in_a_fixed_order():
    waits = {
        "a": {"lane": "eng", "reason": "no hive for eng has room: anton ram: low"},
        "b": {"lane": "eng", "reason": "no hive for eng has room: anton cpu: busy"},
        "c": {"lane": "ci", "reason": "no advertised Claude account has room"},
        "d": {"lane": "eng", "reason": "no hive for eng has room: vm cpu: busy"},
    }
    assert admission.status_lines(waits) == ["admission refusals  cpu 2  ram 1  quota 1"]
    assert admission.status_lines({}) == []
    assert admission.REASONS == (
        "cpu",
        "ram",
        "disk",
        "quota",
        "placement",
        "node cap",
        "max agents",
        "missing telemetry",
    )


def hive_row(name, room, limit, refusal=""):
    return {"id": name, "room": room, "limit": limit, "refusal": refusal}


def test_hive_lines_name_each_hive_room_and_its_limit():
    hives = [hive_row("anton", 2, "ram: fits 2 more"), hive_row("vm", 0, "cpu: busy", "cpu: busy")]
    assert admission.hive_lines(hives) == [
        "hive anton  admission room 2  ram: fits 2 more",
        "hive vm  admission room 0  cpu: busy",
    ]


def test_binding_names_hive_admission_and_each_refusal_when_no_hive_has_room():
    hives = [
        hive_row("anton", 0, "cpu: load high", "cpu: load high"),
        hive_row("workstation", 0, "max agents: 6 of 6", "max agents: 6 of 6"),
        hive_row("vm", 0, "disk: low", "disk: low"),
    ]
    others = {"quota seats": 9, "host room": 4, "unknown": None}
    refused = (
        "binding limit hive admission, room 0: hive anton cpu: load high; "
        "hive workstation max agents: 6 of 6; hive vm disk: low"
    )
    assert admission.binding(hives, others) == refused
    assert admission.binding(hives, {"host room": 0}) == refused
    assert (
        admission.binding(hives[:1], {"host room": 0})
        == "binding limit hive admission, room 0: hive anton cpu: load high"
    )


def test_binding_names_the_smallest_room_when_hives_have_room():
    hives = [hive_row("anton", 2, "ram: fits 2"), hive_row("vm", 3, "cpu: fits 3")]
    assert admission.binding(hives, {"quota seats": 9, "host room": 4}) == "binding limit host room, room 4"
    assert admission.binding(hives, {"quota seats": 1, "host room": None}) == "binding limit quota seats, room 1"
    assert admission.binding(hives, {"quota seats": 9}) == "binding limit hive admission, room 5"
    assert admission.binding(hives, {"quota seats": 5}) == "binding limit hive admission, room 5"


def test_view_lines_join_hive_lines_and_the_binding_line_and_stay_empty_without_hives():
    hives = [hive_row("vm", 0, "cpu: busy", "cpu: busy")]
    assert admission.view_lines(hives, {"host room": 3}) == [
        "hive vm  admission room 0  cpu: busy",
        "binding limit hive admission, room 0: hive vm cpu: busy",
    ]
    assert admission.view_lines([], {"host room": 3}) == []


@pytest.mark.feature("status-names-each-hive-admission-count-a-member-may-not-read")
def test_view_lines_name_each_refused_count_and_bind_only_over_the_hives_read() -> None:
    hives = [hive_row("vm", 0, "cpu: busy", "cpu: busy")]
    refused = {"far": "No permissions to access a key"}
    assert admission.view_lines(hives, {"host room": 3}, refused) == [
        "hive vm  admission room 0  cpu: busy",
        "hive far  admission count unreadable: No permissions to access a key",
        "binding limit hive admission, room 0: hive vm cpu: busy",
    ]
    assert admission.view_lines([], {"host room": 3}, refused) == [
        "hive far  admission count unreadable: No permissions to access a key"
    ]


def test_status_report_carries_refusal_counts_for_the_ledger_page(env):
    from scripts.hive import placement_waits
    from scripts.swarm import cli, status

    store, _, _ = env
    cli.main(["sw", "create", "--repo", "/repo"])
    assert status.status_report(store, "sw", {"tasks": []})["admission"] == {}
    placement_waits.observe(store, "sw", "eng", "t1", "no hive for eng has room: anton cpu: busy", 1)
    placement_waits.observe(store, "sw", "ci", "t2", "no hive for ci has room: vm missing telemetry: none", 1)
    assert status.status_report(store, "sw", {"tasks": [{"id": "t1"}, {"id": "t2"}]})["admission"] == {
        "cpu": 1,
        "missing telemetry": 1,
    }


def test_pending_launches_lower_only_the_host_line_the_load_has_not_shown_yet():
    measured = reading(cpus=10, load5=2.0)
    assert admission.room(measured, 0) == admission.Room(
        8,
        admission.CPU,
        "0 swarm agents at 0.5 CPU each by default on 10 CPUs, fits 8 more under the 40 percent swarm share",
    )
    assert admission.room(measured, 0, pending=3).room == 8
    assert admission.room(measured, 0, pending=5) == admission.Room(
        7,
        admission.CPU,
        "five minute load 2.00 on 10 CPUs, 0.5 CPU per agent by default with 5 pending launches, fits 7 more under the 80 percent line",
    )
    assert admission.room(measured, 6, pending=1).room == 2


def test_a_reservation_holds_for_three_five_minute_load_windows(redis):
    assert admission.PENDING_MS == 900_000
    seconds, micros = redis.time()
    admission.reserve(redis, "anton", "s/one", 1)
    expiry = redis.zscore(admission.key("anton"), "s/one") - (int(seconds) * 1000 + int(micros) // 1000)
    assert 899_000 <= expiry <= 901_000
    assert 899_000 <= redis.pttl(admission.key("anton")) <= 900_000


def test_a_recorded_launch_counts_even_past_the_room(redis):
    assert admission.reserve(redis, "box", "s/one", 1) == (True, 0)
    seconds, micros = redis.time()
    admission.record(redis, "box", "s/two")
    assert admission.pending(redis, "box") == 2
    expiry = redis.zscore(admission.key("box"), "s/two") - (int(seconds) * 1000 + int(micros) // 1000)
    assert 899_000 <= expiry <= 901_000
    assert 899_000 <= redis.pttl(admission.key("box")) <= 900_000


def test_the_ram_line_counts_whole_agents_under_eighty_percent_less_pending_launches():
    measured = reading(cpus=64, available_mb=24_250, total_mb=100_000)
    line = "850 MB per agent{}, fits {} more under the 80 percent line"
    assert admission.room(measured) == admission.Room(
        5, admission.RAM, "24250 of 100000 MB available, " + line.format("", 5)
    )
    assert admission.room(measured, pending=2) == admission.Room(
        3, admission.RAM, "24250 of 100000 MB available, " + line.format(" with 2 pending launches", 3)
    )


def test_a_tie_names_the_host_line_first():
    assert admission.room(reading(cpus=10, load5=4.0), 0) == admission.Room(
        8,
        admission.CPU,
        "five minute load 4.00 on 10 CPUs, 0.5 CPU per agent by default, fits 8 more under the 80 percent line",
    )


def test_an_overloaded_host_floors_its_cpu_line_before_comparing_with_ram():
    measured = reading(cpus=1, load5=1.55, available_mb=1000, total_mb=10_000)
    assert admission.room(measured) == admission.Room(
        0,
        admission.CPU,
        "five minute load 1.55 on 1 CPUs, 0.5 CPU per agent by default, fits 0 more under the 80 percent line",
    )


def test_the_swarm_ram_share_counts_whole_agents_under_forty_percent():
    measured = reading(cpus=64, available_mb=106_250, total_mb=106_250)
    assert admission.room(measured, 0) == admission.Room(
        50, admission.RAM, "0 swarm agents at 850 MB each in 106250 MB, fits 50 more under the 40 percent swarm share"
    )


def pod(**fields):
    return reading(cpus=16, available_mb=28 * GB, total_mb=30 * GB, **fields)


def test_a_pod_memory_limit_binds_below_the_node_memory():
    measured = pod(pod_total_mb=6300, pod_available_mb=5600, pod_cpus=4.0, pod_load=0.0)
    assert admission.room(measured) == admission.Room(
        5, admission.RAM, "pod 5600 of 6300 MB available, 850 MB per agent, fits 5 more under the 80 percent line"
    )
    assert admission.room(measured, pending=2) == admission.Room(
        3,
        admission.RAM,
        "pod 5600 of 6300 MB available, 850 MB per agent with 2 pending launches, "
        "fits 3 more under the 80 percent line",
    )


def test_a_pod_cpu_limit_counts_the_pod_load_below_the_node_cpus():
    measured = pod(pod_total_mb=6300, pod_available_mb=5300, pod_cpus=2.5, pod_load=0.6)
    assert admission.room(measured, pending=1) == admission.Room(
        1,
        admission.CPU,
        "pod load 0.60 on a 2.5 CPU limit, 0.5 CPU per agent by default with 1 pending launches, "
        "fits 1 more under the 80 percent line",
    )
    assert admission.room({**measured, "pod_load": 0.0}, pending=1).room == 3


def test_a_pod_limit_binds_alone_and_needs_both_of_its_fields():
    assert admission.room(pod(pod_cpus=1.0, pod_load=0.0)).detail == (
        "pod load 0.00 on a 1 CPU limit, 0.5 CPU per agent by default, fits 1 more under the 80 percent line"
    )
    assert admission.room(pod(pod_total_mb=1400, pod_available_mb=1400)).room == 1
    for partial in ({"pod_cpus": 1.0}, {"pod_load": 0.0}, {"pod_available_mb": 0}, {"pod_total_mb": 0}):
        assert admission.room(pod(**partial)).room == admission.room(pod()).room == 25


def test_the_node_binds_when_it_is_tighter_than_the_pod():
    measured = pod(load5=12.0, pod_total_mb=64 * GB, pod_available_mb=64 * GB, pod_cpus=16.0, pod_load=0.0)
    assert admission.room(measured) == admission.Room(
        1,
        admission.CPU,
        "five minute load 12.00 on 16 CPUs, 0.5 CPU per agent by default, fits 1 more under the 80 percent line",
    )


def test_a_full_pod_refuses_on_its_memory_and_floors_at_zero():
    found = admission.room(pod(pod_total_mb=6300, pod_available_mb=600))
    assert (found.room, found.reason) == (0, admission.RAM)
    assert admission.refusal(found) == (
        "ram: pod 600 of 6300 MB available, 850 MB per agent, fits 0 more under the 80 percent line"
    )


def test_a_hive_at_its_max_agents_refuses_on_the_cap_whatever_its_headroom():
    found = admission.capped(admission.Room(5, admission.RAM, "fits 5 more"), 3, 3)
    assert found == admission.Room(0, admission.MAX_AGENTS, "3 of 3 agents on the hive, fits 0 more")
    assert admission.refusal(found) == "max agents: 3 of 3 agents on the hive, fits 0 more"


def test_a_hive_past_its_max_agents_floors_its_room_at_zero():
    assert admission.capped(admission.Room(5, admission.CPU, "fits 5 more"), 4, 3) == admission.Room(
        0, admission.MAX_AGENTS, "4 of 3 agents on the hive, fits 0 more"
    )


def test_the_max_agents_cap_binds_only_when_tighter_than_the_headroom():
    headroom = admission.Room(2, admission.RAM, "fits 2 more")
    assert admission.capped(headroom, 1, 4) == headroom
    assert admission.capped(headroom, 1, 3) == headroom
    assert admission.capped(headroom, 2, 3) == admission.Room(
        1, admission.MAX_AGENTS, "2 of 3 agents on the hive, fits 1 more"
    )


def test_a_max_agents_refusal_falls_in_its_own_reason():
    assert admission.category("no hive for eng has room: remote max agents: 3 of 3 agents") == admission.MAX_AGENTS
    assert admission.MAX_AGENTS in admission.REASONS


@pytest.mark.feature("hive-admission-pending-launches")
def test_a_released_launch_frees_its_room_at_once_while_an_unanswered_launch_holds_it(
    redis: "StoreDouble",
) -> None:
    measured = reading(cpus=8, load5=3.65)
    admission.reserve(redis, "hive-two", "s/answered", 2)
    admission.reserve(redis, "hive-two", "s/unanswered", 2)
    assert admission.room(measured, pending=admission.pending(redis, "hive-two")).room == 3
    admission.release(redis, "hive-two", "s/answered")
    assert admission.pending(redis, "hive-two") == 1
    assert admission.room(measured, pending=admission.pending(redis, "hive-two")) == admission.Room(
        4,
        admission.CPU,
        "five minute load 3.65 on 8 CPUs, 0.5 CPU per agent by default with 1 pending launches, "
        "fits 4 more under the 80 percent line",
    )
    assert admission.HOST_PERCENT == 80


def test_a_new_launch_of_a_released_name_reserves_again(redis: "StoreDouble") -> None:
    admission.reserve(redis, "anton", "s/one", 1)
    admission.release(redis, "anton", "s/one")
    assert admission.reserve(redis, "anton", "s/one", 1) == (True, 0)
    assert redis.zrange(admission.key("anton"), 0, -1) == ["s/one"]
    assert admission.pending(redis, "anton") == 1


def test_a_first_ranked_hive_refuses_on_saturated_cpu_below_the_memory_line() -> None:
    found = admission.room(reading(cpus=16, load5=28.7, available_mb=19 * GB, total_mb=64 * GB), first=True)
    assert found == admission.Room(
        0,
        admission.CPU,
        "five minute load 28.70 on 16 CPUs, 0.5 CPU per agent by default, fits 0 more under the 80 percent line",
    )


def test_a_first_ranked_hive_takes_the_lower_of_its_cpu_and_memory_room() -> None:
    found = admission.room(reading(cpus=16, load5=12.1, available_mb=19 * GB, total_mb=64 * GB), first=True)
    assert found == admission.Room(
        1,
        admission.CPU,
        "five minute load 12.10 on 16 CPUs, 0.5 CPU per agent by default, fits 1 more under the 80 percent line",
    )


def test_a_first_ranked_hive_refuses_on_saturated_pod_cpu() -> None:
    measured = reading(pod_available_mb=15000, pod_total_mb=19600, pod_cpus=4, pod_load=8.0)
    found = admission.room(measured, first=True)
    assert admission.refusal(found) == (
        "cpu: pod load 8.00 on a 4 CPU limit, 0.5 CPU per agent by default, fits 0 more under the 80 percent line"
    )


def test_a_first_ranked_hive_under_the_line_takes_one_more_agent():
    found = admission.room(reading(available_mb=2100, total_mb=10000), first=True)
    assert (found.room, found.reason) == (1, admission.RAM)


def test_pending_launches_hold_the_last_room_of_a_first_ranked_hive():
    found = admission.room(reading(available_mb=2100, total_mb=10000), pending=2, first=True)
    assert found == admission.Room(
        0,
        admission.RAM,
        "2100 of 10000 MB available, 79 percent used, 850 MB per agent with 2 pending launches, "
        "fits 0 more under the 80 percent line",
    )


def test_a_first_ranked_hive_refuses_at_eighty_percent_host_memory():
    found = admission.room(reading(available_mb=2000, total_mb=10000), first=True)
    assert admission.refusal(found) == (
        "ram: 2000 of 10000 MB available, 80 percent used, at or above the 80 percent line"
    )


def test_a_first_ranked_hive_refuses_at_eighty_percent_pod_memory() -> None:
    measured = reading(pod_available_mb=3900, pod_total_mb=19600, pod_cpus=4, pod_load=1.0)
    found = admission.room(measured, first=True)
    assert admission.refusal(found) == (
        "ram: pod 3900 of 19600 MB available, 81 percent used, at or above the 80 percent line"
    )


def test_a_first_ranked_hive_counts_pending_launches_against_pod_memory() -> None:
    measured = reading(pod_available_mb=5000, pod_total_mb=19600, pod_cpus=4, pod_load=1.0)
    found = admission.room(measured, pending=7, first=True)
    assert found == admission.Room(
        0,
        admission.RAM,
        "pod 5000 of 19600 MB available, 75 percent used, 850 MB per agent with 7 pending launches, "
        "fits 0 more under the 80 percent line",
    )


def test_a_first_ranked_hive_without_a_memory_reading_is_refused_as_missing_telemetry():
    found = admission.room({"cpus": 8, "load5": 6.2}, first=True)
    assert admission.refusal(found) == "missing telemetry: no memory reading"


def test_a_first_ranked_hive_still_refuses_below_the_disk_floor_and_without_a_reading():
    assert admission.room(reading(disk_free_gb=1, disk_floor_gb=50), first=True).reason == admission.DISK
    assert admission.room(None, first=True).reason == admission.MISSING


def test_a_first_ranked_hive_reads_pod_memory_alone_when_the_host_reading_is_partial() -> None:
    measured = {"cpus": 16, "load5": 8.0, "available_mb": 5000, "pod_available_mb": 9900, "pod_total_mb": 19600}
    found = admission.room(measured, first=True)
    assert found == admission.Room(
        7,
        admission.RAM,
        "pod 9900 of 19600 MB available, 50 percent used, 850 MB per agent, fits 7 more under the 80 percent line",
    )


def test_a_high_load_average_with_low_cpu_used_still_admits_launches() -> None:
    found = admission.room(reading(cpus=16, load5=10.9, used_cpus=4.34))
    assert found == admission.Room(
        16,
        admission.CPU,
        "4.34 of 16 CPUs used, five minute load 10.90 on 16 CPUs, 0.5 CPU per agent by default, "
        "fits 16 more under the 80 percent line",
    )
    assert admission.room(reading(cpus=16, load5=13.0, used_cpus=6.3)).room == 13


def test_used_cpu_refuses_a_busy_node_whatever_its_load_average() -> None:
    found = admission.room(reading(cpus=8, load5=0.5, used_cpus=6.2))
    assert (found.room, found.reason) == (0, admission.CPU)
    assert admission.room(reading(cpus=4, load5=0.0, used_cpus=2.1, total_mb=10**6, available_mb=10**6)).room == 2


def test_used_cpu_room_counts_pending_launches() -> None:
    found = admission.room(reading(cpus=16, load5=0.0, used_cpus=4.0), pending=3)
    assert (found.room, found.reason) == (14, admission.CPU)
    assert found.detail.endswith(
        "0.5 CPU per agent by default with 3 pending launches, fits 14 more under the 80 percent line"
    )


def test_the_load_average_guard_binds_only_once_used_cpu_reaches_the_swarm_share() -> None:
    found = admission.room(reading(cpus=16, load5=13.0, used_cpus=6.4))
    assert found == admission.Room(
        0,
        admission.CPU,
        "6.40 of 16 CPUs used, five minute load 13.00 on 16 CPUs with CPU used at or above the 40 percent swarm share, "
        "fits 0 more",
    )
    assert admission.room(reading(cpus=16, load5=12.8, used_cpus=6.4)).room == 12
    assert admission.room(reading(cpus=16, load5=12.81, used_cpus=6.39)).room == 12


@pytest.mark.feature("hive-admission-guard-own-cpu")
def test_one_quiet_cpu_reading_opens_no_room_while_the_five_minute_cpu_used_holds_the_guard() -> None:
    found = admission.room(reading(cpus=16, load5=14.3, used_cpus=6.07, used_cpus5=9.5))
    assert found == admission.Room(
        0,
        admission.CPU,
        "6.07 of 16 CPUs used, five minute load 14.30 on 16 CPUs with five minute CPU used 9.50 at or above the "
        "40 percent swarm share, fits 0 more",
    )
    assert admission.room(reading(cpus=16, load5=14.3, used_cpus=6.4, used_cpus5=5.0)).room == 0
    assert admission.room(reading(cpus=16, load5=12.8, used_cpus=6.07, used_cpus5=9.5)).room == 13
    assert admission.room(reading(cpus=16, load5=14.3, used_cpus=7.0, used_cpus5=7.0)).detail == (
        "7.00 of 16 CPUs used, five minute load 14.30 on 16 CPUs with CPU used at or above the 40 percent swarm share, "
        "fits 0 more"
    )


@pytest.mark.feature("hive-admission-guard-own-cpu")
def test_an_empty_pod_hive_on_a_busy_node_gets_the_used_cpu_room() -> None:
    found = admission.room(reading(cpus=16, load5=20.84, used_cpus=8.96, pod_cpus=7.0, pod_load=0.27))
    assert found == admission.Room(
        7,
        admission.CPU,
        "8.96 of 16 CPUs used, five minute load 20.84 on 16 CPUs, 0.5 CPU per agent by default, "
        "fits 7 more under the 80 percent line",
    )


@pytest.mark.feature("hive-admission-guard-own-cpu")
def test_the_load_average_guard_binds_on_a_pod_hive_once_its_own_load_reaches_the_swarm_share() -> None:
    found = admission.room(reading(cpus=16, load5=13.0, used_cpus=9.0, pod_cpus=16.0, pod_load=6.4))
    assert found == admission.Room(
        0,
        admission.CPU,
        "9.00 of 16 CPUs used, five minute load 13.00 on 16 CPUs with pod load 6.40 at or above the 40 percent "
        "swarm share, fits 0 more",
    )
    assert admission.room(reading(cpus=16, load5=13.0, used_cpus=9.0, pod_cpus=16.0, pod_load=6.39)).room == 7


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_a_published_cpu_reservation_floors_the_room_a_busy_node_closed() -> None:
    found = admission.room(reading(cpus=32, load5=29.0, used_cpus=28.9, pod_load=0.1, pod_cpu_request=15.0))
    assert found == admission.Room(
        23,
        admission.CPU,
        "28.90 of 32 CPUs used, five minute load 29.00 on 32 CPUs, kept to its 15 CPU reservation, "
        "0.5 CPU per agent by default, fits 23 more under the 80 percent line",
    )


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_a_cpu_reservation_already_spent_leaves_the_guarded_room_unchanged() -> None:
    base = reading(cpus=32, load5=29.0, used_cpus=28.9, pod_load=15.0)
    expected = admission.Room(
        0,
        admission.CPU,
        "28.90 of 32 CPUs used, five minute load 29.00 on 32 CPUs with pod load 15.00 at or above the "
        "40 percent swarm share, fits 0 more",
    )
    assert admission.room(base) == expected
    assert admission.room({**base, "pod_cpu_request": 15.0}) == expected


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_a_pod_reading_without_a_cpu_reservation_gets_no_floor() -> None:
    found = admission.room(reading(cpus=16, load5=13.5, used_cpus=9.0, pod_load=7.0))
    assert found == admission.Room(
        0,
        admission.CPU,
        "9.00 of 16 CPUs used, five minute load 13.50 on 16 CPUs with pod load 7.00 at or above the 40 percent "
        "swarm share, fits 0 more",
    )


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_a_bare_host_reading_without_a_cpu_reservation_gets_no_floor() -> None:
    found = admission.room(reading(cpus=16, load5=13.5, used_cpus=9.0))
    assert found == admission.Room(
        0,
        admission.CPU,
        "9.00 of 16 CPUs used, five minute load 13.50 on 16 CPUs with CPU used at or above the 40 percent "
        "swarm share, fits 0 more",
    )


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_memory_still_binds_under_a_cpu_reservation_floor() -> None:
    found = admission.room(
        reading(
            cpus=32, load5=29.0, used_cpus=28.9, pod_load=0.1, pod_cpu_request=15.0, available_mb=14000, total_mb=65536
        )
    )
    assert (found.room, found.reason) == (1, admission.RAM)


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_a_pod_reading_with_pod_load_and_no_agents_keeps_the_half_cpu_room() -> None:
    found = admission.room(reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 0, "codex": 0}))
    assert (found.room, found.reason) == (12, admission.CPU)


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_a_workstation_reading_with_agents_and_no_pod_load_keeps_the_half_cpu_room() -> None:
    found = admission.room(reading(cpus=16, load5=4.0, agents={"claude": 9}))
    assert (found.room, found.reason) == (17, admission.CPU)


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_a_pod_reading_of_six_point_seven_cores_over_nine_agents_admits_at_three_quarters_of_a_cpu_each() -> None:
    measured = reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 6, "codex": 3})
    assert admission.agent_cpu(measured) == admission.AgentCpu(75, "measured from pod load 6.70 over 9 agents")
    assert admission.room(measured) == admission.Room(
        8,
        admission.CPU,
        "pod load 6.70 on a 16 CPU limit, 0.75 CPU per agent measured from pod load 6.70 over 9 agents, "
        "fits 8 more under the 80 percent line",
    )


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_a_pod_reading_with_no_agents_admits_at_half_a_cpu_by_default() -> None:
    measured = reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 0, "codex": 0})
    assert admission.agent_cpu(measured) == admission.AgentCpu(50, "by default")
    assert admission.room(measured).detail == (
        "pod load 6.70 on a 16 CPU limit, 0.5 CPU per agent by default, fits 12 more under the 80 percent line"
    )


@pytest.mark.feature("hive-admission-measured-agent-cpu")
@pytest.mark.parametrize("fields", [{"pod_load": 6.7}, {"pod_load": 6.7, "agents": {}}, {"agents": {"claude": 9}}])
def test_a_reading_without_running_agents_or_pod_load_takes_the_default_figure(fields: dict[str, Any]) -> None:
    assert admission.agent_cpu(reading(**fields)) == admission.AgentCpu(50, "by default")


@pytest.mark.feature("hive-admission-measured-agent-cpu")
@pytest.mark.parametrize(
    ("load", "agents", "centi"), [(6.7, 9, 75), (6.3, 9, 70), (1.1, 2, 55), (5.05, 5, 105), (2.0, 9, 50)]
)
def test_the_measured_figure_rounds_up_to_the_next_twentieth_and_never_drops_below_half_a_cpu(
    load: float, agents: int, centi: int
) -> None:
    found = admission.agent_cpu(reading(pod_load=load, agents={"claude": agents}))
    assert found == admission.AgentCpu(centi, f"measured from pod load {load:.2f} over {agents} agents")


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_the_agent_cpu_setting_overrides_the_measured_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "1")
    measured = reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 9})
    assert admission.agent_cpu(measured) == admission.AgentCpu(100, "set by AGENTIHOOKS_HIVE_AGENT_CPU")
    assert admission.room(measured).detail == (
        "pod load 6.70 on a 16 CPU limit, 1 CPU per agent set by AGENTIHOOKS_HIVE_AGENT_CPU, "
        "fits 6 more under the 80 percent line"
    )
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "0.7")
    assert admission.room(reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=5.8)).room == 10
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", "0.29")
    assert admission.agent_cpu(measured) == admission.AgentCpu(29, "set by AGENTIHOOKS_HIVE_AGENT_CPU")


@pytest.mark.feature("hive-admission-measured-agent-cpu")
@pytest.mark.parametrize("value", ["", "0", "0.001", "-1", "half", "nan", "inf"])
def test_an_agent_cpu_setting_that_names_no_cpu_leaves_the_measured_figure(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_AGENT_CPU", value)
    measured = reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 9})
    assert admission.agent_cpu(measured) == admission.AgentCpu(75, "measured from pod load 6.70 over 9 agents")
    assert admission.room(measured).room == 8


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_a_reading_taken_after_a_stale_one_has_no_pod_load_and_takes_the_default_figure(
    redis: "StoreDouble",
) -> None:
    stale = reading(pod_cpus=7.0, pod_cpu_usec=1_000_000, pod_load=6.7, agents={"claude": 9}, measured_at=0)
    redis.set(headroom.key("h1"), json.dumps(stale))
    now = headroom.STALE_MS + 1
    previous = headroom.read(redis, "h1", now)
    assert previous is None
    pod = {"pod_cpus": 7.0, "pod_cpu_usec": 2_000_000, **headroom._load(2_000_000, now, previous)}
    assert admission.agent_cpu(reading(agents={"claude": 9}, **pod)) == admission.AgentCpu(50, "by default")


@pytest.mark.feature("hive-admission-measured-agent-cpu")
def test_the_swarm_share_counts_swarm_agents_at_the_measured_figure() -> None:
    measured = reading(cpus=16, load5=0.0, pod_cpus=16.0, pod_load=6.7, agents={"claude": 9})
    assert admission.room(measured, swarm_agents=2) == admission.Room(
        6,
        admission.CPU,
        "2 swarm agents at 0.75 CPU each measured from pod load 6.70 over 9 agents on 16 CPUs, "
        "fits 6 more under the 40 percent swarm share",
    )


@pytest.mark.feature("hive-admission-measured-agent-cpu")
@pytest.mark.parametrize(
    ("fields", "detail"),
    [
        ({"load5": 4.0}, "five minute load 4.00 on 16 CPUs"),
        ({"load5": 0.0, "used_cpus": 4.0}, "4.00 of 16 CPUs used, five minute load 0.00 on 16 CPUs"),
    ],
)
def test_each_host_cpu_line_names_the_measured_figure_and_its_source(fields: dict[str, Any], detail: str) -> None:
    found = admission.room(reading(cpus=16, pod_cpus=64.0, pod_load=6.7, agents={"claude": 9}, **fields))
    assert found == admission.Room(
        11,
        admission.CPU,
        f"{detail}, 0.75 CPU per agent measured from pod load 6.70 over 9 agents, fits 11 more under the 80 percent line",
    )
