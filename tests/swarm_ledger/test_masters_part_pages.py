"""The home page and the Hives table show a hive with a masters member as one hive with one agent number."""

import json
import threading
import time
from collections.abc import Callable
from typing import Any, cast

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import hives_links_beside_reads, one_agent_count
from scripts.hive import auth, cli, headroom, launch, registry
from scripts.storage.errors import NotPermitted
from scripts.swarm import commands, fresh_proof
from scripts.swarm import store as stores
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger.api import hives, monitor

pytestmark = pytest.mark.unit

SLUG, HIVE, PART = "sw", "main", "part"
OWN_LIMITS = {"pod_total_mb": 8_000, "pod_available_mb": 5_000, "pod_cpus": 4.0, "pod_load": 1.0}


@pytest.fixture
def now() -> int:
    return int(time.time() * 1000)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, now: int) -> RedisStore:
    """A hive with a worker and a triggered worker, and its masters member with a master and a slave."""
    from tests.store_double import StoreDouble

    held = RedisStore(cast(Any, StoreDouble()))
    monkeypatch.setattr(commands, "hive_id", lambda: "elsewhere")
    monkeypatch.setattr(cli, "redis_client", lambda: held.redis)
    monkeypatch.setattr(stores, "redis_client", lambda: held.redis)
    held.create(SwarmConfig(SLUG, "agentihooks", 1, 1))
    for hive_id, name in ((HIVE, "hive-jr63"), (PART, "hive-cd45")):
        registry.update(held.redis, hive_id, ["ui=no", f"name={name}", "max-agents=9"])
        registry.beat(held.redis, hive_id, {"heartbeat_at": now})
    named = [agent(held, lane, home) for lane, home in (("eng", HIVE), ("eng", HIVE), ("master", PART))]
    measure(held, HIVE, now, named[:1])
    measure(held, PART, now, [named[2], "outside"])
    auth.link(held.redis, {PART: HIVE})
    return held


def agent(store: RedisStore, lane: str, hive_id: str) -> str:
    """Start one agent of the lane on the member and return its name."""
    name = store.next_name(SLUG, lane)
    seat = f"master@{SLUG}" if lane == "master" else f"{name}@{SLUG}"
    record = AgentRecord(name, lane, lane, harness="claude", seat=seat, hive=hive_id)
    return store.start_execution(SLUG, record).name


def measure(store: RedisStore, hive_id: str, at: int, names: list[str], **limits: float) -> None:
    """Write one headroom reading that names these open Claude sessions."""
    reading = {
        **{"cpus": 16, "load5": 2.0, "available_mb": 40_000, "total_mb": 64_000, "pending": 0, "measured_at": at},
        **{"agents": {"claude": len(names)}, "sessions": {"claude": names, "codex": []}},
        **limits,
    }
    store.redis.set(headroom.key(hive_id), json.dumps(reading))


def quiet(store: RedisStore, hive_id: str, at: int) -> None:
    registry.beat(store.redis, hive_id, {"heartbeat_at": at})


@pytest.mark.feature("hive-masters-part")
def test_the_home_page_shows_and_counts_one_hive_with_all_its_agents(store: RedisStore, now: int) -> None:
    shown = monitor.view(store, now)

    assert shown["hives"] == {"live": 1, "measured": 1, "rows": [{"name": "hive-jr63", "agents": 4}]}
    assert shown["agents"] == {"total": 4, "of": 1, "claude": 4, "codex": 0}


@pytest.mark.feature("hive-masters-part")
def test_the_hives_table_shows_one_row_with_all_its_agents_and_its_master(store: RedisStore, now: int) -> None:
    [row] = hives.view(store, now)

    assert (row["id"], row["name"], row["agents"], row["live"]) == (HIVE, "hive-jr63", 4, True)
    assert (row["master"]["slug"], row["master"]["name"].partition("@")[0]) == (SLUG, "master")
    assert row["parts"] == [{"id": PART, "name": "hive-cd45", "live": True, "heartbeat_at": now}]


@pytest.mark.feature("hive-masters-part")
def test_without_a_link_the_same_two_members_stay_two_hives(store: RedisStore, now: int) -> None:
    auth.link(store.redis, {PART: ""})

    assert monitor.view(store, now)["hives"]["rows"] == [
        {"name": "hive-cd45", "agents": 2},
        {"name": "hive-jr63", "agents": 2},
    ]
    assert {row["id"]: (row["agents"], row["parts"]) for row in hives.view(store, now)} == {
        HIVE: (2, []),
        PART: (2, []),
    }


@pytest.mark.feature("hive-masters-part")
def test_the_login_rows_of_a_part_stay_on_its_hives_row(store: RedisStore, now: int) -> None:
    login = {"slot": 1, "account": "luna", "ends": 5}
    registry.beat(store.redis, PART, {"heartbeat_at": now, "master_logins": [login]})

    [row] = hives.view(store, now)

    assert row["master_logins"] == [login]


@pytest.mark.feature("hive-masters-part")
def test_a_part_that_stopped_beating_shows_as_lost_on_its_live_hive_however_long_ago(
    store: RedisStore, now: int
) -> None:
    quiet(store, PART, now - hives.GONE_MS - 1)

    [row] = hives.view(store, now)

    assert row["live"]
    assert [(part["id"], part["live"]) for part in row["parts"]] == [(PART, False)]
    assert monitor.view(store, now)["hives"]["live"] == 1


@pytest.mark.feature("hive-masters-part")
def test_a_live_part_of_a_quiet_hive_counts_as_that_hive_on_the_home_page(store: RedisStore, now: int) -> None:
    quiet(store, HIVE, now - registry.LIVE_MS - 1)

    assert monitor.view(store, now)["hives"]["rows"] == [{"name": "hive-jr63", "agents": 4}]
    [row] = hives.view(store, now)
    assert (row["id"], row["live"], row["parts"][0]["live"]) == (HIVE, False, True)


@pytest.mark.feature("hive-masters-part")
def test_a_hive_silent_for_a_day_keeps_its_row_while_its_part_lives_and_leaves_with_it(
    store: RedisStore, now: int
) -> None:
    quiet(store, HIVE, now - hives.GONE_MS - 1)

    assert [(row["id"], row["agents"]) for row in hives.view(store, now)] == [(HIVE, 4)]
    assert monitor.view(store, now)["hives"]["rows"] == [{"name": "hive-jr63", "agents": 4}]
    assert one_agent_count.equal() is True

    quiet(store, PART, now - hives.GONE_MS - 1)
    assert hives.view(store, now) == []


@pytest.mark.feature("hive-masters-part")
def test_a_hive_whose_part_reports_no_load_counts_as_not_measured(store: RedisStore, now: int) -> None:
    store.redis.delete(headroom.key(PART))

    assert monitor.view(store, now)["hives"]["measured"] == 0


@pytest.mark.feature("hive-masters-part")
def test_a_part_adds_only_the_load_its_own_limits_hold(store: RedisStore, now: int) -> None:
    alone = monitor.view(store, now)
    assert (alone["cpu"], alone["memory"]) == ({"used": 2.0, "cores": 16}, {"used_mb": 24_000, "total_mb": 64_000})

    measure(store, HIVE, now, ["eng@1"], **OWN_LIMITS)
    measure(store, PART, now, ["m@1"], **OWN_LIMITS)

    both = monitor.view(store, now)
    assert (both["cpu"], both["memory"]) == ({"used": 2.0, "cores": 8.0}, {"used_mb": 6_000, "total_mb": 16_000})


@pytest.mark.feature("hive-masters-part")
def test_a_request_for_the_part_answers_with_its_hive(store: RedisStore, now: int) -> None:
    assert hives.one(store, PART, now)["id"] == HIVE


@pytest.mark.feature("hive-masters-part")
def test_the_live_count_check_passes_with_a_part_and_fails_once_a_place_leaves_it_out(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert one_agent_count.equal() is True
    monkeypatch.setattr(one_agent_count, "listed", lambda: {HIVE: 2})
    assert one_agent_count.equal() is False


class Rounds:
    """Answers the store requests that wait at the same moment together, and counts how often it did."""

    def __init__(self) -> None:
        self.count = 0
        self._lock = threading.Lock()
        self._open: threading.Event | None = None

    def wait(self) -> None:
        with self._lock:
            held, first = self._open or threading.Event(), self._open is None
            self._open = held
            self.count += first
        if not first:
            assert held.wait(10)
            return
        time.sleep(0.03)
        with self._lock:
            self._open = None
        held.set()


@pytest.fixture
def rounds_of(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], object]], int]:
    """How many store rounds a read waits for. A thread that a busy machine starts late can add one, never take one."""
    from scripts.inbox.record_client import StoreClient
    from tests.store_double_client import MemoryRecords

    rounds: list[Rounds] = []
    run = MemoryRecords._run  # pyright: ignore[reportPrivateUsage]

    def waited(self: Any, call: Any) -> Any:
        if rounds:
            rounds[-1].wait()
        return run(self, call)

    monkeypatch.setattr(MemoryRecords, "_run", waited)
    monkeypatch.setattr(StoreClient, "on_records", lambda *_: True)

    def counted(read: Callable[[], object]) -> int:
        read()
        rounds.append(Rounds())
        read()
        return rounds.pop().count

    return counted


@pytest.mark.feature("hives-links-beside-first-reads")
def test_the_member_links_add_no_store_round_to_the_hives_answer(
    store: RedisStore, now: int, rounds_of: Callable[[Callable[[], object]], int], monkeypatch: pytest.MonkeyPatch
) -> None:
    [logins, *_] = RedisStateStore(store.redis, "credentials", auth.PREFIX).keys
    other = json.dumps({"revision": 1, "value": ""})
    store.redis.hset(logins, mapping={f"member.other{number}": other for number in range(500)})
    links = auth.parts(store.redis)
    assert links == {PART: HIVE}
    alone = rounds_of(lambda: auth.parts(store.redis))
    with monkeypatch.context() as patched:
        patched.setattr(auth, "parts", lambda _: links)
        rows = hives.view(store, now)
        without = min(rounds_of(lambda: hives.view(store, now)) for _ in range(3))
    whole: list[int] = []
    while len(whole) < 10 and min(whole, default=without + 1) > without:
        whole.append(rounds_of(lambda: hives.view(store, now)))
    print("store rounds: links", alone, "answer", whole, "answer with the links at hand", without)
    assert alone > 1
    assert min(whole) <= without
    assert hives.view(store, now) == rows


@pytest.mark.feature("hives-links-beside-first-reads")
def test_a_login_that_may_not_read_the_links_still_gets_every_row(
    store: RedisStore, now: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_: object) -> dict[str, str]:
        raise NotPermitted("no permission to read the links")

    monkeypatch.setattr(auth, "parts", refused)
    assert {row["id"]: (row["agents"], row["parts"]) for row in hives.view(store, now)} == {
        HIVE: (2, []),
        PART: (2, []),
    }


@pytest.mark.feature("hives-links-beside-first-reads")
def test_links_that_do_not_come_in_time_fail_the_answer(
    store: RedisStore, now: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def late(_: object) -> dict[str, str]:
        raise TimeoutError("the links came too late")

    monkeypatch.setattr(auth, "parts", late)
    with pytest.raises(TimeoutError, match="the links came too late"):
        hives.view(store, now)


@pytest.mark.feature("hives-links-beside-first-reads")
def test_an_answer_that_failed_does_not_wait_for_the_links(
    store: RedisStore, now: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    answered, in_time = threading.Event(), list[bool]()

    def slow(_: object) -> dict[str, str]:
        in_time.append(answered.wait(10))
        return {}

    def failed(*_: object) -> None:
        raise ConnectionError("the store is gone")

    monkeypatch.setattr(auth, "parts", slow)
    monkeypatch.setattr(launch, "in_few_rounds", failed)
    with pytest.raises(ConnectionError, match="the store is gone"):
        hives.view(store, now)
    answered.set()
    assert False not in in_time


@pytest.mark.feature("hives-links-beside-first-reads")
def test_the_registered_check_fails_once_the_links_wait_for_the_first_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["hives-links-beside-reads"]
    assert check is hives_links_beside_reads.beside
    assert check() is True

    def after(store: Any, _: int) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = launch.in_few_rounds(store, {}, lambda _: [])
        auth.parts(store.redis)
        return rows

    monkeypatch.setattr(hives_links_beside_reads, "WAIT_S", 0.1)
    monkeypatch.setattr(hives, "view", after)
    assert check() is False
