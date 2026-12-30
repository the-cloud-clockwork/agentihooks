import json
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots, registry
from scripts.hive.orders import DONE, Ack, CommandOrder, Orders
from scripts.hub import admission, admission_seats, preemption
from scripts.inbox.store import InboxStore
from scripts.swarm import (
    capacity,
    dependency_branches,
    effort_range,
    github_reads,
    offer_quota,
    preempt,
    readiness,
)
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SLUG = "sw"


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, engine="events"))
    holder = store.start_execution(
        SLUG,
        AgentRecord(
            store.next_name(SLUG, "eng", 1_000),
            "eng",
            "lower",
            harness="claude",
            account="a",
            hive="remote",
            seat=f"eng-1@{SLUG}",
            started_at=1_000,
        ),
    )
    store.claim(SLUG, "lower", holder.name, 600_000)
    rows: dict[str, dict[str, Any]] = {
        "lower": {"id": "lower", "lane": "eng", "state": "claimed", "claimed_by": holder.name},
        "urgent": {"id": "urgent", "lane": "eng", "state": "open", "rank": "urgent"},
    }
    ledger: Any = SimpleNamespace(
        metadata=lambda slug: {"_meta": {"rev": 1}},
        state=lambda slug: {"tasks": list(rows.values()), "phases": [], "freezes": []},
    )
    records: dict[str, dict[str, Any]] = {
        hive: {
            "id": hive,
            "heartbeat_at": 1_000,
            "capabilities": ["python"],
            "slots": [{"harness": "claude", "account": "a", "cap": 1}],
        }
        for hive in (readiness.ROOT, "remote")
    }
    monkeypatch.setattr(registry, "show", lambda redis, hive: records.get(hive))
    monkeypatch.setattr(registry, "hives", lambda redis: list(records.values()))
    quotas = [capacity.Account("claude", account, "OPEN", 0, 90, 90, cap=1) for account in ("a", "b")]
    now = SimpleNamespace(ms=1_000)
    monkeypatch.setattr(Orders, "command", lambda orders, hive, order: work_answer(order, now.ms))

    def accounts(
        environ: dict[str, str], seconds: float, refresh: bool = False, redis: Any = None
    ) -> list[capacity.Account]:
        exact = environ == dict(os.environ) and seconds == now.ms / 1_000 and not refresh and redis is store.redis
        return quotas if exact else []

    monkeypatch.setattr(offer_quota, "accounts", accounts)
    bus: Any = open_bus(BusConfig(), clock=lambda: 1_000)
    monkeypatch.setattr(factory, "open_bus", Mock(return_value=SimpleNamespace(state=bus.state, close=Mock())))
    reactor = preemption.Preemption(store, ledger, clock=lambda: now.ms)
    yield SimpleNamespace(store=store, holder=holder, rows=rows, records=records, now=now, reactor=reactor, bus=bus)
    bus.close()
    store.redis.close()


def work_answer(order: CommandOrder, now_ms: int) -> Ack:

    return Ack(
        DONE,
        {},
        work_state={
            "execution_id": order.execution_id,
            "generation": order.generation,
            "observed_at": now_ms,
            "known": True,
            "dirty": False,
            "unpushed": False,
        },
    )


def asks(rig: SimpleNamespace) -> list[str]:
    rig.reactor.poll()
    rig.now.ms += preemption.INTERVAL_MS
    rig.reactor.poll()
    return [
        agent.task
        for agent in rig.store.agents(SLUG)
        for item in InboxStore(rig.store.redis).open_items(agent.name)
        if item.ref.startswith(f"{preempt.REF}:")
    ]


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("hive", [readiness.ROOT, ""])
def test_workstation_task_asks_a_workstation_holder(rig: SimpleNamespace, hive: str) -> None:
    rig.rows["urgent"]["workstation"] = True
    rig.store.put_agent(SLUG, replace(rig.holder, hive=hive))

    assert asks(rig) == ["lower"]


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_workstation_task_never_asks_a_remote_holder(rig: SimpleNamespace) -> None:
    rig.rows["urgent"]["workstation"] = True

    assert asks(rig) == []
    assert rig.store.claimant(SLUG, "lower") == rig.holder.name


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_workstation_task_skips_a_higher_ranked_remote_victim(rig: SimpleNamespace) -> None:
    rig.rows["urgent"]["workstation"] = True
    rig.rows["lower"]["rank"] = "high"
    rig.store.put_agent(SLUG, replace(rig.holder, hive=readiness.ROOT))
    remote = rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "eng", 1_001),
            "eng",
            "remote-task",
            harness="claude",
            account="a",
            hive="remote",
            seat=f"eng-2@{SLUG}",
        ),
    )
    rig.rows["remote-task"] = {"id": "remote-task", "lane": "eng", "state": "claimed", "claimed_by": remote.name}
    rig.store.claim(SLUG, "remote-task", remote.name, 600_000)

    assert asks(rig) == ["lower"]


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, ["lower"]),
        ({"hive": "remote"}, ["lower"]),
        ({"needs": ["python"]}, ["lower"]),
        ({"hive": "elsewhere"}, []),
        ({"needs": ["headed"]}, []),
    ],
)
def test_remote_preemption_respects_task_placement(
    rig: SimpleNamespace, fields: dict[str, Any], expected: list[str]
) -> None:
    rig.rows["urgent"].update(fields)

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_draining_hive_is_never_asked_to_release_work(rig: SimpleNamespace) -> None:
    rig.records["remote"]["draining"] = "yes"

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("cap", [None, 0, 1])
def test_hive_accounts_must_fit_the_waiting_harness(rig: SimpleNamespace, cap: int | None) -> None:
    rig.rows["urgent"]["requires_harness"] = "codex"
    rig.records["remote"]["slots"] = [{"harness": "claude", "account": "a", "cap": cap}]

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("cap", [None, 0])
def test_closed_compatible_account_cannot_be_released(rig: SimpleNamespace, cap: int | None) -> None:
    rig.records["remote"]["slots"][0]["cap"] = cap

    assert asks(rig) == []


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(("account", "sessions", "expected"), [("a", 1, ["lower"]), ("a", 2, []), ("other", 1, [])])
def test_preemption_credits_only_the_departing_holders_account(
    rig: SimpleNamespace, account: str, sessions: int, expected: list[str]
) -> None:
    rig.store.put_agent(SLUG, replace(rig.holder, account=account))
    row = {"cap": 1, "sessions": sessions, "observed": [], "expires_ms": 700_000}
    value = {"holders": {}, "hives": {"remote": row}}
    key = account_slots.key("claude", "a")
    bucket = rig.bus.state("account-slots")
    bucket.create(key, json.dumps(value).encode())

    assert asks(rig) == expected
    assert json.loads(bucket.get(key).value) == value


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("alternate", [False, True])
def test_quota_handoff_needs_an_account_other_than_its_predecessor(rig: SimpleNamespace, alternate: bool) -> None:
    rig.rows["urgent"]["handoff_envelope"] = {"reason": "quota", "launch": {"harness": "claude", "account": "a"}}
    if alternate:
        rig.records["remote"]["slots"].append({"harness": "claude", "account": "b", "cap": 1})

    assert asks(rig) == (["lower"] if alternate else [])


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("state", "sessions", "five_left", "week_left", "expected"),
    [
        ("UNKNOWN", 0, 90, 90, []),
        ("OPEN", 0, 90, 1, []),
        ("OPEN", 1, 1, 90, ["lower"]),
        ("OPEN", 1, 90, 90, ["lower"]),
        ("OPEN", 2, 90, 90, []),
    ],
)
def test_preemption_respects_hub_quota_readings_and_release_credit(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    sessions: int,
    five_left: float,
    week_left: float,
    expected: list[str],
) -> None:
    row = capacity.Account("claude", "a", state, sessions, five_left, week_left, cap=1)
    monkeypatch.setattr(offer_quota, "accounts", lambda *args, **kwargs: [row])

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize("slots", [False, True])
@pytest.mark.parametrize(("lanes", "expected"), [({}, ["lower"]), ({"eng": {"agent": "codex"}}, [])])
def test_lane_agent_must_permit_the_waiting_harness(
    rig: SimpleNamespace, slots: bool, lanes: dict[str, Any], expected: list[str]
) -> None:
    rig.rows["urgent"]["requires_harness"] = "claude"
    rig.store.update(SLUG, lanes=lanes)
    if not slots:
        del rig.records["remote"]["slots"]

    assert asks(rig) == expected


@pytest.mark.feature("hub-preemption-placeable-hive")
def test_one_account_slots_bus_serves_a_whole_pass(rig: SimpleNamespace) -> None:
    rig.store.update(SLUG, max_eng=2)
    other = rig.store.start_execution(
        SLUG,
        AgentRecord(
            rig.store.next_name(SLUG, "eng", 1_001),
            "eng",
            "other",
            harness="claude",
            account="b",
            hive="remote",
            seat=f"eng-2@{SLUG}",
        ),
    )
    rig.rows["other"] = {"id": "other", "lane": "eng", "state": "claimed", "claimed_by": other.name}
    rig.store.claim(SLUG, "other", other.name, 600_000)
    rig.rows["second"] = {"id": "second", "lane": "eng", "state": "open", "rank": "urgent"}
    rig.records["remote"]["slots"].append({"harness": "claude", "account": "b", "cap": 1})
    opened: Any = factory.open_bus

    assert sorted(asks(rig)) == ["lower", "other"]
    opened.assert_called_once_with(BusConfig.from_environ())
    opened.return_value.close.assert_called_once_with()


@pytest.mark.feature("hub-preemption-placeable-hive")
@pytest.mark.parametrize(
    ("credit", "now", "cap", "free"),
    [(0, 1_000, 1, False), (0, 2_000, 1, True), (1, 1_000, 1, True), (0, 1_000, 2, True)],
)
def test_open_account_bucket_checks_live_occupancy_less_the_freed_seat(
    rig: SimpleNamespace, credit: int, now: int, cap: int, free: bool
) -> None:
    bucket = rig.bus.state("account-slots")
    key = account_slots.key("claude", "a")
    value = {"holders": {"worker": {"hive": "remote", "expires_ms": 2_000}}, "hives": {}}
    bucket.create(key, json.dumps(value).encode())
    slots = [
        {"harness": "claude", "account": "a", "cap": cap, "credit": credit},
        {"harness": "codex", "account": "b", "cap": 1},
    ]

    assert admission_seats.available(slots, ("claude",), now, lambda: bucket) is free
    assert json.loads(bucket.get(key).value) == value


def exclude(rig: SimpleNamespace, *hives: str) -> None:
    for hive in hives:
        rig.records[hive]["excluded"] = ["eng"]


def hold(rig: SimpleNamespace, cap: int, *hives: str) -> None:
    """A held spawn refusal of the waiting task on each hive, taken when its one account had this cap."""
    efforts = list(effort_range.of(rig.store.config(SLUG)))
    refusal = {"reason": "no room", "capacity": [[["claude", "a", cap]], [], [], efforts, None]}
    for hive in hives:
        rig.store.redis.set(rig.store.key(SLUG, admission.REFUSAL_HOLD, "urgent", hive), json.dumps(refusal))


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(
    ("hives", "cap", "expected"),
    [((readiness.ROOT, "remote"), 1, []), (("remote",), 1, ["lower"]), ((readiness.ROOT, "remote"), 2, ["lower"])],
)
def test_nobody_is_asked_while_every_live_hive_holds_a_spawn_refusal_of_the_waiting_task(
    rig: SimpleNamespace, hives: tuple[str, ...], cap: int, expected: list[str]
) -> None:
    hold(rig, cap, *hives)

    assert asks(rig) == expected


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(("hives", "expected"), [((readiness.ROOT, "remote"), []), ((readiness.ROOT,), ["lower"])])
def test_nobody_is_asked_while_every_live_hive_excludes_the_waiting_lane(
    rig: SimpleNamespace, hives: tuple[str, ...], expected: list[str]
) -> None:
    exclude(rig, *hives)

    assert asks(rig) == expected


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(("version", "expected"), [("1.0.0", []), ("3.0.0", ["lower"])])
def test_nobody_is_asked_while_every_live_hive_runs_an_older_release(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, version: str, expected: list[str]
) -> None:
    monkeypatch.setattr(admission.updater, "installed_version", lambda: "2.0.0")
    for record in rig.records.values():
        record["version"] = version

    assert asks(rig) == expected


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_nobody_is_asked_while_no_hive_is_live(rig: SimpleNamespace) -> None:
    for record in rig.records.values():
        record["heartbeat_at"] = 0

    assert asks(rig) == []


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(("change", "expected"), [("", []), ("fix", ["lower"])])
def test_nobody_is_asked_for_a_task_whose_last_claim_the_ledger_refused(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, change: str, expected: list[str]
) -> None:
    def refused(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise LedgerRefused(f"ledger {SLUG} refused: tasks/urgent cannot be claimed")

    ledger: Any = SimpleNamespace(update_task=refused)
    source: Any = SimpleNamespace()
    admitter = admission.Admission(rig.store, ledger, source)
    request = {"task": "urgent", "lane": "eng", "generation": 0, "hive": "remote"}
    with pytest.raises(LedgerRefused):
        admitter._mark(SLUG, request, rig.rows["urgent"], "engineer@abc123-0009")
    rig.rows["urgent"]["change"] = change

    assert asks(rig) == expected


@dataclass
class Compare:
    answer: subprocess.CompletedProcess[str] | Exception
    reads: list[str]


@pytest.fixture
def compare(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Compare:
    """The GitHub compare of dev and the holder's branch, whose one commit was written a second after the claim."""
    dependency_branches.commits_ahead.cache_clear()
    rig.rows["lower"].update(branch="work", branch_repo="https://github.com/fleet/repo.git")
    found = Compare(subprocess.CompletedProcess([], 0, json.dumps({"commits": [commit(2)]}), ""), [])

    def read(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        found.reads.append(next(word for word in args if word.startswith("repos/")))
        if isinstance(found.answer, Exception):
            raise found.answer
        return found.answer

    monkeypatch.setattr(github_reads, "rest", read)
    return found


def commit(second: int) -> dict[str, Any]:
    stamp = f"1970-01-01T00:00:{second:02}Z"
    return {"commit": {"author": {"date": stamp}, "committer": {"date": "2026-12-23T00:00:00Z"}}}


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_the_hub_spares_a_holder_whose_branch_holds_commits_since_its_claim(
    rig: SimpleNamespace, compare: Compare
) -> None:
    assert asks(rig) == []
    assert set(compare.reads) == {"repos/fleet/repo/compare/dev...work"}
    rig.now.ms = 2_000 + 45 * 60_000 - preemption.INTERVAL_MS
    for record in rig.records.values():
        record["heartbeat_at"] = rig.now.ms
    assert asks(rig) == ["lower"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_every_pass_reads_the_holders_branch_again(rig: SimpleNamespace, compare: Compare) -> None:
    assert asks(rig) == []
    compare.answer = subprocess.CompletedProcess([], 0, json.dumps({"commits": []}), "")
    for record in rig.records.values():
        record["heartbeat_at"] = rig.now.ms
    assert asks(rig) == ["lower"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_commit_written_at_the_moment_of_the_claim_spares_its_holder(rig: SimpleNamespace, compare: Compare) -> None:
    compare.answer = subprocess.CompletedProcess([], 0, json.dumps({"commits": [commit(1)]}), "")

    assert asks(rig) == []


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_recorded_branch_with_no_repository_is_read_on_the_swarm_repository(
    rig: SimpleNamespace, compare: Compare
) -> None:
    del rig.rows["lower"]["branch_repo"]
    rig.store.update(SLUG, repo_origin="github.com/fleet/swarm")

    assert asks(rig) == []
    assert set(compare.reads) == {"repos/fleet/swarm/compare/dev...work"}


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_commits_an_earlier_holder_left_on_the_branch_spare_nobody(rig: SimpleNamespace, compare: Compare) -> None:
    compare.answer = subprocess.CompletedProcess([], 0, json.dumps({"commits": [commit(0)]}), "")

    assert asks(rig) == ["lower"]


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
@pytest.mark.parametrize(("error", "expected"), [("HTTP 404", ["lower"]), ("HTTP 502", [])])
def test_a_branch_off_origin_spares_nobody_and_an_unread_one_spares_its_holder(
    rig: SimpleNamespace, compare: Compare, error: str, expected: list[str]
) -> None:
    compare.answer = subprocess.CalledProcessError(1, ["gh"], stderr=error)

    assert asks(rig) == expected


@pytest.mark.feature("swarm-preempt-spares-pushed-work")
def test_a_holder_with_no_recorded_branch_is_read_on_its_own_branch_of_the_swarm_repository(
    rig: SimpleNamespace, compare: Compare
) -> None:
    del rig.rows["lower"]["branch"], rig.rows["lower"]["branch_repo"]
    rig.store.update(SLUG, repo_origin="github.com/fleet/swarm")

    assert asks(rig) == []
    assert set(compare.reads) == {f"repos/fleet/swarm/compare/dev...{rig.holder.name.replace('@', '-')}"}
