"""One hive with a masters member reads as one hive in the status lines, the findings and the hive metrics."""

import json
import time
from typing import Any, cast

import pytest

from scripts.doctor import detect, hive_pools
from scripts.hive import auth, headroom, launch, pod_identity, registry
from scripts.swarm import cli, metrics_service, metrics_swarm, probe, status
from scripts.swarm.health import hive_writes, missing_pods, quiet_hives, slow_links, urgent_hold
from scripts.swarm.health.findings import MINUTE_MS, Finding
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import deployed

pytestmark = pytest.mark.unit

SLUG, HIVE, PART = "sw", "main", "part"
NAME, CODE = "hive-ab23", "hive-cd45"
MEMBER = f"The masters member {CODE} of hive {NAME}"
FULL = "cpu: five minute load 7.00 on 8 CPUs, fits 0 more"
QUIET = registry.QUIET_MS + MINUTE_MS


@pytest.fixture
def now() -> int:
    return int(time.time() * 1000)


@pytest.fixture
def store(now: int, monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    held = RedisStore(cast(Any, StoreDouble()))
    held.create(SwarmConfig(SLUG, "agentihooks", 1, 1))
    for hive_id, name in ((HIVE, NAME), (PART, CODE)):
        registry.update(held.redis, hive_id, ["ui=no", f"name={name}"])
        registry.beat(held.redis, hive_id, {"heartbeat_at": now})
    auth.link(held.redis, {PART: HIVE})
    monkeypatch.setattr(status, "now_ms", lambda: now)
    return held


def beat(store: RedisStore, hive_id: str, **fields: Any) -> None:
    registry.beat(store.redis, hive_id, fields)


def found(store: RedisStore, kind: str) -> list[tuple[str, str]]:
    """The subject and summary of each finding of the kind that the whole status pass raises."""
    rows = status.findings(store, SLUG, store.config(SLUG), [], [])
    return [(row["subject"], row["summary"]) for row in rows if row["kind"] == kind]


def rooms(monkeypatch: pytest.MonkeyPatch, *hives: dict[str, Any]) -> None:
    monkeypatch.setattr(launch, "live_hives", lambda _store, _pending=None: [dict(hive) for hive in hives])
    monkeypatch.setattr("scripts.swarm.capacity.accounts", lambda *_args, **_kept: [])


def room(hive_id: str, name: str, free: int) -> dict[str, Any]:
    return {"id": hive_id, "name": name, "room": free, "limit": FULL, "refusal": "" if free else FULL}


@pytest.mark.feature("hive-masters-part")
def test_the_status_line_shows_one_hive_with_its_own_room(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    rooms(monkeypatch, room(HIVE, NAME, 0), room(PART, CODE, 2))

    assert cli.hive_admission(store, SLUG) == {
        "hives": [{"hive": HIVE, "room": 0, "limit": FULL}],
        "lines": [
            f"hive {HIVE}  admission room 0  {FULL}",
            f"binding limit hive admission, room 0: hive {HIVE} {FULL}",
        ],
    }


@pytest.mark.feature("hive-masters-part")
def test_a_live_masters_member_of_a_hive_that_is_down_shows_as_that_hive(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms(monkeypatch, room(PART, CODE, 2))

    [shown], refused = status.shown_hives(store)

    assert (shown["id"], shown["name"], shown["room"], refused) == (HIVE, NAME, 2, {})


@pytest.mark.feature("hive-masters-part")
def test_a_refused_count_of_the_masters_member_is_named_on_its_hive_unless_the_hive_is_read(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    hive, why = room(HIVE, NAME, 1), "No permissions to access a key"
    monkeypatch.setattr(status, "readable_hives", lambda _store: ([], {PART: why}))
    assert status.shown_hives(store) == ([], {HIVE: why})
    monkeypatch.setattr(status, "readable_hives", lambda _store: ([hive], {PART: why}))
    assert status.shown_hives(store) == ([hive], {})


@pytest.mark.feature("hive-masters-part")
def test_a_refused_count_of_the_hive_stays_whatever_its_masters_member_reads(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = {HIVE: "No permissions to access a key"}
    monkeypatch.setattr(status, "readable_hives", lambda _store: ([room(PART, CODE, 2)], refused))

    assert status.shown_hives(store) == ([], refused)


@pytest.mark.feature("hive-masters-part")
def test_placement_still_reads_the_two_members_apart(store: RedisStore) -> None:
    assert {hive["id"] for hive in status.readable_hives(store)[0]} == {HIVE, PART}


@pytest.mark.feature("hive-masters-part")
def test_the_urgent_hold_names_the_full_hive_once_whatever_room_its_masters_member_has(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    rooms(monkeypatch, room(HIVE, NAME, 0), room(PART, CODE, 2))

    assert urgent_hold.hives_full(store) == f"no hive has admission room: {NAME} cpu"


@pytest.mark.feature("hive-masters-part")
def test_a_quiet_masters_member_is_found_and_named_inside_its_live_hive(store: RedisStore, now: int) -> None:
    beat(store, PART, heartbeat_at=now - QUIET)

    assert found(store, quiet_hives.KIND) == [(f"{HIVE}/{PART}", f"{MEMBER} has sent no heartbeat for 61 minutes")]


@pytest.mark.feature("hive-masters-part")
def test_a_quiet_hive_and_its_quiet_masters_member_are_one_finding_that_names_both(store: RedisStore, now: int) -> None:
    beat(store, HIVE, heartbeat_at=now - QUIET)
    beat(store, PART, heartbeat_at=now - QUIET - 1)

    [finding] = quiet_hives.findings(store.redis, now)

    assert (finding.subject, finding.summary) == (HIVE, f"Hive {NAME} has sent no heartbeat for 61 minutes")
    assert finding.evidence == (
        f"last heartbeat at {now - QUIET}",
        f"masters member {CODE} last heartbeat at {now - QUIET - 1}",
    )


@pytest.mark.feature("hive-masters-part")
def test_a_masters_member_short_of_a_pod_is_found_and_named_inside_its_hive(
    store: RedisStore, now: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    since = now - missing_pods.MINUTES * MINUTE_MS
    beat(store, PART, **{"heartbeat_at": now, registry.WANTED: 2, registry.SHORT_SINCE: since})

    assert found(store, missing_pods.KIND) == [
        (f"{HIVE}/{PART}", f"{MEMBER} has had 0 of its 2 pods live for 10 minutes")
    ]


@pytest.mark.feature("hive-masters-part")
def test_a_slow_link_and_a_failing_write_of_a_masters_member_are_named_inside_its_hive(
    store: RedisStore, now: int
) -> None:
    late = now - slow_links.LATE_MS - 1000
    failure = {"step": "config", "error": "refused", "count": 3}
    beat(store, PART, heartbeat_at=late, daemon_write_failures=[failure])

    assert found(store, slow_links.KIND) == [(f"{HIVE}/{PART}", f"{MEMBER} last beat 31 seconds ago")]
    written = [(f"{HIVE}/{PART}/config", f"{MEMBER} keeps failing its config step")]
    assert found(store, "daemon write failure") == written
    assert [(each.subject, each.summary) for each in hive_writes.findings(store.redis)] == written


@pytest.mark.feature("hive-masters-part")
def test_a_masters_member_without_a_headroom_reading_is_named_inside_its_hive(store: RedisStore, now: int) -> None:
    measure(store, HIVE, now)

    [finding] = detect._headroom(store, now)

    assert finding.subject == f"{HIVE}/{PART}"
    assert finding.evidence[0] == f"the masters member {CODE} of hive {NAME}"


def measure(store: RedisStore, hive_id: str, at: int, **limits: float) -> None:
    reading = {"cpus": 16, "load5": 2.0, "available_mb": 40_000, "total_mb": 64_000, "measured_at": at, **limits}
    store.redis.set(headroom.key(hive_id), json.dumps(reading))


@pytest.mark.feature("hive-masters-part")
def test_the_hive_metric_has_one_row_that_is_the_hives_own(store: RedisStore, now: int) -> None:
    beat(store, HIVE, heartbeat_at=now - 30_000)

    [row] = metrics_service.hive_rows(store, SLUG, now)

    assert (row["hive"], row["name"], row["live"], row["heartbeat_age_s"]) == (HIVE, NAME, 1, 30.0)


@pytest.mark.feature("hive-masters-part")
def test_the_headroom_metric_counts_the_server_once_and_adds_the_limits_of_the_two(store: RedisStore, now: int) -> None:
    measure(store, HIVE, now, pod_cpus=8, pod_load=3.0, pod_total_mb=20_000, pod_available_mb=5_000)
    measure(store, PART, now - 1, pod_cpus=2, pod_load=0.5, pod_total_mb=4_000, pod_available_mb=1_000)

    rows = metrics_service.headroom_rows(store, SLUG, now)

    assert {(row["hive"], row["name"], row["measured_at_ms"]) for row in rows} == {(HIVE, NAME, now)}
    assert [(row["scope"], row["resource"], row["available"], row["total"]) for row in rows] == [
        ("host", "cpu", 14.0, 16.0),
        ("host", "memory", 40_000.0, 64_000.0),
        ("pod", "cpu", 6.5, 10.0),
        ("pod", "memory", 6_000.0, 24_000.0),
    ]


@pytest.mark.feature("hive-masters-part")
def test_without_a_link_each_member_reads_as_the_hive_it_is(store: RedisStore, now: int) -> None:
    auth.link(store.redis, {PART: ""})
    for hive_id in (HIVE, PART):
        beat(store, hive_id, heartbeat_at=now - QUIET)

    raised: list[Finding] = quiet_hives.findings(store.redis, now)

    assert [(each.subject, each.summary) for each in raised] == [
        (HIVE, f"Hive {NAME} has sent no heartbeat for 61 minutes"),
        (PART, f"Hive {CODE} has sent no heartbeat for 61 minutes"),
    ]
    assert [row["hive"] for row in metrics_service.hive_rows(store, SLUG, now)] == [HIVE, PART]


@pytest.mark.feature("hive-masters-part")
def test_the_room_of_a_deployed_swarm_names_the_hive_once(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    taking = [{**(registry.show(store.redis, hive_id) or {}), "room": 3} for hive_id in (HIVE, PART)]
    monkeypatch.setattr(deployed, "readable_hives", lambda _store: (taking, {}))

    read = deployed._hive_pool_room(store, SLUG)

    assert read is not None
    assert (read.room, read.reason) == (6, f"hive admission room across {HIVE}")


@pytest.mark.feature("hive-masters-part")
def test_a_masters_member_forms_no_worker_pool_of_its_own(store: RedisStore, now: int) -> None:
    later = now + hive_pools.DOWN_MS
    measure(store, HIVE, now)
    measure(store, PART, now, cpus=4)
    registry.update(store.redis, PART, ["draining=yes"])
    assert hive_pools.read(store, SLUG, now) == []

    beat(store, HIVE, heartbeat_at=later)
    measure(store, HIVE, later)

    assert hive_pools.read(store, SLUG, later) == []


@pytest.mark.feature("hive-masters-part")
def test_an_agent_on_the_masters_member_of_the_workstation_hive_counts_on_the_workstation(store: RedisStore) -> None:
    registry.update(store.redis, HIVE, ["ui=yes"])
    agents = [{"runtime_target": {"host_id": hive_id}} for hive_id in (HIVE, PART, "other")]

    assert metrics_swarm.placement_counts(store.redis, agents) == {"workstation_agents": 2, "hive_agents": 1}


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The probe reads no repository, so it asks GitHub nothing."""

    def refused(*_args: Any) -> None:
        raise OSError("no repository")

    monkeypatch.setattr("scripts.swarm.publish.local_repository", refused)


@pytest.mark.feature("hive-masters-part")
@pytest.mark.usefixtures("offline")
def test_the_probe_counts_one_hive_and_fails_while_its_masters_member_is_lost(store: RedisStore, now: int) -> None:
    def line() -> str:
        return probe.run(store, SLUG, cast(Any, None), now)[0].line()

    assert line() == "pass\tevery hive live\t1 of 1 live"
    beat(store, PART, heartbeat_at=now - registry.LIVE_MS - 1)
    assert line() == f"fail\tevery hive live\t1 of 1 live, lost masters member {CODE} of hive {HIVE}"


@pytest.mark.feature("hive-masters-part")
@pytest.mark.usefixtures("offline")
def test_the_probe_counts_the_launches_of_a_masters_member_on_its_hive(store: RedisStore, now: int) -> None:
    for lane, hive_id in (("eng", HIVE), ("master", PART)):
        name = store.next_name(SLUG, lane)
        seat = f"{lane}-{name}@{SLUG}"
        store.start_execution(SLUG, AgentRecord(name, lane, lane, harness="claude", seat=seat, hive=hive_id))
        started = {"agent": name, "state": "started", "at": now}
        store.redis.hset(store.key(SLUG, "launches"), name, json.dumps(started))

    names = [each.name for each in probe.run(store, SLUG, cast(Any, None), now)]

    assert [name for name in names if name.startswith("launch success")] == [
        f"launch success hive {HIVE} harness claude"
    ]
