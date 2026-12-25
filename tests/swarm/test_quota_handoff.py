import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from hooks.context import quota_refresh
from scripts.inbox.store import InboxStore
from scripts.routing.reservation import SlotGate
from scripts.swarm import capacity, quota_handoff, quota_notice, runtime
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from scripts.tick import quota_compute
from tests.swarm.test_tick import FakeLedger, FakeRuntime

LAUNCH = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"}


def _option(argv, flag):
    return argv[argv.index(flag) + 1]


def account(name="spent", harness="claude", five=50, week=90, state="OPEN", sessions=1):
    cap = 0 if state in ("DRAIN", "DRAIN_SOON") else 1 if state == "REDUCE" else 3
    return capacity.Account(harness, name, state, sessions, 100 - five, 100 - week, cap)


@pytest.mark.parametrize(
    "five,week,expected",
    [(94.99, 89.99, ""), (95, 89, "five hour"), (94, 90, "week"), (100, 100, "week")],
)
def test_warning_thresholds(five, week, expected):
    assert quota_handoff.trigger(account(five=five, week=week), quota_handoff.Thresholds()) == expected


def test_warning_thresholds_are_configurable():
    thresholds = quota_handoff.Thresholds.from_env(
        {"AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT": "80", "AGENTIHOOKS_HANDOFF_WARN_5H_PCT": "85"}
    )
    assert thresholds == quota_handoff.Thresholds(80, 85)
    assert quota_handoff.trigger(account(five=84, week=79), thresholds) == ""
    assert quota_handoff.trigger(account(five=85, week=79), thresholds) == "five hour"
    assert quota_handoff.trigger(account(five=84, week=80), thresholds) == "week"


@pytest.mark.parametrize(
    "environ",
    [
        {"AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT": "98"},
        {"AGENTIHOOKS_HANDOFF_WARN_5H_PCT": "99"},
        {"AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT": "0"},
        {"AGENTIHOOKS_HANDOFF_WARN_5H_PCT": "-1"},
        {"AGENTIHOOKS_HANDOFF_WEEK_PCT": "89"},
        {"AGENTIHOOKS_HANDOFF_5H_PCT": "94"},
    ],
)
def test_warning_must_precede_hard_handoff(environ):
    with pytest.raises(
        ValueError, match="^quota warning thresholds must be positive and below the hard handoff thresholds$"
    ):
        quota_handoff.Thresholds.from_env(environ)


def test_a_new_agent_gets_its_own_warning_after_a_reset():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("first", "eng", "e", harness="claude", account="spent"))
    key = storage.key("sw", "quota-capacity")
    storage.redis.set(key, json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to first"]
    storage.redis.set(key, json.dumps({"accounts": [account(week=0).__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == []
    storage.redis.set(key, json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to first"]
    storage.put_agent("sw", AgentRecord("second", "eng", "f", harness="claude", account="spent"))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to second"]
    assert [item.state for item in InboxStore(storage.redis).inbox("first")] == ["cancelled", "pending"]
    assert len(InboxStore(storage.redis).pending_items("second")) == 1


@pytest.mark.feature("quota-warning-rearms-after-refresh")
def test_an_operator_quota_refresh_with_the_same_reset_date_rearms_the_warning():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("same", "eng", "a", harness="claude", account="spent", started_at=1))
    key = storage.key("sw", "quota-capacity")
    reset = 9_000
    crossed = replace(account(week=91), week_resets_at=reset)
    healthy = replace(account(week=10), week_resets_at=reset)
    storage.redis.set(key, json.dumps({"accounts": [crossed.__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    periods_key = storage.key("sw", "quota-warning-periods")
    lives_key = storage.key("sw", "quota-warning-lives")
    assert storage.redis.hget(periods_key, "same:week") == f"1:{reset}"
    assert storage.redis.hget(lives_key, "same") == "1"
    storage.redis.set(key, json.dumps({"accounts": [healthy.__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == []
    assert storage.redis.hget(periods_key, "same:week") is None
    assert storage.redis.hget(lives_key, "same") is None
    storage.redis.set(key, json.dumps({"accounts": [crossed.__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    assert [item.state for item in InboxStore(storage.redis).inbox("same")] == ["cancelled", "pending"]


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_refresh_withdraws_the_early_warning_and_its_health_proof() -> None:
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("same", "eng", "a", harness="claude", account="spent", started_at=1))
    key, inbox = storage.key("sw", "quota-capacity"), InboxStore(storage.redis, session_id="s1")
    warned, lives = storage.key("sw", "quota-warnings"), storage.key("sw", "quota-warning-lives")

    def pass_with(five: int, week: int, state: str = "OPEN") -> list[str]:
        storage.redis.set(key, json.dumps({"accounts": [account(five=five, week=week, state=state).__dict__]}))
        return quota_handoff.warn("sw", storage, {})

    assert pass_with(96, 91)
    item = inbox.pending_items("same")[0]
    assert quota_refresh.order_windows(item.ref) == {"seven_day": (91, 90), "five_hour": (96, 95)}
    pass_with(0, 0, "UNKNOWN")
    pass_with(96, 8)
    assert inbox.get(item.id).state == "pending"
    inbox.deliver(item.id, "same")
    pass_with(1, 8)
    assert (inbox.get(item.id).state, storage.redis.hget(lives, "same")) == ("delivered", "1")
    inbox.confirm(item.id, "same")
    pass_with(1, 8)
    assert inbox.get(item.id).state == "cancelled"
    assert storage.redis.hget(lives, "same") is None and storage.redis.hget(warned, "same") is None


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_warning_on_a_reserved_account_is_about_the_worker_line() -> None:
    held = replace(account(week=31), reserved="reserved master slot")
    levels = quota_handoff.levels(held, quota_handoff.Thresholds(), ["week"])
    assert levels == {"seven_day": (31, 30)}


@pytest.mark.feature("quota-warning-rearms-after-refresh")
def test_an_unknown_reading_between_crossings_clears_no_quota_handoff_mark():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("same", "eng", "a", harness="claude", account="spent", started_at=1))
    key = storage.key("sw", "quota-capacity")
    storage.redis.set(key, json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    storage.redis.set(key, json.dumps({"accounts": [account(state="UNKNOWN").__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == []
    periods_key = storage.key("sw", "quota-warning-periods")
    lives_key = storage.key("sw", "quota-warning-lives")
    assert storage.redis.hget(periods_key, "same:week") == "1:None"
    assert storage.redis.hget(lives_key, "same") == "1"
    storage.redis.set(key, json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == []
    assert len(InboxStore(storage.redis).pending_items("same")) == 1


def test_a_restarted_agent_gets_a_new_warning_for_its_new_life():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    row = AgentRecord("same", "eng", "a", harness="claude", account="spent", started_at=1)
    storage.put_agent("sw", row)
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    assert quota_handoff.warn("sw", storage, {}) == []
    (first,) = InboxStore(storage.redis).pending_items("same")
    assert storage.redis.hget(storage.key("sw", "quota-warnings"), "same") == first.id
    storage.put_agent("sw", replace(row, started_at=2))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    assert quota_handoff.warn("sw", storage, {}) == []
    messages = InboxStore(storage.redis).pending_items("same")
    assert len(messages) == 2
    latest = storage.redis.hget(storage.key("sw", "quota-warnings"), "same")
    assert latest != first.id
    assert latest in {item.id for item in messages}


@pytest.mark.feature("hive-front-door-master-floor")
@pytest.mark.parametrize(
    ("lane", "seat", "five", "week", "warned"),
    [
        ("master", "master", 10, 93, False),
        ("master", "master", 97, 50, False),
        ("master", "", 10, 93, False),
        ("master", "master", 10, 98, True),
        ("master", "master", 100, 50, False),
        ("master", "master-2", 10, 93, True),
        ("eng", "", 10, 93, True),
    ],
)
def test_a_front_door_master_is_warned_only_at_its_master_floor(
    monkeypatch: pytest.MonkeyPatch, lane: str, seat: str, five: int, week: int, warned: bool
) -> None:
    from scripts.inbox.seats import seat_address
    from scripts.routing.reservation import PRIMARY_RESERVE_ENV
    from tests.store_double import StoreDouble

    monkeypatch.setenv(PRIMARY_RESERVE_ENV, "2")
    storage = RedisStore(StoreDouble())
    held = seat_address("sw", seat) if seat else ""
    storage.put_agent("sw", AgentRecord("agent", lane, "task", harness="claude", account="login", seat=held))
    rows = [account("login", five=five, week=week).__dict__]
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": rows}))
    expected = ["early quota handoff warning sent to agent"] if warned else []
    assert quota_handoff.warn("sw", storage, {}) == expected


@pytest.mark.parametrize(
    "window,used,field",
    [("week", {"week": 91}, "week_resets_at"), ("five hour", {"five": 96, "week": 10}, "five_resets_at")],
)
def test_the_warning_names_quota_left_and_reset_and_a_new_reset_rearms_it(window, used, field):
    import time
    from datetime import datetime

    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    harness = "codex" if window == "week" else "claude"
    storage.put_agent("sw", AgentRecord("cx", "eng", "e", harness=harness, account="spent", started_at=1))
    key = storage.key("sw", "quota-capacity")

    def observe(reset, **quota):
        row = replace(account(harness=harness, **quota), **{field: reset})
        storage.redis.set(key, json.dumps({"accounts": [row.__dict__]}))
        return quota_handoff.warn("sw", storage, {})

    first, second = int(time.time()) + 3600, int(time.time()) + 7200
    assert observe(first, **used) == ["early quota handoff warning sent to cx"]
    assert observe(first, **used) == []
    assert observe(second, **used) == ["early quota handoff warning sent to cx"]
    assert observe(second, **used) == []
    texts = [item.text for item in InboxStore(storage.redis).pending_items("cx")]
    left = 100 - max(used.values()) if window == "week" else 4
    assert len(texts) == 2
    for text, reset in zip(texts, (first, second), strict=True):
        assert (
            f"{harness} account spent has used {100 - left}% of its {window} window, {left}% left; it resets " in text
        )
        assert datetime.fromtimestamp(reset).astimezone().strftime("%a %H:%M %Z") in text


def test_each_window_warns_once_per_reset_while_the_other_stays_crossed():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("cx", "eng", "e", harness="claude", account="spent", started_at=1))
    key = storage.key("sw", "quota-capacity")

    def observe(five_reset, five, week):
        row = replace(account(harness="claude", five=five, week=week), week_resets_at=9_000, five_resets_at=five_reset)
        storage.redis.set(key, json.dumps({"accounts": [row.__dict__]}))
        return len(quota_handoff.warn("sw", storage, {}))

    assert [observe(100, 50, 91), observe(100, 96, 91), observe(100, 97, 92)] == [1, 1, 0]
    assert [observe(200, 20, 92), observe(200, 96, 92), observe(200, 96, 93)] == [0, 1, 0]
    items = InboxStore(storage.redis).pending_items("cx")
    assert storage.redis.hget(storage.key("sw", "quota-warnings"), "cx") == items[0].id
    periods = storage.redis.hgetall(storage.key("sw", "quota-warning-periods"))
    assert periods == {"cx:week": "1:9000", "cx:five hour": "1:200"}
    assert [item.text.split(" window,")[0].rsplit(" ", 2)[-2:] for item in items] == [
        ["its", "week"],
        ["five", "hour"],
        ["five", "hour"],
    ]
    storage.put_agent("sw", AgentRecord("both", "eng", "f", harness="claude", account="spent", started_at=2))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to both"]
    assert quota_handoff.warn("sw", storage, {}) == []
    (both,) = InboxStore(storage.redis).pending_items("both")
    assert "has used 93% of its week window, 7% left; it resets " in both.text
    assert ". It has used 96% of its five hour window, 4% left; it resets " in both.text
    assert both.text.count("Submit it with") == 1
    assert storage.redis.hget(storage.key("sw", "quota-warning-lives"), "both") == "2"


def test_an_old_warning_does_not_suppress_a_new_lifes_quota_notice():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    row = AgentRecord("same", "eng", "a", harness="claude", account="spent", state="working", started_at=1)
    storage.put_agent("sw", row)
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to same"]
    assert quota_notice.apply("sw", storage, {"accounts": [account().__dict__]}) == []
    storage.put_agent("sw", replace(row, started_at=2))
    observation = account(five=85, week=50).__dict__
    assert quota_notice.apply("sw", storage, {"accounts": [observation]}) == ["sent same the quota hurry"]


@pytest.mark.parametrize(
    "five_left,week_left,expected",
    [(None, 10, "week"), (5, None, "five hour"), (None, None, ""), (None, 50, ""), (50, None, "")],
)
def test_unknown_quota_does_not_hide_an_observed_warning_window(five_left, week_left, expected):
    row = replace(account(), five_left=five_left, week_left=week_left)
    assert quota_handoff.trigger(row, quota_handoff.Thresholds()) == expected


def test_tick_warns_once_per_agent_without_retiring_it(monkeypatch):
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0, state="running", code="a1b2c3")
    storage.create(config)
    agent = AgentRecord("engineer@a1b2c3-0001", "eng", "e", harness="claude", account="spent", state="working")
    storage.put_agent("sw", agent)
    storage.claim("sw", "e", agent.name, 60_000)
    ledger = FakeLedger([{"id": "e", "state": "claimed", "claimed_by": agent.name}])
    ledger.comment = lambda *args, **kwargs: None
    rt = FakeRuntime()
    rt.live.add(agent.name)
    rt.quota_capacity = lambda cfg, agents, now, demand, requirements: capacity.calculate(
        cfg, [account()], agents, demand, requirements
    )
    tick("sw", storage, ledger, rt, 1000)
    tick("sw", storage, ledger, rt, 2000)
    messages = InboxStore(storage.redis).pending_items(agent.name)
    assert len(messages) == 1
    assert messages[0].text == (
        "QUOTA HANDOFF WARNING: claude account spent has used 90% of its week window, 10% left; "
        "its reset time is unknown. "
        "Finish your current step and write your Handoff v2 with the handoff skill while quota remains. "
        "Submit it with agentihooks swarm sw handoff DOC --reason quota, then stop. "
        "The tick keeps your seat and task and routes the successor to an account with room. "
        "This warning does not block tools or terminate your running agent."
    )
    assert "Finish your current step" in messages[0].text
    assert "Handoff v2" in messages[0].text
    assert "--reason quota" in messages[0].text
    assert not rt.killed
    assert not rt.nudged
    assert storage.agents("sw")[0].name == agent.name


def test_warning_matches_account_and_harness_and_skips_finished_agents():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    for name, harness, state in [("healthy", "claude", "working"), ("finished", "codex", "finished")]:
        storage.put_agent("sw", AgentRecord(name, "eng", "e", harness=harness, account="spent", state=state))
    storage.redis.set(
        storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account(harness="codex").__dict__]})
    )
    assert quota_handoff.warn("sw", storage, {}) == []
    assert not InboxStore(storage.redis).pending_items("healthy")
    assert not InboxStore(storage.redis).pending_items("finished")


def test_a_finished_agent_on_the_warned_account_does_not_receive_a_directive():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("finished", "eng", "a", harness="claude", account="spent", state="finished"))
    storage.put_agent("sw", AgentRecord("running", "eng", "b", harness="claude", account="spent", state="working"))
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to running"]
    assert InboxStore(storage.redis).pending_items("finished") == []
    assert len(InboxStore(storage.redis).pending_items("running")) == 1


def test_warning_ignores_unknown_state_and_handles_empty_observations():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("first", "eng", "a", harness="claude", account="unobserved"))
    assert quota_handoff.warn("sw", storage, {}) == []
    storage.redis.set(
        storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account(state="UNKNOWN").__dict__]})
    )
    assert quota_handoff.trigger(account(state="UNKNOWN"), quota_handoff.Thresholds()) == ""
    assert quota_handoff.warn("sw", storage, {}) == []
    storage.put_agent("sw", AgentRecord("second", "eng", "b", harness="claude", account="spent"))
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [account().__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to second"]
    (item,) = InboxStore(storage.redis).pending_items("second")
    assert item.sender == "swarm"


def test_required_claude_successor_uses_an_eligible_account():
    row = account("healthy", five=10, week=20)
    assert quota_handoff.successor([row], ("claude",), quota_handoff.Thresholds()) == row


def test_an_eligible_weekly_only_codex_account_can_receive_the_successor():
    row = replace(account("default", "codex", week=20), five_left=None)
    assert quota_handoff.successor([row], ("claude", "codex"), quota_handoff.Thresholds()) == row
    assert (
        quota_handoff.successor([replace(row, week_left=None)], ("claude", "codex"), quota_handoff.Thresholds()) is None
    )
    assert (
        quota_handoff.successor([replace(row, state="UNKNOWN")], ("claude", "codex"), quota_handoff.Thresholds())
        is None
    )


def test_quota_transfer_obeys_its_allocation_without_a_task_pin(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = [account("cc", five=0, week=0), account("cx", "codex", five=10, week=20)]
    rt._quota_allocations = {"eng": {"claude": 0, "codex": 1}}
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    saved = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"}
    assert rt._quota_transfer(saved, "engineer", {}, "eng", "") == {
        **saved,
        "harness": "codex",
        "model": "",
        "account": "cx",
    }


def test_quota_transfer_excludes_the_original_account_even_if_it_has_quota(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = [account("old", five=0, week=0), account("fresh", five=10, week=20)]
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    saved = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"}
    assert rt._quota_transfer(saved, "engineer", {}, "eng", "") == {**saved, "account": "fresh"}


def test_saved_harness_selection_keeps_its_routing_environment(tmp_path, monkeypatch):
    environ = {"AGENTIHOOKS_AGENT_PRIORITY": "codex,claude"}
    seen = []
    rt = runtime.HerdrRuntime(
        home=tmp_path, choose=lambda agent, env: seen.append((agent, env)) or (agent, "requested")
    )
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    assert rt._saved_choice({"harness": "claude"}, "engineer", False, environ) == ("claude", "requested")
    assert seen == [("claude", environ)]
    assert rt._saved_choice({"harness": "codex"}, "engineer", True, environ) == ("codex", "quota handoff")
    assert seen == [("claude", environ)]


def test_handoff_spawn_keeps_the_router_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_PRIORITY", "codex,claude")
    seen = []
    rt = runtime.HerdrRuntime(
        home=tmp_path,
        choose=lambda harness, environ: seen.append(environ["AGENTIHOOKS_AGENT_PRIORITY"]) or (harness, "requested"),
    )
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(rt, "_launch", lambda *args, **kwargs: runtime.Placed("pane", "claude", "old"))
    saved = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"}
    task = {
        "id": "e",
        "title": "Continue",
        "handoff": "Saved",
        "handoff_envelope": {"reason": "recycle", "launch": saved},
    }
    rt.spawn(SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3"), "eng", "engineer@a1b2c3-0002", task)
    assert seen == ["codex,claude"]


@pytest.mark.parametrize("state", ["DRAIN", "DRAIN_SOON", "REDUCE"])
def test_successor_uses_most_routing_left_and_skips_unplaceable_accounts(state):
    rows = [
        account("old", week=91),
        account("blocked", five=0, week=0, state=state, sessions=3),
        account("middle", five=30, week=40),
        account("best", five=10, week=20),
        account("cx", "codex", five=0, week=0),
    ]
    assert quota_handoff.successor(rows, ("claude", "codex"), quota_handoff.Thresholds()).name == "best"


def test_successor_falls_back_to_codex_and_respects_profile_and_floor():
    rows = [account("cc", state="DRAIN"), account("cx", "codex", five=10, week=20)]
    assert quota_handoff.successor(rows, ("claude", "codex"), quota_handoff.Thresholds()) == rows[1]
    assert quota_handoff.successor(rows, ("claude",), quota_handoff.Thresholds()) is None
    assert quota_handoff.successor([replace(rows[1], cap=0)], ("claude", "codex"), quota_handoff.Thresholds()) is None


@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "master"])
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("custom_reader", [False, True])
def test_quota_transfer_routes_to_best_account_and_preserves_profile(
    tmp_path, monkeypatch, target, lane, cached, custom_reader
):
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rows = [account("old", state="DRAIN"), account("best", target, five=10, week=20)]
    reads = []

    def read(environ, now, *, refresh):
        assert environ == dict(os.environ)
        assert now == 123.0
        assert refresh is False
        reads.append(True)
        return rows

    monkeypatch.setattr(runtime.time, "time", lambda: 123.0)
    monkeypatch.setattr(rt, "quota_accounts", read if custom_reader else None)
    monkeypatch.setattr(capacity, "accounts", read)
    if cached:
        rt._quota_accounts = rows
    rt._quota_cap, rt._quota_floor, rt._quota_share = 3, 5, 0
    seen = []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", target, "best"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3", lanes={lane: {"model": "opus"}})
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {
            "reason": "quota",
            "launch": {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"},
        },
        **({"seat": "master-2@sw"} if lane == "master" else {}),
    }
    placed = rt.spawn(config, lane, "engineer@a1b2c3-0002", task)
    assert placed.harness == target
    assert reads == ([] if cached else [True])
    assert seen[0][seen[0].index("--route") + 1] == "best"
    assert seen[0][seen[0].index("--profile") + 1] == "engineer"
    assert seen[0][seen[0].index("--agent") + 1] == target
    if target == "codex":
        assert "opus" not in seen[0]


def _no_binary(argv: list[str], **kwargs: Any) -> NoReturn:
    raise FileNotFoundError(argv[0])


@pytest.mark.parametrize("lane", ["eng", "master"])
def test_a_fresh_quota_handoff_without_accounts_is_refused(tmp_path, monkeypatch, lane):
    rt = runtime.HerdrRuntime(home=tmp_path, run=_no_binary)
    monkeypatch.setattr(capacity, "accounts", lambda *_args, **_kwargs: [])
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "quota", "launch": LAUNCH},
        **({"seat": "master-2@sw"} if lane == "master" else {}),
    }
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3")
    with pytest.raises(runtime.SpawnError, match="no accounts were observed") as caught:
        rt.spawn(config, lane, "engineer@a1b2c3-0002", task)
    assert caught.value.status == "unavailable"


@pytest.mark.parametrize(
    "target,flags", [("codex", ["-c", 'model_reasoning_effort="xhigh"']), ("claude", ["--effort", "xhigh"])]
)
def test_a_quota_transfer_continues_its_saved_effort_at_the_equal_rank(tmp_path, monkeypatch, target, flags):
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rt._quota_accounts = [account("old", state="DRAIN"), account("best", target, five=10, week=20)]
    seen = []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", target, "best"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3", effort_max="xhigh")
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "quota", "launch": {**LAUNCH, "effort": "xhigh"}},
    }
    rt.spawn(config, "eng", "engineer@a1b2c3-0002", task)
    model = seen[0][seen[0].index("--") + 1 :]
    assert model[model.index(flags[0]) : model.index(flags[0]) + 2] == flags


def test_a_master_quota_transfer_to_codex_starts_its_saved_effort_inside_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rt._quota_accounts = [account("old", state="DRAIN"), account("best", "codex", five=10, week=20)]
    seen = []
    monkeypatch.setattr(rt, "_master_account_spent", lambda: True)
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", "codex", "best"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3", effort_max="high")
    task = {
        "id": "master",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "quota", "launch": {**LAUNCH, "effort": "max"}},
    }
    rt.spawn(config, "master", "master@a1b2c3-0002", task)
    assert 'model_reasoning_effort="xhigh"' in seen[0][seen[0].index("--") + 1 :]


def test_a_lane_quota_transfer_to_codex_above_the_range_is_lowered(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rt._quota_accounts = [account("old", state="DRAIN"), account("best", "codex", five=10, week=20)]
    seen = []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", "codex", "best"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3", effort_max="high")
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "quota", "launch": {**LAUNCH, "effort": "max"}},
    }
    rt.spawn(config, "eng", "engineer@a1b2c3-0002", task)
    assert 'model_reasoning_effort="high"' in seen[0][seen[0].index("--") + 1 :]


@pytest.mark.parametrize("same_lane,pinned", [(False, False), (False, True), (True, True)])
def test_quota_successor_uses_its_lane_reservation(tmp_path, monkeypatch, same_lane, pinned):
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rt._quota_accounts = [account("cc", five=0, week=0), account("cx", "codex", five=10, week=20)]
    rt._quota_cap, rt._quota_floor, rt._quota_share = 3, 5, 30
    rt._quota_allocations = {
        "eng": {"claude": int(same_lane), "codex": 1},
        "ci": {"claude": int(not same_lane), "codex": 0},
    }
    rt._quota_tasks = {"e": "codex", "required": "claude"} if pinned else {}
    seen = []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", "codex", "cx"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=1, code="a1b2c3")
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {
            "reason": "quota",
            "launch": {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"},
        },
    }
    placed = rt.spawn(config, "eng", "engineer@a1b2c3-0002", task)
    assert placed.harness == "codex"
    assert _option(seen[0], "--agent") == "codex"
    assert rt._quota_allocations == {
        "eng": {"claude": int(same_lane), "codex": 0},
        "ci": {"claude": int(not same_lane), "codex": 0},
    }


CODEX_HANDING_OFF = {"profile": "engineer", "harness": "codex", "account": "default", "model": "gpt", "effort": "high"}


def _codex_handing_off_rows(claude_week_used=20):
    return [
        capacity.Account("claude", "cc", "OPEN", 2, 90, 100 - claude_week_used, 6),
        capacity.Account("codex", "default", "OPEN", 0, None, 9, 6),
    ]


def _quota_decision(tmp_path, monkeypatch, rows, launch, tasks, lanes=None):
    monkeypatch.setattr(capacity, "accounts", lambda environ, now, refresh=True: list(rows))
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    rt = runtime.HerdrRuntime(home=tmp_path)
    config = SwarmConfig("sw", str(tmp_path), max_eng=len(tasks), max_ci=0, max_plan=0, lanes=lanes or {})
    envelope = {"reason": "quota", "launch": launch}
    ready = {"eng": [{"id": task, "handoff_envelope": envelope} for task in tasks], "ci": [], "plan": []}
    requirements = rt.quota_requirements(config, ready)
    return rt.quota_capacity(
        config, [AgentRecord("master", "master", "master")], 100, {"eng": len(tasks), "ci": 0, "plan": 0}, requirements
    )


@pytest.mark.parametrize("claude_week_used,expected", [(20, {"q": "claude"}), (95, {})])
def test_quota_capacity_places_a_quota_handoff_only_on_a_harness_with_an_eligible_successor(
    tmp_path, monkeypatch, claude_week_used, expected
):
    rows = _codex_handing_off_rows(claude_week_used)
    decision = _quota_decision(tmp_path, monkeypatch, rows, CODEX_HANDING_OFF, ["q"])
    assert decision["tasks"] == expected


def test_quota_capacity_names_why_a_quota_handoff_waits(tmp_path, monkeypatch):
    decision = _quota_decision(tmp_path, monkeypatch, _codex_handing_off_rows(95), CODEX_HANDING_OFF, ["q"])
    assert decision["reason"].endswith(
        "; quota handoff q waits: no claude or codex account can take the quota handoff from codex account default: "
        "claude cc is at its week quota warning; codex default is the account handing off"
    )


def test_quota_capacity_reserves_each_quota_handoff_on_an_eligible_account(tmp_path, monkeypatch):
    rows = [
        capacity.Account("claude", "warn", "OPEN", 0, 90, 8, 6),
        capacity.Account("claude", "ok", "OPEN", 5, 90, 80, 6),
    ]
    launch = {**CODEX_HANDING_OFF, "harness": "claude", "account": "gone"}
    decision = _quota_decision(tmp_path, monkeypatch, rows, launch, ["q1", "q2"], {"eng": {"agent": "claude"}})
    assert decision["tasks"] == {"q1": "claude"}
    assert decision["placements"]["eng"] == [{"index": 0, "harness": "claude", "account": "ok"}]


def test_quota_transfer_prefers_its_planned_harness_but_falls_back_to_an_eligible_one(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = _codex_handing_off_rows()
    rt._quota_allocations = {"eng": {"claude": 1, "codex": 1}}
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    assert rt._quota_transfer(CODEX_HANDING_OFF, "engineer", {}, "eng", "", ("codex", "default")) == {
        **CODEX_HANDING_OFF,
        "harness": "claude",
        "account": "cc",
        "model": "",
    }


def test_quota_transfer_takes_the_account_capacity_reserved(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = [*_codex_handing_off_rows(), capacity.Account("claude", "reserved", "OPEN", 5, 50, 50, 6)]
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    chosen = rt._quota_transfer(CODEX_HANDING_OFF, "engineer", {}, "eng", "", ("claude", "reserved"))
    assert (chosen["harness"], chosen["account"]) == ("claude", "reserved")


def test_quota_transfer_refusal_names_the_predecessor_and_why_each_account_was_excluded(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = [*_codex_handing_off_rows(95), capacity.Account("claude", "full", "OPEN", 6, 90, 90, 6)]
    rt._quota_allocations = {"eng": {"claude": 1, "codex": 1}}
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    with pytest.raises(runtime.SpawnError) as refused:
        rt._quota_transfer(CODEX_HANDING_OFF, "engineer", {}, "eng", "", ("codex", "default"))
    assert str(refused.value) == (
        "no claude or codex account can take the quota handoff from codex account default: "
        "claude cc is at its week quota warning; codex default is the account handing off; "
        "claude full has no free seats"
    )


@pytest.mark.parametrize("state,five,week", [("UNKNOWN", 90, 90), ("OPEN", None, None)])
def test_an_account_without_a_quota_reading_is_excluded_by_name(state, five, week):
    row = capacity.Account("claude", "blind", state, 0, five, week, 6)
    assert quota_handoff.exclusion(row, quota_handoff.Thresholds()) == "has no quota reading"


def test_a_refusal_with_no_observed_accounts_says_so():
    assert quota_handoff.refusal(("codex", "default"), ("claude",), [], str) == (
        "no claude account can take the quota handoff from codex account default: no accounts were observed"
    )


@pytest.mark.feature("master-quota-login-guidance")
@pytest.mark.parametrize("lane", ["master", "eng", "ci", "plan"])
@pytest.mark.parametrize("observed", [False, True])
def test_quota_handoff_refusal_adds_login_guidance_only_for_a_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, observed: bool
) -> None:
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "old"))
    rt._quota_accounts = [account("old")] if observed else []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    detail = "claude old is the account handing off" if observed else "no accounts were observed"
    expected = f"no claude account can take the quota handoff from claude account old: {detail}"
    if lane == "master":
        expected += "; ask through the inbox for a master login slot added with agentihooks claude login --master"
    with pytest.raises(runtime.SpawnError) as caught:
        rt._quota_transfer(LAUNCH, "engineer", {}, lane, "claude")
    assert str(caught.value) == expected
    rt._quota_handoffs = {(lane, 0): ("claude", "old")}
    rt._quota_ready_ids = {lane: ["task"]}
    rt._quota_held = {}
    assert rt._quota_successor_accounts({lane: [("claude",)]}) == {lane: {0: set()}}
    assert rt._quota_held == {"task": expected}


def test_a_relaunch_without_a_quota_handoff_keeps_its_own_account(tmp_path, monkeypatch):
    rows = [capacity.Account("codex", "default", "OPEN", 0, 90, 90, 6)]
    monkeypatch.setattr(capacity, "accounts", lambda environ, now, refresh=True: list(rows))
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    rt = runtime.HerdrRuntime(home=tmp_path)
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, max_plan=0, lanes={})
    ready = {"eng": [{"id": "r", "launch_assignment": CODEX_HANDING_OFF}], "ci": [], "plan": []}
    requirements = rt.quota_requirements(config, ready)
    decision = rt.quota_capacity(config, [], 100, {"eng": 1, "ci": 0, "plan": 0}, requirements)
    assert decision["tasks"] == {"r": "codex"}


@pytest.mark.parametrize("codex_sessions,expected", [(6, "claude"), (0, "codex")])
@pytest.mark.parametrize("lane", ["eng", "plan"])
def test_an_exit_handoff_prefers_codex_but_uses_a_free_claude_seat(
    tmp_path, monkeypatch, codex_sessions, expected, lane
):
    rows = [
        capacity.Account("codex", "default", "OPEN", codex_sessions, 90, 90, 6),
        capacity.Account("claude", "cc", "OPEN", 0, 90, 90, 6),
        capacity.Account("claude", "default", "OPEN", 5, 90, 90, 6),
    ]
    monkeypatch.setattr(capacity, "accounts", lambda environ, now, refresh=True: list(rows))
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    seen = []
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda requested, environ: (requested, "requested"))
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", expected, "cc"),
    )
    config = SwarmConfig(
        "sw", str(tmp_path), max_eng=int(lane == "eng"), max_ci=0, max_plan=int(lane == "plan"), code="a1b2c3"
    )
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "exit", "launch": CODEX_HANDING_OFF},
    }
    ready = {name: [task] if name == lane else [] for name in ("eng", "ci", "plan")}
    requirements = rt.quota_requirements(config, ready)
    demand = {name: int(name == lane) for name in ready}
    decision = rt.quota_capacity(config, [], 100, demand, requirements)
    assert decision["tasks"] == {"e": expected}
    rt.spawn(config, lane, "engineer@a1b2c3-0002", task)
    argv = seen[0]
    assert argv[argv.index("--agent") + 1] == expected
    assert argv[argv.index("--route") + 1] == ("cc" if expected == "claude" else "default")
    assert argv[argv.index("--profile") + 1] == "engineer"
    if expected == "claude":
        assert argv[argv.index("--model") + 1] == "opus"
        assert argv[argv.index("--effort") + 1] == "high"
    else:
        assert argv[argv.index("-m") + 1] == "gpt"


def test_a_claude_only_profile_hands_off_to_claude(tmp_path, monkeypatch):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_accounts = [account("cc", five=50, week=50), account("cx", "codex", five=90, week=90)]
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: True)
    chosen = rt._quota_transfer(CODEX_HANDING_OFF, "engineer", {}, "eng", "")
    assert (chosen["harness"], chosen["account"]) == ("claude", "cc")


def test_the_planned_slot_carries_the_reserved_account(tmp_path):
    rt = runtime.HerdrRuntime(home=tmp_path)
    rt._quota_tasks, rt._quota_task_accounts = {"q": "claude"}, {"q": "reserved"}
    assert rt._planned_slot("q") == ("claude", "reserved")
    assert rt._planned_slot("other") is None


def test_a_lane_pinned_to_claude_keeps_a_quota_handoff_off_codex(tmp_path):
    saved = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"}
    rt = HerdrRuntime(
        home=tmp_path,
        run=lambda *args, **kwargs: pytest.fail("must not launch outside the lane harness"),
        choose=lambda requested, environ: (requested, "requested"),
    )
    rt._quota_accounts = [account("old", five=5, week=90), account("cx", "codex", five=90, week=90)]
    config = SimpleNamespace(
        slug="sw",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"eng": {"agent": "claude"}},
        autonomy="delegate",
    )
    task = {"id": "t1", "title": "x", "handoff": "h", "handoff_envelope": {"reason": "quota", "launch": saved}}
    with pytest.raises(runtime.SpawnError) as refused:
        rt.spawn(config, "eng", "engineer@a1b2c3-0001", task)
    assert str(refused.value) == (
        "no claude account can take the quota handoff from claude account old: "
        "claude old is the account handing off; codex cx is not a claude account"
    )


@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("five,week", [(None, None), (0, 0), (5, 10)])
def test_api_quota_rows_never_trigger_a_subscription_warning(harness, five, week):
    row = capacity.Account(harness, "api", "OPEN", 1, five, week, 3, kind="api")
    assert quota_handoff.trigger(row, quota_handoff.Thresholds()) == ""


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_api_agents_receive_no_subscription_warning(harness):
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    agent = AgentRecord("api-worker", "eng", "e", harness=harness, account="api", state="working")
    storage.put_agent("sw", agent)
    row = capacity.Account(harness, "api", "OPEN", 1, 0, 0, 3, kind="api")
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [row.__dict__]}))
    assert quota_handoff.warn("sw", storage, {}) == []
    assert not InboxStore(storage.redis).pending_items(agent.name)
    assert storage.redis.hgetall(storage.key("sw", "quota-warning-lives")) == {}


@pytest.mark.parametrize(
    "harness,harnesses", [("claude", ("claude",)), ("claude", ("claude", "codex")), ("codex", ("claude", "codex"))]
)
@pytest.mark.parametrize("sessions,cap,eligible", [(0, 1, True), (1, 1, False), (0, 0, False), (999, 1000, True)])
def test_api_successors_use_capacity_without_subscription_readings(harness, harnesses, sessions, cap, eligible):
    row = capacity.Account(harness, "api", "OPEN", sessions, None, None, cap, kind="api")
    assert quota_handoff.successor([row], harnesses, quota_handoff.Thresholds()) == (row if eligible else None)
    assert quota_handoff.exclusion(row, quota_handoff.Thresholds()) == ("" if eligible else "has no free seats")


def test_api_successors_preserve_harness_and_predecessor_restrictions():
    api = capacity.Account("codex", "api", "OPEN", 0, None, None, 1, kind="api")
    assert quota_handoff.successor([api], ("claude",), quota_handoff.Thresholds()) is None
    assert quota_handoff.exclusion(api, quota_handoff.Thresholds(), ("codex", "api")) == "is the account handing off"
    pool = account("token", harness="codex", five=0, week=0, sessions=0)
    assert quota_handoff.successor([api, pool], ("claude", "codex"), quota_handoff.Thresholds()) == api


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_swarm_quota_transfer_routes_to_api_with_no_window_readings(tmp_path, monkeypatch, target):
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    rt._quota_accounts = [
        account("old", state="DRAIN"),
        capacity.Account(target, "api", "OPEN", 0, None, None, 3, kind="api"),
    ]
    rt._quota_cap, rt._quota_floor, rt._quota_share = 3, 5, 0
    seen = []
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", target, "api"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3")
    task = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {
            "reason": "quota",
            "launch": {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "old"},
        },
    }
    placed = rt.spawn(config, "eng", "engineer@a1b2c3-0002", task)
    assert (placed.harness, placed.account) == (target, "api")
    assert _option(seen[0], "--route") == "api"
    assert _option(seen[0], "--agent") == target
    assert _option(seen[0], "--profile") == "engineer"


def test_api_successor_ties_use_the_existing_account_name_order():
    api = capacity.Account("claude", "api", "OPEN", 0, None, None, 1, kind="api")
    token = account("aaa", five=0, week=0, sessions=0)
    assert quota_handoff.successor([api, token], ("claude",), quota_handoff.Thresholds()) == token


CEILING_REASON = "reserved for 1 live master: workers stop at 70% of the week"


def test_handoff_trigger_fires_at_the_ceiling():
    reserved = replace(account("main", five=10, week=70), reserved=CEILING_REASON)
    thresholds = quota_handoff.Thresholds()
    assert quota_handoff.trigger(reserved, thresholds) == "week"
    assert quota_handoff.trigger(account("main", five=10, week=70), thresholds) == ""
    assert quota_handoff.windows(replace(reserved, week_left=None), thresholds) == []


def test_warn_spares_the_master_lane_on_a_reserved_account():
    from tests.store_double import StoreDouble

    storage = RedisStore(StoreDouble())
    storage.put_agent("sw", AgentRecord("master@x", "master", "m", harness="claude", account="main"))
    storage.put_agent("sw", AgentRecord("worker", "eng", "w", harness="claude", account="main"))
    reserved = replace(account("main", five=10, week=70), reserved=CEILING_REASON)
    storage.redis.set(storage.key("sw", "quota-capacity"), json.dumps({"accounts": [capacity.record(reserved)]}))
    assert quota_handoff.warn("sw", storage, {}) == ["early quota handoff warning sent to worker"]


class Passes:
    """Tick passes over one worker on ``main`` at the worker line of its week."""

    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.store = RedisStore(StoreDouble())
        self.store.put_agent("sw", AgentRecord("worker", "eng", "w", harness="claude", account="main", started_at=1))

    def run(self, now_s: int, answered: bool, accounts: frozenset[str], week: int = 70) -> list[str]:
        gate = SlotGate("claude", accounts, answered=answered)
        rows = capacity.reserve([account("main", five=10, week=week)], gate)
        stored = json.dumps({"accounts": [capacity.record(row) for row in rows]})
        self.store.redis.set(self.store.key("sw", "quota-capacity"), stored)
        return quota_handoff.warn("sw", self.store, {}, now_s * 1000)

    def mail(self) -> list[str]:
        return [item.state for item in InboxStore(self.store.redis).inbox("worker")]


HELD, FREE = frozenset({"main"}), frozenset[str]()
SENT = ["early quota handoff warning sent to worker"]


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_a_failed_look_up_warns_a_worker_only_after_two_minutes() -> None:
    passes = Passes()
    assert passes.run(1_000, False, HELD) == []
    assert passes.run(1_060, False, HELD) == []
    assert passes.mail() == []
    assert passes.run(1_120, False, HELD) == SENT


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_an_answer_between_failures_starts_the_two_minutes_again() -> None:
    passes = Passes()
    assert passes.run(1_000, False, HELD) == []
    assert passes.run(1_060, True, FREE) == []
    assert passes.run(1_120, False, HELD) == []
    assert passes.run(1_240, False, HELD) == SENT


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_a_failed_look_up_withdraws_no_true_warning_and_repeats_none() -> None:
    passes = Passes()
    assert passes.run(1_000, True, HELD) == SENT
    assert passes.run(1_060, False, HELD) == []
    assert passes.mail() == ["pending"]
    assert passes.run(1_120, True, HELD) == []
    assert passes.mail() == ["pending"]


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_a_spent_week_warns_through_a_failed_look_up() -> None:
    assert Passes().run(1_000, False, HELD, week=90) == SENT


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_a_clock_set_back_does_not_hold_the_warning_longer() -> None:
    passes = Passes()
    assert passes.run(1_000, False, HELD) == []
    assert passes.run(400, False, HELD) == SENT


@pytest.mark.feature("tick-warns-no-worker-on-one-failed-look-up")
def test_a_stored_row_names_a_failed_look_up_only_while_it_is_held() -> None:
    silent = SlotGate("claude", HELD, answered=False)
    held, free = capacity.reserve([account("main", week=70), account("spare", week=70)], silent)
    assert capacity.record(held)["unanswered"] is True
    assert "unanswered" not in capacity.record(free)
    (known,) = capacity.reserve([account("main", week=70)], SlotGate("claude", HELD))
    assert "unanswered" not in capacity.record(known)
    assert not capacity.unreserved([held])[0].unanswered


@pytest.mark.parametrize("five", [None, 0.0, 100.0])
@pytest.mark.parametrize("week,expected", [(73.0, []), (10.0, ["week"])])
def test_codex_handoff_windows_use_only_the_week(five, week, expected):
    row = capacity.Account("codex", "a", "OPEN", 0, five, week, 6)
    assert quota_handoff.windows(row, quota_handoff.Thresholds()) == expected


def test_codex_successor_prefers_week_remaining_and_requires_a_week():
    thresholds = quota_handoff.Thresholds()
    better = capacity.Account("codex", "a", "OPEN", 0, 0.0, 73.0, 6)
    lesser = capacity.Account("codex", "b", "OPEN", 0, 80.0, 50.0, 6)
    missing = capacity.Account("codex", "c", "OPEN", 0, 90.0, None, 6)
    assert quota_handoff.exclusion(missing, thresholds) == "has no quota reading"
    assert quota_handoff.successor([lesser, better, missing], ("codex",), thresholds) == better


def _spoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[list[capacity.Account]]
) -> tuple[runtime.HerdrRuntime, SwarmConfig, list[list[str]], list[bool]]:
    rt = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "priority"))
    seen: list[list[str]] = []
    reads: list[bool] = []

    def read(environ: dict[str, str], now: float, *, refresh: bool) -> list[capacity.Account]:
        reads.append(refresh)
        return list(rows[-1])

    monkeypatch.setattr(capacity, "accounts", read)
    monkeypatch.setattr(quota_compute, "compute", lambda *_args, **_kwargs: {"allocation": {}, "placements": {}})
    monkeypatch.setattr(runtime.plugins, "claude_only", lambda _: False)
    monkeypatch.setattr(
        rt,
        "_launch",
        lambda cfg, lane, task, name, argv, **kw: seen.append(argv) or runtime.Placed("pane", "claude", "best"),
    )
    config = SwarmConfig("sw", str(tmp_path), max_eng=1, max_ci=0, code="a1b2c3", scaling="manual")
    return rt, config, seen, reads


def _stale_spoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[runtime.HerdrRuntime, SwarmConfig, list[list[str]]]:
    rows = [[account("old", state="DRAIN"), account("best", five=10, week=20, sessions=2)]]
    rt, config, seen, _reads = _spoke(tmp_path, monkeypatch, rows)
    handoff = {
        "id": "e",
        "title": "Continue task",
        "handoff": "Saved Handoff v2",
        "handoff_envelope": {"reason": "quota", "launch": LAUNCH},
    }
    rt.spawn(config, "eng", "engineer@a1b2c3-0002", handoff)
    assert [(row.name, row.sessions) for row in rt._quota_accounts] == [("old", 1), ("best", 3)]
    rows.append([account("old", state="DRAIN"), account("best", five=10, week=20, sessions=0)])
    return rt, config, seen


@pytest.mark.feature("hive-spoke-spawn-fresh-quota-rows")
def test_a_spawn_keeps_the_quota_rows_its_tick_pass_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [[account("best", five=10, week=20, sessions=0)]]
    rt, config, seen, reads = _spoke(tmp_path, monkeypatch, rows)
    rt.quota_capacity(config, [], 5.0, {"eng": 2})
    rows.append([account("best", five=10, week=20, sessions=3)])
    rt.spawn(config, "eng", "engineer@a1b2c3-0002", {"id": "t1", "title": "x"})
    rt.spawn(config, "eng", "engineer@a1b2c3-0003", {"id": "t2", "title": "x"})
    assert reads == [False]
    assert [_option(argv, "--route") for argv in seen] == ["best", "best"]
    assert [(row.name, row.sessions) for row in rt._quota_accounts] == [("best", 2)]


@pytest.mark.feature("hive-spoke-spawn-fresh-quota-rows")
def test_a_spoke_spawn_reads_fresh_quota_rows_after_its_first_quota_handoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, config, seen = _stale_spoke(tmp_path, monkeypatch)
    placed = rt.spawn(config, "eng", "engineer@a1b2c3-0003", {"id": "t1", "title": "x"})
    assert placed.harness == "claude"
    assert _option(seen[-1], "--route") == "best"


@pytest.mark.feature("hive-spoke-spawn-fresh-quota-rows")
def test_a_spoke_spawn_still_counts_the_session_it_placed_on_fresh_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, config, _seen = _stale_spoke(tmp_path, monkeypatch)
    rt.spawn(config, "eng", "engineer@a1b2c3-0003", {"id": "t1", "title": "x"})
    assert [(row.name, row.sessions) for row in rt._quota_accounts] == [("old", 1), ("best", 1)]
