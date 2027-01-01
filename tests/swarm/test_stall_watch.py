import copy
import http.client
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import join_report
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, ledger_events, outage, ready, stall_watch, waits
from scripts.swarm.health.findings import Finding
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.stall_watch import ALERTED
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters
from scripts.swarm_v2.masters import MasterSeats
from tests.swarm.test_tick import FakeLedger

SLUG = "sw"
URL = "https://github.com/o/r/pull/7"
OWNER = "engineer@abc-0001"
MINUTE = 60_000
START = 10_000_000
GREEN = PullRequest("OPEN", None, START, False, True, head="h")
RED = PullRequest("OPEN", None, START, True, True, head="h", red_at=START)
RUNNING = PullRequest("OPEN", None, START, False, False, head="h")
QUEUED = PullRequest("OPEN", None, START, False, True, head="h", queued=True)
CONFLICTING = PullRequest("OPEN", None, START, False, False, head="h", mergeable="CONFLICTING")
DRAFT = PullRequest("OPEN", None, START, False, True, head="h", draft=True)
LEAD = masters.lead_of(SLUG, [])
UNCLAIMED_ALERT = {"case": "unclaimed", "minutes": 15, "wait": 30, "pr": "none", "owner": "nobody", "action": ALERTED}


class Ledger(FakeLedger):
    def __init__(self, tasks):
        super().__init__(tasks)
        self.priorities, self.updates = [], []
        self.phases: list[dict] = []

    def task(self, slug, task_id):
        assert slug == SLUG
        return super().task(slug, task_id)

    def update_task(self, slug, task_id, fields, by="swarm", if_state=()):
        self.updates.append((task_id, fields, if_state))
        return super().update_task(slug, task_id, fields, by, if_state)

    def comment(self, slug, task, text, by):
        assert slug == SLUG
        self.comments.append((task, text, by))

    def priority(self, slug, item, text):
        assert slug == SLUG
        self.priorities.append((item, text))


class Swarm:
    def __init__(
        self,
        pull: PullRequest = GREEN,
        task: dict | None = None,
        live: bool = True,
        environ: dict[str, str] | None = None,
    ) -> None:
        from tests.store_double import StoreDouble

        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig(SLUG, "/repo", 1, 1, gates={"stall": "enforce"}))
        self.ledger = Ledger(
            [{"id": "t1", "state": "pr", "pr_url": URL, "claimed_by": OWNER, "branch": "b1", **(task or {})}]
        )
        self.pulls = {URL: pull}
        self.retired, self.posted, self.envs, self.refusal = [], [], [], ""
        self.ready = {"eng": [], "ci": [], "review": []}
        self.live = {OWNER} if live else set()
        self.environ = {stall_watch.NTFY: "https://ntfy.example/alerts", **(environ or {})}
        self.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", seat="eng-1@sw"))
        self.store.redis.set(self.store.key(SLUG, "claim", "t1"), OWNER)

    def tick(self, at, doc=None, **extra):
        watch = stall_watch.Watch(
            self.store,
            SLUG,
            self.ledger,
            self.pulls.get,
            frozenset(self.live),
            lambda agent: self.retired.append(agent.name) or True,
            lambda lane: self.ready[lane],
            at,
            self.environ,
            lambda url, title, text, env: (
                self.posted.append((url, title, text)) or self.envs.append(env) or self.refusal
            ),
            **extra,
        )
        return stall_watch.stall_pass(watch, doc or self.ledger.state(SLUG))

    def inbox(self):
        return InboxStore(self.store.redis).inbox("master@sw")


def _alerted(swarm: "Swarm", tid: str = "t1") -> bool:
    raw = swarm.store.redis.hget(swarm.store.key(SLUG, "stall-alerts"), tid)
    return raw is not None and json.loads(raw)["action"] == ALERTED


def test_limits_default_to_the_operator_order_and_read_settings():
    assert stall_watch.limits({}) == stall_watch.Limits(green=10, red=15, owner=10, unmergeable=5, unclaimed=15)
    assert stall_watch.limits({"AGENTIHOOKS_STALL_GREEN_MINUTES": "3", "AGENTIHOOKS_STALL_RED_MINUTES": "x"}) == (
        stall_watch.Limits(green=3)
    )
    assert stall_watch.limits({"AGENTIHOOKS_STALL_GREEN_MINUTES": "0", "AGENTIHOOKS_STALL_RED_MINUTES": "1"}) == (
        stall_watch.Limits(red=1)
    )


def test_a_green_pull_request_left_unqueued_past_its_limit_alerts_within_two_ticks() -> None:
    swarm = Swarm(GREEN)
    assert swarm.tick(START) == []
    assert swarm.tick(START + 9 * MINUTE) == []
    actions = swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert [a.name for a in swarm.store.agents(SLUG) if a.state != "finished"] == [OWNER]
    assert swarm.store.claimant(SLUG, "t1") == OWNER
    assert any("green and not queued for 10 minutes" in a for a in actions)
    [item] = swarm.inbox()
    assert URL in item.text and OWNER in item.text and "10 minutes" in item.text


def test_a_queued_or_draft_or_running_pull_request_is_not_a_green_stall() -> None:
    for pull in (QUEUED, DRAFT, RUNNING):
        swarm = Swarm(pull)
        swarm.tick(START)
        assert swarm.tick(START + 30 * MINUTE) == [] and not _alerted(swarm)


def test_a_pull_request_the_watch_cannot_read_is_left_alone() -> None:
    swarm = Swarm(GREEN)
    swarm.pulls = {}
    swarm.tick(START)
    assert swarm.tick(START + 30 * MINUTE) == []
    assert not _alerted(swarm) and swarm.retired == []


def test_a_red_pull_request_with_no_push_past_its_limit_alerts() -> None:
    swarm = Swarm(RED)
    assert swarm.tick(START + 14 * MINUTE) == []
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm)
    assert "red with no push for 15 minutes" in swarm.inbox()[0].text


@pytest.mark.parametrize("newest", ["CANCELLED", "FAILURE"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("same_time", [False, True])
@pytest.mark.parametrize("missing_older_id", [False, True])
def test_the_newest_run_cancellation_holds_a_red_watchdog(
    newest: str, reverse: bool, same_time: bool, missing_older_id: bool
) -> None:
    suites = [
        {
            "status": "COMPLETED",
            "conclusion": "FAILURE" if newest == "CANCELLED" else "CANCELLED",
            "workflowRun": {
                "databaseId": 1,
                "createdAt": "1970-01-01T02:46:40Z" if same_time else "1970-01-01T02:45:00Z",
            },
        },
        {
            "status": "COMPLETED",
            "conclusion": newest,
            "workflowRun": {"databaseId": 2, "createdAt": "1970-01-01T02:46:40Z"},
        },
    ]
    if missing_older_id:
        suites[0]["workflowRun"].pop("databaseId")
        suites[1]["workflowRun"]["databaseId"] = 1
    pull = ledger_events.pull_request(
        {
            "state": "OPEN",
            "gated": True,
            "checkSuites": list(reversed(suites)) if reverse else suites,
            "statusCheckRollup": [
                {"name": ledger_events.GATE, "conclusion": "FAILURE", "completedAt": "1970-01-01T02:46:40Z"}
            ],
        }
    )
    swarm = Swarm(pull)
    swarm.tick(START + 15 * MINUTE)
    swarm.tick(START + 30 * MINUTE)
    assert _alerted(swarm) == (newest == "FAILURE")
    assert swarm.retired == []


def test_a_draft_red_pull_request_keeps_its_owner() -> None:
    swarm = Swarm(replace(RED, draft=True))
    assert swarm.tick(START + 15 * MINUTE) == []
    assert swarm.tick(START + 30 * MINUTE) == []
    assert not _alerted(swarm)
    assert swarm.retired == []


@pytest.mark.parametrize("pull", [RED, GREEN, CONFLICTING])
def test_a_new_owner_gets_the_full_limit_after_hours_without_a_push(pull: PullRequest) -> None:
    swarm = Swarm(pull, live=False)
    swarm.tick(START)
    claim = START + 180 * MINUTE
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", started_at=claim, seat="eng-1@sw"))
    assert swarm.tick(claim + MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert swarm.retired == []
    assert swarm.inbox() == []
    limit = 15 if pull.red else 10 if pull == GREEN else 5
    assert swarm.tick(claim + (limit - 1) * MINUTE) == []
    swarm.tick(claim + limit * MINUTE)
    assert _alerted(swarm)


def _limit(pull: PullRequest) -> int:
    return 15 if pull.red else 10 if pull == GREEN else 5


@pytest.mark.feature("swarm-stall-watch-resumed-owner-grace")
@pytest.mark.parametrize("pull", [RED, GREEN, CONFLICTING])
def test_a_resumed_owner_gets_the_full_limit_from_its_launch(pull: PullRequest) -> None:
    swarm = Swarm(pull, live=False)
    swarm.tick(START)
    resumed_at = START + 180 * MINUTE
    resumed = AgentRecord(OWNER, "eng", "t1", started_at=START, launched_at=resumed_at, seat="eng-1@sw")
    swarm.store.put_agent(SLUG, resumed)
    assert swarm.tick(resumed_at + MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert swarm.retired == []
    assert swarm.inbox() == []
    assert swarm.tick(resumed_at + (_limit(pull) - 1) * MINUTE) == []
    swarm.tick(resumed_at + _limit(pull) * MINUTE)
    assert _alerted(swarm)


@pytest.mark.feature("swarm-stall-watch-resumed-owner-grace")
@pytest.mark.parametrize("pull", [RED, GREEN, CONFLICTING])
@pytest.mark.parametrize("launched_at", [0, START + 60 * MINUTE])
def test_a_never_resumed_owner_is_measured_from_its_start(pull: PullRequest, launched_at: int) -> None:
    swarm = Swarm(pull, live=False)
    swarm.tick(START)
    started = START + 180 * MINUTE
    owner = AgentRecord(OWNER, "eng", "t1", started_at=started, launched_at=launched_at, seat="eng-1@sw")
    swarm.store.put_agent(SLUG, owner)
    assert swarm.tick(started + MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert swarm.tick(started + (_limit(pull) - 1) * MINUTE) == []
    swarm.tick(started + _limit(pull) * MINUTE)
    assert _alerted(swarm)


def test_red_checks_in_the_merge_queue_never_alert() -> None:
    swarm = Swarm(replace(RED, queued=True))
    assert swarm.tick(START + 180 * MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert swarm.retired == []
    assert swarm.inbox() == []


@pytest.mark.parametrize("pull,state", [(replace(CONFLICTING, draft=True), "starting"), (CONFLICTING, "working")])
def test_unmergeable_drafts_and_live_working_owners_stay_held(pull, state):
    swarm = Swarm(pull)
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", state=state, seat="eng-1@sw"))
    assert swarm.tick(START) == []
    assert swarm.tick(START + 180 * MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert swarm.retired == []
    assert swarm.inbox() == []


def test_a_push_after_red_restarts_the_red_limit() -> None:
    swarm = Swarm(PullRequest("OPEN", None, START + 10 * MINUTE, True, True, head="h", red_at=START))
    assert swarm.tick(START + 20 * MINUTE) == [] and not _alerted(swarm)


def test_an_owner_not_live_past_its_limit_alerts_and_nothing_is_retired() -> None:
    swarm = Swarm(RUNNING, live=False)
    swarm.store.drop_agent(SLUG, OWNER)
    swarm.tick(START)
    assert not _alerted(swarm)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert "owner not live for 10 minutes" in swarm.inbox()[0].text


def _hive_owner(status="running"):
    swarm = Swarm(RUNNING, live=False)
    swarm.store.drop_agent(SLUG, OWNER)
    name = swarm.store.next_name(SLUG, "eng")
    hive_agent = swarm.store.execution_registry.start(
        SLUG, AgentRecord(name, "eng", "t1", seat="eng-1@sw", hive="hive-one"), ""
    )
    swarm.ledger.rows["t1"]["claimed_by"] = name
    report = {"agent": name, "slug": SLUG, "execution_id": hive_agent.execution_id, "status": status}

    def beat(at):
        row = {**report, "generation": hive_agent.generation, "heartbeat_at": at}
        swarm.store.redis.hset(join_report.key("hive-one"), hive_agent.execution_id, json.dumps(row))

    return swarm, beat


WINDOW = 2 * join_report.HEARTBEAT_MS


def test_a_hive_owner_with_a_fresh_join_heartbeat_is_live() -> None:
    swarm, beat = _hive_owner()
    beat(START - 60 * MINUTE)
    swarm.tick(START)
    beat(START + 10 * MINUTE - WINDOW)
    assert swarm.tick(START + 10 * MINUTE) == [] and not _alerted(swarm)


@pytest.mark.parametrize(("status", "age"), [("running", WINDOW + 1), ("ended", 0)])
def test_a_hive_owner_with_a_stale_or_ended_join_report_is_not_live(status: str, age: int) -> None:
    swarm, beat = _hive_owner(status)
    beat(START - 60 * MINUTE)
    swarm.tick(START)
    beat(START + 10 * MINUTE - age)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm)
    assert "owner not live for 10 minutes" in swarm.inbox()[0].text


def test_a_task_awaiting_the_merge_pass_has_no_owner_to_lose() -> None:
    swarm = Swarm(RUNNING, task={"awaiting": ready.AWAITING}, live=False)
    swarm.tick(START)
    assert swarm.tick(START + 30 * MINUTE) == [] and not _alerted(swarm)


@pytest.mark.parametrize("pull", [GREEN, RUNNING, QUEUED])
def test_a_released_pull_request_stays_held_past_the_stall_limits(pull):
    swarm = Swarm(pull, task={"awaiting": ready.AWAITING}, live=False)
    swarm.store.drop_agent(SLUG, OWNER)
    swarm.store.release(SLUG, "t1", OWNER)
    for minutes in (0, 10, 30, 60):
        assert swarm.tick(START + minutes * MINUTE) == []
        assert swarm.ledger.rows["t1"]["state"] == "pr"
        assert swarm.ledger.rows["t1"]["awaiting"] == ready.AWAITING
    assert swarm.ledger.updates == []
    assert swarm.retired == []
    assert swarm.inbox() == []


def test_a_released_dependency_wait_does_not_hide_another_stalled_pull_request() -> None:
    swarm = Swarm(RED, task={"awaiting": ready.AWAITING}, live=False)
    other = URL + "0"
    swarm.ledger.rows["t2"] = {"id": "t2", "state": "pr", "pr_url": other, "claimed_by": ""}
    swarm.ledger.rows["repair"] = {"id": "repair", "state": "pr"}
    swarm.pulls[other] = RED
    found = ready.held_record(URL, "h", "", OWNER, START)
    found["dependency"] = {"kind": "task", "target": "repair"}
    ready.save(swarm.store, SLUG, "t1", found)
    swarm.tick(START + 30 * MINUTE)
    assert swarm.ledger.rows["t1"]["state"] == "pr"
    assert _alerted(swarm, "t2")


@pytest.mark.parametrize("kind, held", [("recover", True), ("merge", False)])
def test_a_transient_unmergeable_requeue_backoff_holds_the_dropped_queue_alert(kind: str, held: bool) -> None:
    swarm = Swarm(QUEUED, task={"awaiting": ready.AWAITING}, live=False)
    found = ready.held_record(URL, "h", "", OWNER, START)
    found["on"] = {"kind": kind, "target": URL, "head": "h"}
    ready.save(swarm.store, SLUG, "t1", found)
    swarm.tick(START)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + MINUTE)
    swarm.tick(START + 30 * MINUTE)
    assert _alerted(swarm) == (not held)


@pytest.mark.parametrize("pull", [GREEN, RUNNING])
def test_a_ready_release_since_the_snapshot_prevents_generic_stall_recovery(pull):
    swarm = Swarm(pull, live=False)
    assert swarm.tick(START) == []
    before = copy.deepcopy(swarm.ledger.state(SLUG))
    swarm.ledger.rows["t1"]["awaiting"] = ready.AWAITING
    assert swarm.tick(START + 30 * MINUTE, before) == []
    assert swarm.ledger.rows["t1"]["awaiting"] == ready.AWAITING
    assert swarm.ledger.updates == []
    assert swarm.retired == []


def test_an_unmergeable_pull_request_alerts_after_five_minutes() -> None:
    swarm = Swarm(CONFLICTING, live=False)
    swarm.tick(START)
    assert not _alerted(swarm)
    swarm.tick(START + 5 * MINUTE)
    assert _alerted(swarm)
    assert "unmergeable or dropped from the queue for 5 minutes" in swarm.inbox()[0].text


def test_a_pull_request_dropped_from_the_queue_alerts_after_five_minutes() -> None:
    swarm = Swarm(QUEUED, live=False)
    swarm.tick(START)
    swarm.pulls[URL] = RUNNING
    swarm.tick(START + MINUTE)
    assert not _alerted(swarm)
    swarm.tick(START + 6 * MINUTE)
    assert _alerted(swarm)


def _full_lane(swarm, free=1):
    swarm.ledger.rows["t1"].update(state="open", claimed_by="", pr_url="")
    swarm.ledger.rows["t2"] = {"id": "t2", "state": "claimed", "claimed_by": OWNER, "lane": "eng"}
    swarm.ready["eng"] = [swarm.ledger.rows["t1"]]
    decision = {"configured": {"eng": 1, "ci": 1, "plan": 0}, "placeable": {"claude": free, "codex": 0}}
    swarm.store.redis.set(swarm.store.key(SLUG, "quota-capacity"), json.dumps(decision))


def test_a_ready_task_unclaimed_while_the_lane_is_full_and_seats_are_free_alerts_only():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    assert swarm.inbox() == []
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    assert "unclaimed while its lane is full for 15 minutes" in item.text
    assert item.ref == f"sw:stall:t1:unclaimed:{START}:alert"
    assert swarm.retired == [] and swarm.ledger.rows["t1"]["state"] == "open"
    swarm.tick(START + 16 * MINUTE)
    assert len(swarm.inbox()) == 1


def test_no_free_seat_means_the_unclaimed_task_is_not_a_stall():
    swarm = Swarm(RUNNING)
    _full_lane(swarm, free=0)
    swarm.tick(START)
    assert swarm.tick(START + 30 * MINUTE) == [] and swarm.inbox() == []


def test_an_alert_unanswered_two_more_limits_reaches_priorities_and_ntfy_once():
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    swarm.tick(START + 29 * MINUTE)
    assert swarm.ledger.priorities == [] and swarm.posted == []
    swarm.tick(START + 30 * MINUTE)
    [(item, text)] = swarm.ledger.priorities
    assert item == "tasks/t1" and URL in text
    [(url, _, body)] = swarm.posted
    assert url == "https://ntfy.example/alerts" and URL in body
    swarm.tick(START + 40 * MINUTE)
    assert len(swarm.ledger.priorities) == 1 and len(swarm.posted) == 1


def test_an_answered_alert_never_escalates_and_its_finding_clears() -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    assert stall_watch.findings(swarm.store, SLUG) == [
        Finding(
            "stall",
            "t1",
            "green and not queued for 10 minutes",
            (f"pull request {URL}", f"owner {OWNER}", f"action: {ALERTED}"),
            "10 minutes green and not queued",
            10,
        )
    ]
    InboxStore(swarm.store.redis).close(swarm.inbox()[0].id, "master@sw", "done", "handled")
    swarm.tick(START + 30 * MINUTE)
    assert swarm.ledger.priorities == [] and stall_watch.findings(swarm.store, SLUG) == []


def test_without_an_ntfy_setting_escalation_posts_to_the_anton_alerts_topic():
    swarm = Swarm(GREEN)
    del swarm.environ[stall_watch.NTFY]
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    swarm.tick(START + 30 * MINUTE)
    assert len(swarm.ledger.priorities) == 1
    assert [url for url, _, _ in swarm.posted] == ["https://ntfy.homeofanton.com/anton-alerts"]


def test_ntfy_signs_in_with_the_access_audit_credentials_and_reports_a_refusal():
    sent = []

    class Opened:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout):
        sent.append((request, timeout))
        return Opened()

    env = {"NTFY_USER": "alerts", "NTFY_PASS": "pw"}
    assert stall_watch.ntfy("https://ntfy.example/t", "Stall", "body", env, opener) == ""
    request, timeout = sent[0]
    assert request.headers == {
        "Title": "Stall",
        "User-agent": "agentihooks",
        "Authorization": "Basic YWxlcnRzOnB3",
    }
    assert request.get_method() == "POST" and request.data == b"body" and timeout == 10
    for partial in ({}, {"NTFY_USER": "alerts"}, {"NTFY_PASS": "pw"}):
        assert stall_watch.ntfy("https://ntfy.example/t", "Stall", "body", partial, opener) == ""
        assert sent[-1][0].headers == {"Title": "Stall", "User-agent": "agentihooks"}

    def refused(request, timeout):
        raise OSError("HTTP Error 401: Unauthorized")

    assert stall_watch.ntfy("https://ntfy.example/t", "Stall", "body", env, refused) == (
        "ntfy failed: HTTP Error 401: Unauthorized"
    )


def test_stall_findings_are_not_sent_twice_by_the_findings_pass():
    swarm = Swarm(GREEN)
    found = {"kind": "stall", "id": "stall/t1", "subject": "t1", "summary": "s", "verdict": None}
    inbox = InboxStore(swarm.store.redis)
    assert ledger_events.findings_pass(inbox, swarm.store, SLUG, [found], swarm.ledger.state(SLUG)) == []


def test_the_pull_request_view_reads_mergeable_and_draft():
    assert "mergeable isDraft" in ledger_events.PULL_QUERY
    raw = {"state": "OPEN", "mergeable": "CONFLICTING", "isDraft": True, "commits": [], "statusCheckRollup": []}
    pull = ledger_events.pull_request(raw)
    assert pull.mergeable == "CONFLICTING" and pull.draft is True
    unknown = ledger_events.pull_request({key: value for key, value in raw.items() if key != "mergeable"})
    assert unknown.mergeable == "" and unknown.draft is True


def test_a_task_the_merge_pass_already_reopened_is_left_alone():
    swarm = Swarm(GREEN)
    swarm.tick(START)
    before = copy.deepcopy(swarm.ledger.state(SLUG))
    swarm.ledger.rows["t1"].update(state="open", claimed_by="")
    assert swarm.tick(START + 10 * MINUTE, before) == []
    assert swarm.retired == [] and swarm.ledger.comments == [] and swarm.inbox() == []


def test_a_registered_owner_that_is_not_live_is_alerted_without_a_retire() -> None:
    swarm = Swarm(RUNNING, live=False)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert [a.name for a in swarm.store.agents(SLUG) if a.state != "finished"] == [OWNER]


def test_an_outage_holds_the_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stall_watch.outage, "held", lambda store, slug, name: "ledger health probe failed")
    swarm = Swarm(GREEN)
    swarm.tick(START)
    assert swarm.tick(START + 30 * MINUTE) == [] and not _alerted(swarm) and swarm.retired == []


def test_outage_time_does_not_count_toward_a_limit_or_the_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    monkeypatch.setattr(stall_watch.outage, "paused_ms", lambda slug, since, now: 5 * MINUTE)
    assert swarm.tick(START + 14 * MINUTE) == [] and not _alerted(swarm)
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm)
    swarm.tick(START + 39 * MINUTE)
    assert swarm.ledger.priorities == []
    swarm.tick(START + 40 * MINUTE)
    assert len(swarm.ledger.priorities) == 1


def test_a_red_pull_request_with_no_marks_is_not_a_red_stall() -> None:
    swarm = Swarm(PullRequest("OPEN", None, None, True, True, head="h"))
    swarm.tick(START)
    assert swarm.tick(START + 30 * MINUTE) == [] and not _alerted(swarm)


def test_a_closed_unclaimed_alert_is_not_sent_again_while_the_task_still_waits():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    InboxStore(swarm.store.redis).close(swarm.inbox()[0].id, "master@sw", "done", "seen")
    assert swarm.tick(START + 16 * MINUTE) == []
    assert swarm.tick(START + 17 * MINUTE) == []


def test_the_tick_runs_the_stall_pass_after_the_merge_pass():
    import inspect

    from scripts.tick.steps import report

    source = inspect.getsource(report)
    assert source.index("ready.merge_pass") < source.index("stall_watch.stall_pass")
    assert source.index('"merge pass"') < source.index('"stall watch"')


def _alert(**fields: Any) -> str:
    row = {"slug": SLUG, "task": "t1", "title": "no title", "pr": URL, "owner": OWNER, "action": ALERTED, **fields}
    return stall_watch.ALERT.format(**{**row, "case": stall_watch.CASES[row["case"]]})


def _queued(swarm):
    return swarm.store.redis.smembers(swarm.store.key(SLUG, "stall-queued"))


def _alert_rows(swarm):
    return swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-alerts"))


def test_the_watch_settings_set_the_limits() -> None:
    swarm = Swarm(GREEN, environ={"AGENTIHOOKS_STALL_GREEN_MINUTES": "3"})
    swarm.tick(START)
    swarm.tick(START + 3 * MINUTE)
    assert _alerted(swarm)


def test_an_alert_goes_to_the_master_owning_the_task_phase():
    swarm = Swarm(GREEN, task={"phase": "p2"})
    swarm.ledger.phases = [{"id": "p1"}, {"id": "p2"}]
    MasterSeats(swarm.store.redis).set_count(SLUG, 2)
    seats = masters.seats(SLUG, 2)
    for index, seat in enumerate(seats):
        swarm.store.put_agent(SLUG, AgentRecord(f"master@abc-000{index + 5}", MASTER, "", seat=seat))
    swarm.tick(START)
    [action] = swarm.tick(START + 10 * MINUTE)
    assert action.endswith(f"; told {seats[1]}")


def test_an_alert_for_a_second_seat_whose_master_never_launched_lands_in_the_front_door_inbox():
    swarm = Swarm(GREEN, task={"phase": "p2"})
    swarm.ledger.phases = [{"id": "p1"}, {"id": "p2"}]
    MasterSeats(swarm.store.redis).set_count(SLUG, 2)
    front, second = masters.seats(SLUG, 2)
    swarm.store.put_agent(SLUG, AgentRecord("master@abc-0005", MASTER, "", seat=front))
    swarm.store.put_agent(
        SLUG, AgentRecord("master@abc-0006", MASTER, "master-2", seat=second, state="starting", started_at=1)
    )
    swarm.store.seats.occupy(second, "master@abc-0006", at=1)
    swarm.tick(START)
    [action] = swarm.tick(START + 10 * MINUTE)
    assert action.endswith(f"; told {front}")
    assert [item.address for item in swarm.inbox()] == [front]
    assert InboxStore(swarm.store.redis).inbox(second) == []


def test_the_tick_stall_step_tells_the_front_door_when_the_second_seat_never_launched(monkeypatch):
    from types import SimpleNamespace

    from scripts.tick.steps import live_agents, report

    swarm = Swarm(GREEN, task={"phase": "p2"})
    swarm.ledger.phases = [{"id": "p1"}, {"id": "p2"}]
    MasterSeats(swarm.store.redis).set_count(SLUG, 2)
    front, second = masters.seats(SLUG, 2)
    swarm.store.put_agent(SLUG, AgentRecord("master@abc-0005", MASTER, "", seat=front))
    swarm.store.put_agent(
        SLUG, AgentRecord("master@abc-0006", MASTER, "master-2", seat=second, state="starting", started_at=1)
    )
    swarm.store.seats.occupy(second, "master@abc-0006", at=1)
    for name in stall_watch.ENV.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(stall_watch, "ready_lanes", lambda *args: lambda lane: [])
    monkeypatch.setattr(ledger_events, "view", swarm.pulls.get)
    runtime = SimpleNamespace(live_names=lambda: {OWNER, "master@abc-0005"}, retire=lambda agent, homes: True)
    now = [START]
    cli = SimpleNamespace(skip_refused=lambda function, *args: function(*args), now_ms=lambda: now[0])

    def step() -> list[str]:
        values = {
            "store": swarm.store,
            "slug": SLUG,
            "ledger": swarm.ledger,
            "runtime": runtime,
            "agents": swarm.store.agents(SLUG),
            "box": {},
            "view": swarm.pulls.get,
            "doc": swarm.ledger.state(SLUG),
            "config": SimpleNamespace(repo="/repo"),
        }
        live_agents._live_agents(cli, values.__getitem__)
        return report._stall_watch(cli, values.__getitem__)

    step()
    now[0] = START + 10 * MINUTE
    [action] = step()
    assert action.endswith(f"; told {front}")
    assert [item.address for item in swarm.inbox()] == [front]
    assert InboxStore(swarm.store.redis).inbox(second) == []


def test_a_closed_pull_request_clears_its_queue_mark():
    swarm = Swarm(QUEUED)
    swarm.tick(START)
    assert _queued(swarm) == {"t1"}
    swarm.pulls[URL] = replace(QUEUED, state="MERGED", queued=False)
    assert swarm.tick(START + MINUTE) == []
    assert _queued(swarm) == set()


def test_a_task_that_leaves_review_drops_its_queue_mark():
    swarm = Swarm(QUEUED)
    swarm.tick(START)
    swarm.ledger.rows["t1"]["state"] = "done"
    swarm.tick(START + MINUTE)
    assert _queued(swarm) == set()


def test_two_stalled_pull_requests_act_in_the_same_tick() -> None:
    other, url = "engineer@abc-0002", "https://github.com/o/r/pull/8"
    swarm = Swarm(GREEN)
    swarm.ledger.rows["t2"] = {**swarm.ledger.rows["t1"], "id": "t2", "pr_url": url, "claimed_by": other}
    swarm.pulls[url] = GREEN
    swarm.live.add(other)
    swarm.store.put_agent(SLUG, AgentRecord(other, "eng", "t2", seat="eng-2@sw"))
    swarm.tick(START)
    assert len(swarm.tick(START + 10 * MINUTE)) == 2
    assert _alerted(swarm) and _alerted(swarm, "t2") and swarm.retired == []


def test_a_stall_mark_is_forgotten_once_the_pull_request_stops_stalling() -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.pulls[URL] = RUNNING
    swarm.tick(START + 5 * MINUTE)
    assert swarm.store.redis.hgetall(swarm.store.key(SLUG, "stall-seen")) == {}
    swarm.pulls[URL] = GREEN
    swarm.tick(START + 6 * MINUTE)
    assert swarm.tick(START + 15 * MINUTE) == [] and not _alerted(swarm)
    swarm.tick(START + 16 * MINUTE)
    assert _alerted(swarm)


def test_outage_time_is_measured_over_the_stall_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def paused(slug, since, now):
        calls.append((slug, since, now))
        return (now - since) // 2

    monkeypatch.setattr(stall_watch.outage, "paused_ms", paused)
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 19 * MINUTE)
    assert not _alerted(swarm)
    swarm.tick(START + 20 * MINUTE)
    assert _alerted(swarm) and (SLUG, START, START + 20 * MINUTE) in calls


@pytest.mark.parametrize("nobody", ["", None])
def test_a_red_pull_request_with_no_owner_alerts_and_names_nobody(nobody: str | None) -> None:
    swarm = Swarm(RED, task={"claimed_by": nobody})
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert swarm.inbox()[0].text == _alert(case="red", minutes=15, wait=30, owner="nobody")


def test_a_provider_error_on_the_owner_pane_holds_its_alert() -> None:
    swarm = Swarm(GREEN)
    swarm.store.redis.set(swarm.store.key(SLUG, outage.PANE, OWNER), "provider error")
    swarm.tick(START)
    assert swarm.tick(START + 10 * MINUTE) == [] and not _alerted(swarm) and swarm.retired == []


def test_a_task_finished_since_the_snapshot_is_left_alone():
    swarm = Swarm(GREEN)
    swarm.tick(START)
    before = copy.deepcopy(swarm.ledger.state(SLUG))
    swarm.ledger.rows["t1"]["state"] = "done"
    assert swarm.tick(START + 10 * MINUTE, before) == []
    assert swarm.retired == [] and swarm.ledger.updates == []


def test_a_finished_owner_record_is_not_retired_and_no_other_agent_is() -> None:
    other = "engineer@abc-0000"
    swarm = Swarm(GREEN)
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", seat="eng-1@sw", state="finished"))
    swarm.store.put_agent(SLUG, AgentRecord(other, "eng", "t9", seat="eng-2@sw"))
    swarm.live.add(other)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert other in [a.name for a in swarm.store.agents(SLUG) if a.state != "finished"]


@pytest.mark.feature("repeated-subject-notices-pass-the-seen-claim")
def test_each_stall_of_a_task_passes_the_seen_claim() -> None:
    """A task that stalls again after a new push alerts the master again through the seen claim."""
    from scripts.inbox import seen

    swarm = Swarm(GREEN)
    swarm.store.update(SLUG, gates={})
    inbox = InboxStore(swarm.store.redis)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    (first,) = seen.claim(inbox, LEAD)
    inbox.close(first.id, LEAD, "done", "handled")
    swarm.pulls[URL] = replace(GREEN, pushed_at=START + 20 * MINUTE)
    swarm.tick(START + 30 * MINUTE)
    assert [item.ref for item in seen.claim(inbox, LEAD)] == [f"sw:stall:t1:green:{START + 20 * MINUTE}:alert"]
    assert first.ref == f"sw:stall:t1:green:{START}:alert"


@pytest.mark.feature("repeated-subject-notices-pass-the-seen-claim")
def test_the_same_stall_answered_once_is_not_shown_again() -> None:
    """A stall alert the master answered is not shown again while the same stall lasts."""
    from scripts.inbox import seen

    swarm = Swarm(GREEN)
    swarm.store.update(SLUG, gates={})
    inbox = InboxStore(swarm.store.redis)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    (first,) = seen.claim(inbox, LEAD)
    inbox.close(first.id, LEAD, "done", "handled")
    swarm.tick(START + 11 * MINUTE)
    assert seen.claim(inbox, LEAD) == []
    assert [item.id for item in swarm.inbox()] == [first.id]


@pytest.mark.feature("swarm-stall-watch-answered-alert-not-resent")
def test_an_answered_stall_alert_is_not_sent_again_until_the_stall_grows() -> None:
    """An answered stall alert is not sent again while that stall lasts; a new stall alerts."""
    swarm = Swarm(GREEN)
    swarm.store.update(SLUG, gates={})
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    [first] = swarm.inbox()
    InboxStore(swarm.store.redis).close(first.id, LEAD, "done", "handled")
    assert [swarm.tick(START + minutes * MINUTE) for minutes in (11, 12, 25)] == [[], [], []]
    assert [item.id for item in swarm.inbox()] == [first.id]
    swarm.pulls[URL] = replace(GREEN, pushed_at=START + 20 * MINUTE)
    swarm.tick(START + 30 * MINUTE)
    refs = [item.ref for item in swarm.inbox() if item.id != first.id]
    assert refs == [f"sw:stall:t1:green:{START + 20 * MINUTE}:alert"]


@pytest.mark.feature("swarm-stall-watch-answered-alert-not-resent")
def test_an_answered_stall_is_forgotten_once_its_task_leaves_review() -> None:
    """The answered alert a held task keeps is dropped on the first pass that no longer holds the task."""
    swarm = Swarm(GREEN)
    swarm.store.update(SLUG, gates={})
    answered = swarm.store.key(SLUG, stall_watch.ANSWERED)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    InboxStore(swarm.store.redis).close(swarm.inbox()[0].id, LEAD, "done", "handled")
    swarm.tick(START + 11 * MINUTE)
    assert swarm.store.redis.hkeys(answered) == ["t1"]
    swarm.ledger.rows["t1"]["state"] = "done"
    swarm.tick(START + 12 * MINUTE)
    assert swarm.store.redis.hkeys(answered) == []


@pytest.mark.feature("swarm-stall-watch-wait-keeps-alerted-start")
@pytest.mark.parametrize("answer_seen", [True, False])
@pytest.mark.parametrize(("pull", "live", "limit"), [(GREEN, True, 10), (RUNNING, False, 10), (CONFLICTING, False, 5)])
def test_an_answered_stall_stays_quiet_after_its_task_waits(
    pull: PullRequest, live: bool, limit: int, answer_seen: bool
) -> None:
    """A stall the master answered sends no second alert when its task waits and the wait ends."""
    swarm = Swarm(pull, task={"depends_on": ["fix"]}, live=live)
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "done"}
    swarm.tick(START)
    swarm.tick(START + limit * MINUTE)
    [first] = swarm.inbox()
    InboxStore(swarm.store.redis).close(first.id, LEAD, "done", "handled")
    if answer_seen:
        swarm.tick(START + (limit + 1) * MINUTE)
    swarm.ledger.rows["fix"]["state"] = "pr"
    for minutes in (2, 3):
        swarm.tick(START + (limit + minutes) * MINUTE)
    swarm.ledger.rows["fix"]["state"] = "done"
    for limits in (3, 4, 5):
        swarm.tick(START + limits * limit * MINUTE)
    assert [item.id for item in swarm.inbox()] == [first.id]


@pytest.mark.feature("swarm-stall-watch-wait-keeps-alerted-start")
def test_a_new_stall_after_an_answered_one_gets_the_full_limit_after_a_wait() -> None:
    """A stall that never alerted counts from the end of its task's wait, whatever the master answered before."""
    swarm = Swarm(GREEN, task={"depends_on": ["fix"]})
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "done"}
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    [first] = swarm.inbox()
    InboxStore(swarm.store.redis).close(first.id, LEAD, "done", "handled")
    swarm.pulls[URL] = RUNNING
    swarm.tick(START + 11 * MINUTE)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + 12 * MINUTE)
    swarm.ledger.rows["fix"]["state"] = "pr"
    swarm.tick(START + 13 * MINUTE)
    swarm.ledger.rows["fix"]["state"] = "done"
    resumed = START + 40 * MINUTE
    swarm.tick(resumed)
    swarm.tick(resumed + 9 * MINUTE)
    assert [item.id for item in swarm.inbox()] == [first.id]
    swarm.tick(resumed + 10 * MINUTE)
    assert [item.ref for item in swarm.inbox() if item.id != first.id] == [f"sw:stall:t1:green:{resumed}:alert"]


@pytest.mark.feature("swarm-stall-watch-wait-keeps-alerted-start")
def test_an_answered_stall_that_ends_and_returns_inside_a_wait_alerts_again() -> None:
    """A stall that ended while its task waited is a new one when it returns, so it alerts after its full limit."""
    swarm = Swarm(GREEN, task={"depends_on": ["fix"]})
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "done"}
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    [first] = swarm.inbox()
    InboxStore(swarm.store.redis).close(first.id, LEAD, "done", "handled")
    swarm.ledger.rows["fix"]["state"] = "pr"
    swarm.tick(START + 11 * MINUTE)
    swarm.pulls[URL] = RUNNING
    swarm.tick(START + 12 * MINUTE)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + 13 * MINUTE)
    swarm.ledger.rows["fix"]["state"] = "done"
    resumed = START + 14 * MINUTE
    swarm.tick(resumed)
    swarm.tick(resumed + 10 * MINUTE)
    assert [item.ref for item in swarm.inbox() if item.id != first.id] == [f"sw:stall:t1:green:{resumed}:alert"]


def test_an_open_unclaimed_alert_is_not_repeated_when_the_task_waits_again():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    swarm.ready["eng"] = []
    swarm.tick(START + 16 * MINUTE)
    swarm.ready["eng"] = [swarm.ledger.rows["t1"]]
    swarm.tick(START + 17 * MINUTE)
    assert swarm.tick(START + 32 * MINUTE) == [] and len(swarm.inbox()) == 1


def test_an_unclaimed_alert_names_the_ledger_row_and_no_pull_request():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ledger.rows["t1"]["title"] = "Ready work"
    swarm.ready["eng"] = [{"id": "t1"}]
    swarm.tick(START)
    actions = swarm.tick(START + 15 * MINUTE)
    assert actions == [
        f"stall: task t1 ready and unclaimed while its lane is full for 15 minutes, {ALERTED}; told {LEAD}"
    ]
    [item] = swarm.inbox()
    assert item.text == _alert(**UNCLAIMED_ALERT, title="Ready work; eng lane: 1 ready tasks")


def test_an_unclaimed_task_missing_from_the_snapshot_is_named_from_its_lane():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ready["eng"] = [{"id": "t3", "title": "Ghost"}]
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    assert item.text == _alert(**UNCLAIMED_ALERT, title="Ghost; eng lane: 1 ready tasks", task="t3")


def test_two_unclaimed_tasks_alert_in_the_same_tick():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ledger.rows["t3"] = {"id": "t3", "state": "open", "claimed_by": "", "lane": "eng"}
    swarm.ready["eng"].append(swarm.ledger.rows["t3"])
    swarm.tick(START)
    assert len(swarm.tick(START + 15 * MINUTE)) == 1


def test_many_ready_tasks_send_one_lane_alert_with_the_ready_count():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    for index in range(3, 56):
        task = {"id": f"t{index}", "state": "open", "claimed_by": "", "lane": "eng"}
        swarm.ledger.rows[task["id"]] = task
        swarm.ready["eng"].append(task)
    swarm.tick(START)
    assert len(swarm.tick(START + 15 * MINUTE)) == 1
    [item] = swarm.inbox()
    assert "54 ready tasks" in item.text
    assert "eng lane" in item.text
    assert swarm.tick(START + 16 * MINUTE) == []


def test_an_operator_capped_lane_never_alerts_about_unclaimed_tasks():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.store.update(SLUG, max_eng=1, max_ci=0, max_plan=0, scaling="manual")
    assert swarm.tick(START) == []
    assert swarm.tick(START + 180 * MINUTE) == []
    assert swarm.inbox() == []


def test_an_existing_lane_alert_never_escalates_after_manual_caps_apply():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    swarm.store.update(SLUG, max_eng=1, max_ci=0, max_plan=0, scaling="manual")
    assert swarm.tick(START + 45 * MINUTE) == []
    assert swarm.ledger.priorities == []
    assert swarm.posted == []
    assert InboxStore(swarm.store.redis).get(item.id).state == "done"


@pytest.mark.parametrize("pull,limit", [(GREEN, 10), (CONFLICTING, 5)])
@pytest.mark.parametrize("clock", ["pushed_at", "red_at"])
def test_a_new_pull_request_event_restarts_the_stall_limit(pull: PullRequest, limit: int, clock: str) -> None:
    swarm = Swarm(pull, live=False)
    swarm.tick(START)
    event = START + 3 * MINUTE
    swarm.pulls[URL] = replace(pull, **{clock: event})
    assert swarm.tick(event + (limit - 1) * MINUTE) == []
    swarm.tick(event + limit * MINUTE)
    assert _alerted(swarm)


def test_another_task_record_cannot_extend_the_current_claim_limit() -> None:
    swarm = Swarm(CONFLICTING, live=False)
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "another", started_at=START + 180 * MINUTE))
    swarm.tick(START)
    swarm.tick(START + 5 * MINUTE)
    assert _alerted(swarm)


def test_a_new_push_does_not_extend_the_missing_owner_limit() -> None:
    swarm = Swarm(RUNNING, live=False)
    swarm.tick(START)
    swarm.pulls[URL] = replace(RUNNING, pushed_at=START + 9 * MINUTE)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm)


def test_an_epoch_event_alerts_at_the_exact_red_limit_without_an_owner() -> None:
    swarm = Swarm(PullRequest("OPEN", None, 0, True, True, head="h"), task={"claimed_by": ""})
    swarm.tick(15 * MINUTE)
    assert _alerted(swarm)
    assert "red with no push for 15 minutes" in swarm.inbox()[0].text


@pytest.mark.parametrize("state,owner", [("claimed", ""), ("open", OWNER), ("blocked", "")])
def test_stale_ready_candidates_are_not_counted_or_alerted(state, owner):
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ledger.rows["t1"].update(state=state, claimed_by=owner)
    assert swarm.tick(START) == []
    assert swarm.tick(START + 180 * MINUTE) == []
    assert swarm.inbox() == []


def test_a_lane_alert_without_a_snapshot_task_survives_a_ready_list_gap():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ready["eng"] = [{"id": "t3"}]
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    assert "no title; eng lane: 1 ready tasks" in item.text
    assert item.state != "done"
    swarm.ready["eng"] = []
    assert swarm.tick(START + 16 * MINUTE) == []
    assert InboxStore(swarm.store.redis).get(item.id).state != "done"
    swarm.tick(START + 45 * MINUTE)
    assert [target for target, _ in swarm.ledger.priorities] == ["tasks/t3"]


def test_a_legacy_lane_alert_reads_its_lane_from_the_task():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    key = swarm.store.key(SLUG, "stall-alerts")
    row = json.loads(swarm.store.redis.hget(key, "t1"))
    del row["lane"]
    swarm.store.redis.hset(key, "t1", json.dumps(row))
    assert swarm.tick(START + 16 * MINUTE) == []
    assert InboxStore(swarm.store.redis).get(item.id).state != "done"
    swarm.tick(START + 45 * MINUTE)
    assert [target for target, _ in swarm.ledger.priorities] == ["tasks/t1"]


def test_each_full_lane_alerts_once_in_the_same_tick():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.store.put_agent(SLUG, AgentRecord("ci", "ci", "t3"))
    swarm.ledger.rows["t4"] = {"id": "t4", "state": "open", "claimed_by": "", "lane": "ci"}
    swarm.ready["ci"] = [swarm.ledger.rows["t4"]]
    swarm.tick(START)
    assert len(swarm.tick(START + 15 * MINUTE)) == 2
    items = swarm.inbox()
    assert len(items) == 2
    assert any("eng lane: 1 ready tasks" in item.text for item in items)
    assert any("ci lane: 1 ready tasks" in item.text for item in items)


def test_a_lane_alert_stays_open_when_its_first_task_is_taken():
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.ledger.rows["t3"] = {"id": "t3", "state": "open", "claimed_by": "", "lane": "eng"}
    swarm.ready["eng"].append(swarm.ledger.rows["t3"])
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    swarm.ledger.rows["t1"].update(state="claimed", claimed_by=OWNER)
    swarm.ready["eng"] = [swarm.ledger.rows["t3"]]
    assert swarm.tick(START + 16 * MINUTE) == []
    assert InboxStore(swarm.store.redis).get(item.id).state != "done"


@pytest.mark.parametrize(
    ("lane", "configured", "agents", "alerts"),
    [
        ("eng", {"eng": 1}, [], 1),
        ("ci", {"eng": 1}, [("ci@abc-0001", "ci", "working")], 0),
        ("eng", {"eng": 2, "ci": 1}, [], 0),
        ("eng", {"eng": 0, "ci": 0}, [], 0),
        ("eng", {"eng": 1}, [(OWNER, "eng", "finished"), ("ci@abc-0001", "ci", "working")], 0),
        ("ci", {"eng": 2, "ci": 1}, [("ci@abc-0001", "ci", "working")], 1),
    ],
)
def test_a_lane_is_full_only_when_its_own_working_agents_fill_its_configured_seats(lane, configured, agents, alerts):
    swarm = Swarm(RUNNING)
    for name, agent_lane, state in agents:
        swarm.store.put_agent(SLUG, AgentRecord(name, agent_lane, "t9", state=state))
    swarm.ledger.rows["t1"].update(state="open", claimed_by="", pr_url="", lane=lane)
    swarm.ready[lane] = [swarm.ledger.rows["t1"]]
    decision = {"configured": configured, "placeable": {"claude": 1}}
    swarm.store.redis.set(swarm.store.key(SLUG, "quota-capacity"), json.dumps(decision))
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    assert len(swarm.inbox()) == alerts


@pytest.mark.parametrize(("state", "claimed_by"), [("claimed", OWNER), ("claimed", ""), ("open", OWNER)])
def test_an_unclaimed_alert_closes_once_the_task_is_taken(state, claimed_by):
    swarm = Swarm(RUNNING)
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    [item] = swarm.inbox()
    swarm.ledger.rows["t1"].update(state=state, claimed_by=claimed_by)
    swarm.ready["eng"] = []
    swarm.tick(START + 16 * MINUTE)
    closed = InboxStore(swarm.store.redis).get(item.id)
    assert (closed.state, closed.reason) == ("done", "done: task t1 was claimed")
    assert _alert_rows(swarm) == {}


def test_an_alert_still_escalates_after_the_next_claim() -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    swarm.ledger.rows["t1"].update(state="claimed", claimed_by="engineer@abc-0009")
    swarm.live.add("engineer@abc-0009")
    swarm.pulls[URL] = RUNNING
    assert swarm.tick(START + 30 * MINUTE) == ["stall on task t1 unanswered, raised to the operator"]


def test_an_escalation_names_the_stall_in_priorities_and_ntfy() -> None:
    swarm = Swarm(GREEN)
    swarm.refusal = "ntfy failed: HTTP Error 401: Unauthorized"
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    actions = swarm.tick(START + 30 * MINUTE)
    text = (
        f"Stall unanswered: task t1 green and not queued for 10 minutes, pull request {URL}, owner {OWNER}, {ALERTED}."
    )
    assert swarm.ledger.priorities == [("tasks/t1", text)]
    assert swarm.posted == [("https://ntfy.example/alerts", "Swarm sw stall", text)]
    assert swarm.envs == [swarm.environ]
    assert actions == [f"stall on task t1 unanswered, raised to the operator; {swarm.refusal}"]


def _row(tid: str, item: str, **extra: Any) -> str:
    row = {"task": tid, "case": "green", "pr": URL, "owner": OWNER, "minutes": 10, "action": ALERTED}
    return json.dumps({**row, "limit": 10, "at": START, "item": item, **extra})


REFUSED = "ntfy failed: HTTP Error 503: Service Unavailable"
ACCEPTED = "sw: stall alert on task t1 accepted\n"
REFUSED_AGAIN = ["stall alert on task t1 refused again, sent once more on the next pass"]


def _refused_escalation() -> Swarm:
    swarm = Swarm(GREEN)
    swarm.refusal = REFUSED
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    swarm.tick(START + 30 * MINUTE)
    assert len(swarm.posted) == 1 and len(swarm.ledger.priorities) == 1
    return swarm


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_an_accepted_stall_alert_leaves_one_line_and_is_never_sent_again(capsys: pytest.CaptureFixture[str]) -> None:
    """The line names the swarm and the task only, never the address or the credentials of the alert."""
    swarm = Swarm(GREEN, environ={"NTFY_USER": "alerts", "NTFY_PASS": "pw"})
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    assert capsys.readouterr().out == ""
    swarm.tick(START + 30 * MINUTE)
    assert capsys.readouterr().out == ACCEPTED
    assert [swarm.tick(START + minutes * MINUTE) for minutes in (31, 32, 60)] == [[], [], []]
    assert capsys.readouterr().out == "" and len(swarm.posted) == 1


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_a_refused_stall_alert_is_sent_again_until_it_is_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    """Each pass sends a refused alert again; Priorities get it once and no send follows an accepted one."""
    swarm = _refused_escalation()
    assert swarm.tick(START + 31 * MINUTE) == REFUSED_AGAIN
    assert capsys.readouterr().out == "" and len(swarm.posted) == 2
    swarm.refusal = ""
    assert swarm.tick(START + 32 * MINUTE) == []
    assert capsys.readouterr().out == ACCEPTED and len(swarm.posted) == 3
    assert swarm.tick(START + 33 * MINUTE) == []
    assert capsys.readouterr().out == "" and len(swarm.posted) == 3
    assert len(set(swarm.posted)) == 1 and len(swarm.ledger.priorities) == 1


def _answer(swarm: Swarm) -> None:
    InboxStore(swarm.store.redis).close(swarm.inbox()[0].id, "master@sw", "done", "handled")


ENDS: dict[str, Callable[[Swarm], object]] = {
    "moving": lambda swarm: swarm.pulls.update({URL: RUNNING}),
    "another case": lambda swarm: swarm.pulls.update({URL: replace(RED, red_at=START + 30 * MINUTE)}),
    "merged": lambda swarm: swarm.pulls.update({URL: replace(GREEN, state="MERGED")}),
    "done": lambda swarm: swarm.ledger.rows["t1"].update(state="done"),
    "no pull request": lambda swarm: swarm.ledger.rows["t1"].update(pr_url=""),
    "gone": lambda swarm: swarm.ledger.rows.pop("t1"),
    "answered": _answer,
}


@pytest.mark.feature("stall-alert-logged-and-retried")
@pytest.mark.parametrize("end", ENDS)
def test_a_refused_stall_alert_is_not_sent_again_once_the_stall_ended(end: str) -> None:
    swarm = _refused_escalation()
    ENDS[end](swarm)
    swarm.refusal = ""
    assert swarm.tick(START + 31 * MINUTE) == []
    assert len(swarm.posted) == 1


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_a_refused_stall_alert_is_sent_again_while_its_pull_request_cannot_be_read() -> None:
    swarm = _refused_escalation()
    swarm.pulls.clear()
    swarm.tick(START + 31 * MINUTE)
    assert len(swarm.posted) == 2


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_a_refused_lane_alert_is_sent_again_until_the_task_is_taken() -> None:
    swarm = Swarm(RUNNING)
    swarm.refusal = REFUSED
    _full_lane(swarm)
    swarm.tick(START)
    swarm.tick(START + 15 * MINUTE)
    swarm.tick(START + 45 * MINUTE)
    assert swarm.tick(START + 46 * MINUTE) == REFUSED_AGAIN
    assert len(swarm.posted) == 2
    swarm.ledger.rows["t1"].update(state="claimed", claimed_by=OWNER)
    swarm.ready["eng"] = []
    assert swarm.tick(START + 47 * MINUTE) == []
    assert len(swarm.posted) == 2


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_one_refusal_ends_the_sends_of_a_pass(capsys: pytest.CaptureFixture[str]) -> None:
    """A receiver that is down costs a pass one send, and every alert still goes out once it answers."""
    swarm = Swarm(GREEN)
    other = "https://github.com/o/r/pull/8"
    swarm.ledger.rows["t2"] = {"id": "t2", "state": "pr", "pr_url": other, "claimed_by": OWNER}
    swarm.pulls[other] = GREEN
    swarm.refusal = REFUSED
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    raised = sorted(line.partition("; ")[2] for line in swarm.tick(START + 30 * MINUTE))
    assert raised == [REFUSED, "sent on the next pass, since another alert of this pass was refused"]
    assert len(swarm.posted) == 1 and len(swarm.ledger.priorities) == 2
    swarm.refusal = ""
    assert swarm.tick(START + 31 * MINUTE) == []
    assert len(swarm.posted) == 3 and len(swarm.ledger.priorities) == 2
    lines = sorted(capsys.readouterr().out.splitlines())
    assert lines == [f"sw: stall alert on task {tid} accepted" for tid in ("t1", "t2")]


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_a_pass_that_dies_after_an_accepted_alert_never_sends_it_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    swarm = _refused_escalation()
    swarm.refusal = ""

    def dies(*_: object) -> None:
        raise RuntimeError("the pass ended")

    with monkeypatch.context() as patched:
        patched.setattr(stall_watch.timing, "emit", dies)
        with pytest.raises(RuntimeError):
            swarm.tick(START + 31 * MINUTE)
    assert len(swarm.posted) == 2
    assert swarm.tick(START + 32 * MINUTE) == [] and len(swarm.posted) == 2


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_an_answer_that_is_not_http_counts_as_a_refusal() -> None:
    def garbled(*_: object, **__: object) -> None:
        raise http.client.BadStatusLine("garbled")

    assert stall_watch.ntfy("https://ntfy.example/t", "Stall", "body", {}, garbled) == "ntfy failed: garbled"


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_an_alert_raised_before_retries_were_kept_is_not_sent_again() -> None:
    swarm = Swarm(GREEN)
    item = InboxStore(swarm.store.redis).send("swarm", "master@sw", "old").id
    swarm.store.redis.hset(swarm.store.key(SLUG, "stall-alerts"), "t1", _row("t1", item, escalated=START))
    assert swarm.tick(START + 30 * MINUTE) == [] and swarm.posted == []


@pytest.mark.feature("stall-alert-logged-and-retried")
def test_the_fresh_session_check_reads_the_retry_of_the_installed_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import stall_alert_retry

    assert stall_alert_retry.kept()
    monkeypatch.setattr(stall_watch, "_lasting", lambda *_: False)
    assert not stall_alert_retry.kept()


@pytest.mark.feature("stall-alert-new-kind-replaces-open-one")
def test_a_new_kind_of_stall_replaces_the_open_alert_of_its_pull_request() -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    [first] = swarm.inbox()
    swarm.pulls[URL] = replace(RED, red_at=START + 11 * MINUTE)
    assert swarm.tick(START + 25 * MINUTE) == []
    [action] = swarm.tick(START + 26 * MINUTE)
    assert action.startswith("stall: task t1 red with no push for 15 minutes")
    inbox = InboxStore(swarm.store.redis)
    closed = inbox.get(first.id)
    assert (closed.state, closed.reason) == ("done", "done: the stall is now red with no push")
    [second] = [item for item in swarm.inbox() if item.id != first.id]
    assert second.state != "done" and second.ref == f"sw:stall:t1:red:{START + 11 * MINUTE}:alert"
    assert swarm.tick(START + 27 * MINUTE) == [] and len(swarm.inbox()) == 2
    assert [finding.summary for finding in stall_watch.findings(swarm.store, SLUG)] == [
        "red with no push for 15 minutes"
    ]


@pytest.mark.feature("stall-alert-new-kind-replaces-open-one")
def test_a_replaced_alert_that_was_refused_is_never_sent_and_the_new_one_escalates_once() -> None:
    swarm = _refused_escalation()
    swarm.refusal = ""
    swarm.pulls[URL] = replace(RED, red_at=START + 30 * MINUTE)
    swarm.tick(START + 45 * MINUTE)
    assert swarm.tick(START + 74 * MINUTE) == [] and len(swarm.posted) == 1
    assert swarm.tick(START + 75 * MINUTE) == ["stall on task t1 unanswered, raised to the operator"]
    assert swarm.tick(START + 76 * MINUTE) == [] and len(swarm.posted) == 2
    assert "red with no push" in swarm.posted[1][2]


@pytest.mark.feature("stall-alert-new-kind-replaces-open-one")
def test_a_second_stall_of_the_same_kind_stays_quiet_while_the_first_alert_is_open() -> None:
    swarm = Swarm(GREEN)
    swarm.tick(START)
    swarm.tick(START + 10 * MINUTE)
    swarm.pulls[URL] = replace(GREEN, pushed_at=START + 11 * MINUTE)
    assert swarm.tick(START + 25 * MINUTE) == [] and len(swarm.inbox()) == 1


def test_an_alert_whose_item_is_gone_is_dropped():
    swarm = Swarm(RUNNING)
    swarm.store.redis.hset(swarm.store.key(SLUG, "stall-alerts"), "t1", _row("t1", "missing"))
    assert swarm.tick(START + 30 * MINUTE) == []
    assert _alert_rows(swarm) == {} and swarm.ledger.priorities == []


def test_each_alert_row_is_judged_on_its_own():
    swarm = Swarm(RUNNING)
    inbox, key = InboxStore(swarm.store.redis), swarm.store.key(SLUG, "stall-alerts")
    swarm.store.redis.hset(key, "t0", _row("t0", "missing"))
    swarm.store.redis.hset(key, "t5", _row("t5", inbox.send("swarm", "master@sw", "old").id, escalated=START))
    swarm.store.redis.hset(key, "t9", _row("t9", inbox.send("swarm", "master@sw", "due").id))
    assert swarm.tick(START + 20 * MINUTE) == ["stall on task t9 unanswered, raised to the operator"]
    assert [item for item, _ in swarm.ledger.priorities] == ["tasks/t9"]


RULES = [(GREEN, True, 10), (RED, True, 15), (RUNNING, False, 10), (CONFLICTING, False, 5)]


def _wait(swarm, on, name=OWNER):
    idle.declare_wait(swarm.store.redis, SLUG, name, START + 600 * MINUTE, "held behind its fix", START, on=on)


def _held_then_released(swarm: "Swarm", limit: int, release: Callable[[], object]) -> None:
    assert swarm.tick(START) == []
    assert swarm.tick(START + 6 * limit * MINUTE) == []
    assert not _alerted(swarm) and swarm.retired == [] and swarm.inbox() == [] and swarm.ledger.updates == []
    release()
    swarm.tick(START + 7 * limit * MINUTE)
    swarm.tick(START + 8 * limit * MINUTE)
    assert _alerted(swarm)


@pytest.mark.parametrize(("pull", "live", "limit"), RULES)
def test_an_open_dependency_holds_every_stall_rule_until_it_is_done(pull, live, limit):
    swarm = Swarm(pull, task={"depends_on": ["fix"]}, live=live)
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "pr"}
    _held_then_released(swarm, limit, lambda: swarm.ledger.rows["fix"].update(state="done"))


@pytest.mark.feature("landed-piece-order-and-stall")
@pytest.mark.parametrize(("pull", "live", "limit"), RULES)
def test_an_open_dependency_holds_every_stall_rule_until_it_is_on_dev(
    pull: ledger_events.PullRequest, live: bool, limit: int
) -> None:
    swarm = Swarm(pull, task={"depends_on": ["fix"]}, live=live)
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "pr"}
    landed = {"state": "open", "awaiting": "fresh", "pr_url": f"https://github.com/o/r/commit/{'c' * 40}"}
    _held_then_released(swarm, limit, lambda: swarm.ledger.rows["fix"].update(landed))


@pytest.mark.feature("landed-piece-order-and-stall")
@pytest.mark.parametrize(("pull", "live", "limit"), RULES)
def test_a_services_waiter_holds_every_stall_rule_until_its_landed_piece_is_done(
    pull: ledger_events.PullRequest, live: bool, limit: int
) -> None:
    swarm = Swarm(pull, task={"kind": "ops", "depends_on": ["fix"]}, live=live)
    swarm.ledger.rows["fix"] = {
        "id": "fix",
        "state": "open",
        "awaiting": "fresh",
        "pr_url": f"https://github.com/o/r/commit/{'c' * 40}",
    }
    _held_then_released(swarm, limit, lambda: swarm.ledger.rows["fix"].update(state="done"))


@pytest.mark.parametrize("depends_on", [["t1"], []])
def test_an_own_or_no_dependency_does_not_hold_a_stall(depends_on: list[str]) -> None:
    swarm = Swarm(RED, task={"depends_on": depends_on})
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm)


@pytest.mark.parametrize("state", ["blocked", "claimed", None])
def test_a_blocked_or_unknown_dependency_holds_a_stall_as_claiming_does(state):
    swarm = Swarm(RED, task={"depends_on": ["fix"]})
    if state:
        swarm.ledger.rows["fix"] = {"id": "fix", "state": state}
    assert swarm.tick(START + 60 * MINUTE) == []
    assert swarm.ledger.rows["t1"]["state"] == "pr" and swarm.retired == []


def test_a_release_record_without_awaiting_does_not_hold_a_stall() -> None:
    swarm = Swarm(RED)
    swarm.ledger.rows["repair"] = {"id": "repair", "state": "pr"}
    found = ready.held_record(URL, "h", "", OWNER, START)
    found["dependency"] = {"kind": "task", "target": "repair"}
    ready.save(swarm.store, SLUG, "t1", found)
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm)


@pytest.mark.parametrize(("pull", "live", "limit"), RULES)
def test_an_owner_wait_on_an_open_task_holds_every_stall_rule_until_it_is_done(pull, live, limit):
    swarm = Swarm(pull, live=live)
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "claimed"}
    _wait(swarm, {"kind": "task", "target": "fix"})
    _held_then_released(swarm, limit, lambda: swarm.ledger.rows["fix"].update(state="done"))


@pytest.mark.parametrize(("pull", "live", "limit"), RULES)
def test_an_owner_wait_on_another_open_pull_request_holds_every_stall_rule_until_it_merges(pull, live, limit):
    swarm = Swarm(pull, live=live)
    other = URL + "1"
    swarm.pulls[other] = RUNNING
    _wait(swarm, {"kind": "merge", "target": other})
    _held_then_released(swarm, limit, lambda: swarm.pulls.update({other: replace(RUNNING, state="MERGED")}))


@pytest.mark.parametrize(
    ("name", "on"),
    [
        (OWNER, {"kind": "checks", "target": URL}),
        (OWNER, {"kind": "merge", "target": URL}),
        (OWNER, None),
        ("engineer@abc-0002", {"kind": "task", "target": "fix"}),
    ],
)
def test_a_wait_on_its_own_pull_request_or_by_another_agent_does_not_hold_a_stall(
    name: str, on: dict[str, str] | None
) -> None:
    swarm = Swarm(RED)
    swarm.ledger.rows["fix"] = {"id": "fix", "state": "claimed"}
    _wait(swarm, on, name)
    swarm.tick(START + 15 * MINUTE)
    assert _alerted(swarm)


@pytest.mark.parametrize(("pull", "limit"), [(GREEN, 10), (RED, 15)])
def test_a_wait_the_tick_ended_gives_its_owner_the_full_limit_from_the_wake(pull: PullRequest, limit: int) -> None:
    swarm = Swarm(pull)
    inbox = InboxStore(swarm.store.redis)
    asked = inbox.send("master@sw", OWNER, "review this").id
    _wait(swarm, {"kind": "reply", "target": asked})
    assert swarm.tick(START) == []
    woke = START + 2 * limit * MINUTE
    inbox.close(asked, OWNER, "done", "answered")
    rows = {t["id"]: t for t in swarm.ledger.state(SLUG)["tasks"]}
    assert waits.end_pass(swarm.store, SLUG, rows, inbox, swarm.pulls.get, woke, swarm.pulls.get)
    assert 0 < swarm.store.redis.ttl(idle.key(SLUG, "woke", OWNER)) <= idle.BEAT_TTL_S
    idle.declare_wait(
        swarm.store.redis, SLUG, OWNER, woke + 600 * MINUTE, "queued", woke, on={"kind": "merge", "target": URL}
    )
    assert swarm.tick(woke) == [] and swarm.tick(woke + (limit - 1) * MINUTE) == []
    assert not _alerted(swarm) and swarm.retired == []
    swarm.tick(woke + limit * MINUTE)
    assert _alerted(swarm)


def test_a_wait_the_owner_ends_itself_moves_no_stall_clock() -> None:
    swarm = Swarm(GREEN)
    assert swarm.tick(START) == []
    idle.end_wait(swarm.store.redis, SLUG, OWNER, START + 9 * MINUTE)
    assert idle.woke(swarm.store.redis, SLUG, OWNER) == 0
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm)


REFRESHING = replace(RUNNING, pushed_at=START + MINUTE, checks_pending=True, required_pending=True)
RESTARTED_AT = "1970-01-01T02:50:00Z"


def _idle_owner(swarm):
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", state="idle", seat="eng-1@sw"))


def test_a_dropped_pull_request_with_refreshed_checks_in_progress_waits_for_them() -> None:
    swarm = Swarm(QUEUED)
    _idle_owner(swarm)
    swarm.tick(START)
    swarm.pulls[URL] = REFRESHING
    for minute in (1, 6, 30):
        assert swarm.tick(START + minute * MINUTE) == []
    assert not _alerted(swarm) and swarm.retired == [] and swarm.inbox() == []


def test_a_pull_request_removed_from_the_queue_and_not_requeued_is_still_reported() -> None:
    swarm = Swarm(QUEUED)
    _idle_owner(swarm)
    swarm.tick(START)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + MINUTE)
    assert not _alerted(swarm)
    swarm.tick(START + 6 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []
    assert "unmergeable or dropped from the queue for 5 minutes" in swarm.inbox()[0].text


def test_refreshed_checks_never_hold_a_dropped_pull_request_whose_owner_is_gone() -> None:
    swarm = Swarm(QUEUED, live=False)
    swarm.tick(START)
    swarm.pulls[URL] = REFRESHING
    swarm.tick(START + MINUTE)
    swarm.tick(START + 6 * MINUTE)
    assert not _alerted(swarm)
    swarm.tick(START + 10 * MINUTE)
    assert _alerted(swarm)
    assert "owner not live for 10 minutes" in swarm.inbox()[0].text


@pytest.mark.parametrize("fresh", [QUEUED, None, replace(GREEN, state="MERGED"), REFRESHING])
def test_a_stall_the_decision_time_read_no_longer_shows_keeps_its_owner(fresh: PullRequest | None) -> None:
    swarm = Swarm(QUEUED)
    _idle_owner(swarm)
    swarm.tick(START)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + MINUTE, reread={URL: fresh}.get)
    assert swarm.tick(START + 6 * MINUTE, reread={URL: fresh}.get) == []
    assert not _alerted(swarm) and swarm.retired == [] and swarm.inbox() == []


def test_a_stall_the_decision_time_read_confirms_alerts_the_task() -> None:
    swarm = Swarm(QUEUED)
    _idle_owner(swarm)
    swarm.tick(START)
    swarm.pulls[URL] = REFRESHING
    swarm.tick(START + MINUTE, reread={URL: GREEN}.get)
    assert not _alerted(swarm)
    swarm.pulls[URL] = GREEN
    swarm.tick(START + 2 * MINUTE, reread={URL: GREEN}.get)
    swarm.tick(START + 7 * MINUTE, reread={URL: GREEN}.get)
    assert _alerted(swarm) and swarm.retired == []


def _restarted_red(started, restarted=RESTARTED_AT):
    return ledger_events.pull_request(
        {
            "state": "OPEN",
            "timelineItems": {"nodes": [{"createdAt": restarted}] if restarted else []},
            "statusCheckRollup": [
                {"name": "Tests", "conclusion": "FAILURE", "startedAt": started, "completedAt": "1970-01-01T02:55:00Z"}
            ],
            "checkSuites": [
                {"status": "COMPLETED", "conclusion": "FAILURE", "workflowRun": {"databaseId": 1, "createdAt": started}}
            ],
        }
    )


@pytest.mark.parametrize(
    "started,restarted,reopens",
    [
        ("1970-01-01T02:45:00Z", RESTARTED_AT, False),
        ("1970-01-01T02:51:00Z", RESTARTED_AT, True),
        ("1970-01-01T02:50:00Z", RESTARTED_AT, True),
        ("1970-01-01T02:45:00Z", None, True),
    ],
)
def test_only_red_runs_started_after_the_latest_reopen_or_queue_entry_stop_an_owner(
    started: str, restarted: str | None, reopens: bool
) -> None:
    pull = _restarted_red(started, restarted)
    assert pull.red and pull.stale_red == (not reopens)
    swarm = Swarm(pull)
    swarm.tick(START + 20 * MINUTE)
    swarm.tick(START + 40 * MINUTE)
    assert _alerted(swarm) == reopens
    assert swarm.retired == []


def test_a_red_check_without_a_start_time_is_never_stale():
    raw = {
        "state": "OPEN",
        "timelineItems": {"nodes": [None, {"createdAt": RESTARTED_AT}, {"createdAt": "1970-01-01T02:40:00Z"}]},
        "statusCheckRollup": [{"name": "Tests", "conclusion": "FAILURE", "completedAt": "1970-01-01T02:55:00Z"}],
    }
    assert ledger_events.pull_request(raw).stale_red is False
    status = {"context": "sonar", "state": "FAILURE", "createdAt": "1970-01-01T02:45:00Z"}
    assert ledger_events.pull_request({**raw, "statusCheckRollup": [status]}).stale_red is True
    assert ledger_events.pull_request({"state": "OPEN", "statusCheckRollup": [status]}).stale_red is False


def test_a_stale_red_run_beside_fresh_passing_runs_is_stale_and_pending_required_checks_are_read():
    fresh = {"name": "Lint", "conclusion": "SUCCESS", "startedAt": "1970-01-01T02:51:00Z"}
    stale = {"name": "Tests", "conclusion": "FAILURE", "startedAt": "1970-01-01T02:45:00Z"}
    running = {"name": "Build", "conclusion": None, "startedAt": "1970-01-01T02:52:00Z"}
    raw = {"state": "OPEN", "timelineItems": {"nodes": [{"createdAt": RESTARTED_AT}]}}
    pull = ledger_events.pull_request({**raw, "statusCheckRollup": [stale, fresh]})
    assert pull.red and pull.stale_red and not pull.required_pending
    optional = {**running, "isRequired": False}
    assert ledger_events.pull_request({**raw, "statusCheckRollup": [fresh, running]}).required_pending is True
    optional_pull = ledger_events.pull_request({**raw, "statusCheckRollup": [{**fresh, "isRequired": True}, optional]})
    assert optional_pull.checks_pending and not optional_pull.required_pending
    expected = {"context": "deleted workflow", "state": "EXPECTED", "createdAt": "1970-01-01T02:52:00Z"}
    assert ledger_events.pull_request({**raw, "statusCheckRollup": [fresh, expected]}).required_pending is False


def test_only_pending_optional_checks_never_hold_a_dropped_pull_request() -> None:
    swarm = Swarm(QUEUED)
    _idle_owner(swarm)
    swarm.tick(START)
    swarm.pulls[URL] = replace(GREEN, checks_pending=True)
    swarm.tick(START + MINUTE)
    swarm.tick(START + 6 * MINUTE)
    assert _alerted(swarm) and swarm.retired == []


def test_a_push_seen_only_by_the_decision_time_read_restarts_the_red_limit() -> None:
    swarm = Swarm(RED)
    pushed = replace(RED, pushed_at=START + 19 * MINUTE)
    assert swarm.tick(START + 20 * MINUTE, reread={URL: pushed}.get) == []
    assert not _alerted(swarm) and swarm.retired == []
    swarm.tick(START + 34 * MINUTE, reread={URL: pushed}.get)
    assert _alerted(swarm)


def test_the_decision_time_read_keeps_a_working_owner_on_a_conflict() -> None:
    swarm = Swarm(GREEN)
    _idle_owner(swarm)
    swarm.tick(START)
    assert swarm.tick(START + 10 * MINUTE, reread={URL: CONFLICTING}.get) == []
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", state="working", seat="eng-1@sw"))
    assert swarm.tick(START + 16 * MINUTE, reread={URL: CONFLICTING}.get) == []
    assert not _alerted(swarm) and swarm.retired == []


def test_the_pull_request_view_reads_check_starts_and_the_latest_reopen_or_queue_entry():
    assert "CheckRun{databaseId name conclusion startedAt completedAt" in ledger_events.CONTEXT_NODES
    assert (
        "timelineItems(last:1,itemTypes:[REOPENED_EVENT,ADDED_TO_MERGE_QUEUE_EVENT])"
        "{nodes{...on ReopenedEvent{createdAt} ...on AddedToMergeQueueEvent{createdAt}}}"
    ) in ledger_events.PULL_QUERY


@pytest.mark.feature("ledger-events-fresh-reader-batches-rereads")
def test_the_tick_rereads_a_stall_from_github_before_acting():
    import inspect

    from scripts.tick.steps import report

    assert "reread=_reread(get)" in inspect.getsource(report)


def test_a_new_owner_inside_its_limit_costs_no_github_reread():
    swarm = Swarm(RED)
    swarm.tick(START)
    claim = START + 180 * MINUTE
    swarm.store.put_agent(SLUG, AgentRecord(OWNER, "eng", "t1", started_at=claim, seat="eng-1@sw"))
    reads = []
    assert swarm.tick(claim + MINUTE, reread=lambda url: reads.append(url) or RED) == []
    assert reads == []


def _doctor_store() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return store


def test_a_task_the_watched_focus_keeps_from_claims_is_not_ready_and_the_count_matches_autoscale() -> None:
    from scripts.swarm import capacity
    from tests.swarm.test_freeze import record
    from tests.swarm.test_freeze_doctor import DemandRuntime, doctor

    store = _doctor_store()
    ledger, runtime = doctor(store, [record("plans/a", "focus")]), DemandRuntime()
    ready_tasks = stall_watch.ready_lanes(SLUG, store, ledger, ledger.state(SLUG), 1_000)
    assert [task["id"] for task in ready_tasks("eng")] == ["fix"]
    assert ready_tasks("ci") == []
    assert ledger.read.count("watched") == 1
    capacity.apply(SLUG, store.config(SLUG), store, ledger, runtime, 1_000)
    counted = {lane: len(ready_tasks(lane)) for lane in capacity.LANES}
    assert runtime.demand == [counted] == [{"eng": 1, "ci": 0, "plan": 0, "review": 0}]


def test_a_task_a_fresh_placement_refusal_holds_is_ready_again_once_the_refusal_expires() -> None:
    from scripts.hive import placement_waits
    from tests.swarm.test_freeze import record
    from tests.swarm.test_freeze_doctor import doctor

    store = _doctor_store()
    ledger = doctor(store, [record("plans/a", "focus")])
    placement_waits.observe(store, SLUG, "eng", "fix", "no hive for eng has room", 0)
    doc = ledger.state(SLUG)
    assert stall_watch.ready_lanes(SLUG, store, ledger, doc, placement_waits.FRESH_MS - 1)("eng") == []
    expired = stall_watch.ready_lanes(SLUG, store, ledger, doc, placement_waits.FRESH_MS)("eng")
    assert [task["id"] for task in expired] == ["fix"]


def test_a_full_lane_whose_only_open_task_the_watched_focus_holds_raises_no_unclaimed_alert() -> None:
    from tests.swarm.test_freeze import record
    from tests.swarm.test_freeze_doctor import doctor

    swarm = Swarm(RUNNING)
    ledger = doctor(swarm.store, [record("plans/a", "focus")], [{"id": "watch", "phase": "p1"}])
    swarm.store.put_agent(SLUG, AgentRecord("engineer@abc-0002", "eng", "t9", seat="eng-2@sw"))
    decision = {"configured": {"eng": 2, "ci": 1, "plan": 0}, "placeable": {"claude": 1, "codex": 0}}
    swarm.store.redis.set(swarm.store.key(SLUG, "quota-capacity"), json.dumps(decision))
    doc = ledger.state(SLUG)
    ready_tasks = stall_watch.ready_lanes(SLUG, swarm.store, ledger, doc, START)
    swarm.ready = {"eng": ready_tasks("eng"), "ci": ready_tasks("ci"), "review": ready_tasks("review")}
    swarm.tick(START, doc)
    assert swarm.tick(START + 30 * MINUTE, doc) == [] and swarm.inbox() == []


def test_the_tick_reads_stall_readiness_through_the_watched_focus() -> None:
    import inspect

    from scripts.tick.steps import report

    assert 'stall_watch.ready_lanes(slug, store, ledger, get("doc"), cli.now_ms())' in inspect.getsource(report)


@pytest.mark.feature("log-only-gates-removed")
def test_a_stalled_pull_request_only_alerts_and_never_reopens_in_any_stored_mode() -> None:
    from scripts.gates import log

    for gates in ({"stall": "enforce"}, {"stall": "observe"}, {}):
        swarm = Swarm(GREEN)
        swarm.store.update(SLUG, gates=gates)
        swarm.tick(START)
        swarm.tick(START + 10 * MINUTE)
        [item] = swarm.inbox()
        assert item.text == _alert(case="green", minutes=10, wait=20)
        assert swarm.ledger.rows["t1"]["state"] == "pr" and swarm.ledger.rows["t1"]["claimed_by"] == OWNER
        assert swarm.retired == []
        assert log.recent(SLUG) == []
