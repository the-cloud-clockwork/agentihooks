"""A landed fix that waits too long for its fresh session check is one health finding for the master."""

import json
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

MINUTE = 60_000
LANDED = 1_000 * MINUTE
LIVE = LANDED + 90 * MINUTE
HELD = 480 * MINUTE
UNHELD = 1440 * MINUTE
CHECK = "fresh-receipt-rule"
PULL = "https://github.com/o/r/pull/12"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
MERGED = {"state": "pr", "pr_url": PULL}
DIRECT = {"state": "open", "pr_url": COMMIT}
LANDINGS = pytest.mark.parametrize("landing", [MERGED, DIRECT], ids=["merged pull request", "direct landing"])


@pytest.fixture
def store() -> RedisStore:
    double: Any = StoreDouble()
    made = RedisStore(double)
    made.create(SwarmConfig("sw", "/repo", 2, 1))
    return made


def fix(task_id: str = "t1", **fields: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": "a fix",
        "change": "fix",
        "claimed_by": "",
        "fresh_check": CHECK,
        "awaiting": fresh_proof.FRESH,
        **DIRECT,
        **fields,
    }


def stamps(*task_ids: str, at: int = LANDED) -> dict[str, dict[str, Any]]:
    return {f"tasks/{task_id}/awaiting": {"at": at, "rev": 1, "by": "swarm"} for task_id in task_ids or ("t1",)}


def held(store: Any, task: dict[str, Any], live: int = LIVE) -> None:
    """Note the first running build that holds the task's landing, as a session start does."""
    build = {"pr_url": task["pr_url"], "repo": "o/r", "revision": "b" * 40, "published_ms": live}
    store.redis.hset(fresh_proof.BUILDS, fresh_proof.field_key("sw", task["id"]), json.dumps(build))


def receipt(store: Any, task: dict[str, Any], **fields: Any) -> None:
    kept = {"check": CHECK, "pr_url": task["pr_url"], "passed": False, "started_ms": 2, "published_ms": 1, **fields}
    store.redis.hset(fresh_proof.RECEIPTS, fresh_proof.field_key("sw", task["id"]), json.dumps(kept))


def found(store: RedisStore, now_ms: int, *tasks: dict[str, Any], at: int = LANDED) -> list[Finding]:
    from scripts.swarm.health import fresh_wait

    return fresh_wait.findings(store, "sw", list(tasks), stamps(*(task["id"] for task in tasks), at=at), now_ms)


@pytest.mark.feature("fresh-wait-health-finding")
@LANDINGS
def test_a_landing_past_eight_hours_on_a_running_build_is_raised(store: RedisStore, landing: dict[str, str]) -> None:
    task = fix(**landing)
    held(store, task)
    [raised] = found(store, LIVE + HELD + MINUTE, task)
    assert raised == Finding(
        "fresh check overdue",
        "tasks/t1",
        f"task t1 has waited 571 minutes for a fresh session to show its check {CHECK}: a build that holds its landing "
        "has run for 481 minutes",
        (f"landing {landing['pr_url']}", "build bbbbbbbbb of o/r", "no session ran the check on a build that holds it"),
        "eight hours after the first running build that holds the landing",
        571,
        evidence_identity=(landing["pr_url"], LIVE, ""),
    )
    assert raised.id == "fresh-check-overdue/tasks/t1"


@pytest.mark.feature("fresh-wait-health-finding")
@LANDINGS
def test_a_landing_within_eight_hours_of_its_first_running_build_is_not_raised(
    store: RedisStore, landing: dict[str, str]
) -> None:
    task = fix(**landing)
    held(store, task)
    assert found(store, LIVE + MINUTE, task) == []
    assert found(store, LIVE + HELD, task) == []
    assert len(found(store, LIVE + HELD + 1, task)) == 1


@pytest.mark.feature("fresh-wait-health-finding")
@LANDINGS
def test_a_landing_no_running_build_holds_is_raised_after_a_day(store: RedisStore, landing: dict[str, str]) -> None:
    task = fix(**landing)
    assert found(store, LANDED + UNHELD, task) == []
    [raised] = found(store, LANDED + UNHELD + MINUTE, task)
    assert raised.summary == (
        f"task t1 has waited 1441 minutes for a fresh session to show its check {CHECK}: no running build that holds "
        "its landing was seen yet, and before that no session can prove it"
    )
    assert raised.evidence == (f"landing {landing['pr_url']}",)
    assert raised.threshold == "one day with no running build that holds the landing"
    assert raised.evidence_identity == (landing["pr_url"], 0, "")


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_build_noted_for_an_earlier_landing_does_not_count(store: RedisStore) -> None:
    held(store, fix(**MERGED))
    assert found(store, LIVE + HELD + MINUTE, fix(**DIRECT)) == []


@pytest.mark.feature("fresh-wait-health-finding")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ({}, "the check failed in the last session that ran it"),
        ({"cannot_tell": "no cluster login"}, "the last session that ran the check could not tell: no cluster login"),
    ],
)
def test_the_answer_of_the_last_session_is_named(store: RedisStore, answer: dict[str, str], said: str) -> None:
    task = fix()
    held(store, task)
    receipt(store, task, **answer)
    [raised] = found(store, LIVE + HELD + MINUTE, task)
    assert raised.evidence[-1] == said
    assert raised.evidence_identity == (COMMIT, LIVE, said)


@pytest.mark.feature("fresh-wait-health-finding")
@pytest.mark.parametrize("other", [{"check": "another-check"}, {"pr_url": PULL}])
def test_an_answer_for_another_check_or_landing_is_not_named(store: RedisStore, other: dict[str, str]) -> None:
    task = fix()
    held(store, task)
    receipt(store, task, **other)
    [raised] = found(store, LIVE + HELD + MINUTE, task)
    assert raised.evidence[-1] == "no session ran the check on a build that holds it"


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_fix_whose_check_passed_waits_for_no_session_and_is_not_raised(store: RedisStore) -> None:
    task = fix()
    receipt(store, task, passed=True)
    assert found(store, LANDED + UNHELD + MINUTE, task) == []
    held(store, task)
    assert found(store, LIVE + HELD + MINUTE, task) == []


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_task_that_names_no_check_is_raised_and_says_so(store: RedisStore) -> None:
    [raised] = found(store, LANDED + UNHELD + MINUTE, fix(fresh_check=""))
    assert "to show its check, which is not named: " in raised.summary


@pytest.mark.feature("fresh-wait-health-finding")
def test_only_open_waits_are_read_and_one_in_time_never_hides_a_later_one(store: RedisStore) -> None:
    rows = [
        fix("t1"),
        fix("t2"),
        fix("t3", state="done"),
        fix("t4", awaiting="merge"),
        fix("t5", out_of_scope=True),
    ]
    for row in rows:
        held(store, row)
    held(store, rows[0], LIVE + HELD)
    assert [raised.subject for raised in found(store, LIVE + HELD + MINUTE, *rows)] == ["tasks/t2"]


@pytest.mark.feature("fresh-wait-health-finding")
def test_a_wait_with_no_known_start_counts_from_its_build_and_is_left_out_without_one(store: RedisStore) -> None:
    task = fix()
    assert found(store, LIVE + HELD + MINUTE, task, at=0) == []
    held(store, task)
    [raised] = found(store, LIVE + HELD + MINUTE, task, at=0)
    assert raised.measure == 481


@pytest.mark.feature("fresh-wait-health-finding")
def test_the_swarm_status_shows_the_finding(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import status

    task = fix()
    held(store, task)
    monkeypatch.setattr(status, "now_ms", lambda: LIVE + HELD + MINUTE)
    rows = status.findings(store, "sw", store.config("sw"), [task], [], stamps=stamps())
    assert [row["subject"] for row in rows if row["kind"] == "fresh check overdue"] == ["tasks/t1"]


@pytest.mark.feature("fresh-wait-health-finding")
def test_the_tick_gathers_the_finding_from_the_ledger_stamps(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import status
    from scripts.tick.adapters.host import local_host
    from scripts.tick.deadline import Deadline

    task = fix()
    monkeypatch.setattr(status, "now_ms", lambda: LANDED + UNHELD + MINUTE)
    request = {
        "job": "health gather",
        "store": store,
        "config": store.config("sw"),
        "tasks": [task],
        "events": [],
        "stamps": stamps(),
        "view": None,
    }
    gathered: Any = local_host(store, "sw", {}).run(request, deadline=Deadline.after(60))
    assert [raised.subject for raised in gathered.snapshot.detected if raised.kind == "fresh check overdue"] == [
        "tasks/t1"
    ]


@pytest.mark.feature("fresh-wait-health-finding")
def test_the_tick_sends_the_finding_to_the_master(store: RedisStore) -> None:
    from scripts.inbox.store import InboxStore
    from scripts.swarm import ledger_events

    task = fix()
    held(store, task)
    store.put_agent("sw", AgentRecord("sw-master-1", MASTER, MASTER, pane_id="pm1", seat="master@sw"))
    [raised] = found(store, LIVE + HELD + MINUTE, task)
    shown = [{"id": raised.id, "kind": raised.kind, "subject": raised.subject, "summary": raised.summary}]
    inbox = InboxStore(store.redis)
    ledger_events.findings_pass(inbox, store, "sw", shown, {"phases": [], "tasks": [], "_meta": {"rev": 1}})
    [item] = inbox.pending_items("master@sw")
    assert "fresh check overdue rose from 0 to 1" in item.text


@pytest.mark.feature("fresh-wait-health-finding")
def test_the_registered_check_fails_once_a_wait_is_raised_early_late_or_never(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import fresh_wait_overdue
    from scripts.swarm.health import fresh_wait

    check = fresh_proof.CHECKS["fresh-wait-overdue"]
    assert check is fresh_wait_overdue.raised and check()
    real = fresh_wait.findings

    def never(*args: Any) -> list[Finding]:
        return []

    def early(store: Any, slug: str, tasks: Any, stamps: Any, now_ms: int) -> list[Finding]:
        return real(store, slug, tasks, stamps, now_ms + 1)

    def late(store: Any, slug: str, tasks: Any, stamps: Any, now_ms: int) -> list[Finding]:
        return real(store, slug, tasks, stamps, now_ms - 1)

    for broken in (never, early, late):
        monkeypatch.setattr(fresh_wait, "findings", broken)
        assert not check()
