import json
from dataclasses import replace
from typing import Any

import pytest

from hooks.context import quota_refresh
from scripts.inbox.store import InboxStore
from scripts.swarm import quota_notice
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

HURRY = "Your account has fifteen percent or less quota left. Finish the current step and push."


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    result = RedisStore(StoreDouble())
    result.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1, code="a1b2c3"))
    return result


def agent(store, **fields):
    row = AgentRecord("engineer@a1b2c3-0001", "eng", "t1", harness="claude", account="a", started_at=100)
    row = replace(row, **fields)
    store.put_agent("sw", row)
    return row


def decision(five: float | None = 90, week: float | None = 90, **fields: Any) -> dict[str, Any]:
    return {
        "accounts": [
            {
                "harness": "claude",
                "name": "a",
                "state": "NORMAL",
                "sessions": 1,
                "five_left": five,
                "week_left": week,
                **fields,
            }
        ]
    }


def messages(store, row):
    return InboxStore(store.redis).inbox(row.name)


@pytest.mark.parametrize("five,week", [(15, 90), (90, 15), (14.9, 90), (90, 14.9)])
def test_hurry_at_either_window_threshold(store, five, week):
    row = agent(store)
    actions = quota_notice.apply("sw", store, decision(five, week))
    assert actions == [f"sent {row.name} the quota hurry"]
    items = messages(store, row)
    assert len(items) == 1
    assert items[0].text == HURRY
    assert items[0].sender == "swarm"
    assert items[0].address == row.name
    assert not items[0].fyi


@pytest.mark.parametrize("five,week", [(5, 90), (90, 2), (4.9, 90), (90, 1.9), (0, 0)])
def test_handoff_at_either_window_threshold_takes_precedence(store, five, week):
    row = agent(store)
    assert quota_notice.apply("sw", store, decision(five, week)) == [f"sent {row.name} the quota handoff"]
    items = messages(store, row)
    assert len(items) == 1
    assert items[0].text == (
        "Your account is at the quota handoff threshold. Commit, push, write the Handoff v2 document, "
        "then run agentihooks swarm sw handoff <doc> --reason quota and stop. "
        "A successor on another account will take your seat."
    )


@pytest.mark.parametrize("five,week", [(15.01, 90), (90, 15.01), (None, None), (None, 90), (90, None)])
def test_healthy_and_missing_readings_send_nothing(store, five, week):
    row = agent(store)
    assert quota_notice.apply("sw", store, decision(five, week)) == []
    assert messages(store, row) == []


@pytest.mark.parametrize("five,week", [(5.01, 90), (90, 2.01)])
def test_just_above_handoff_threshold_still_only_hurries(store, five, week):
    row = agent(store)
    quota_notice.apply("sw", store, decision(five, week))
    assert [item.text for item in messages(store, row)] == [HURRY]


def test_hurry_is_once_per_life_even_after_a_window_switch(store):
    row = agent(store)
    quota_notice.apply("sw", store, decision(15, 90))
    inbox = InboxStore(store.redis)
    inbox.close(messages(store, row)[0].id, row.name, "done", "pushed")
    for reading in (decision(15, 90), decision(90, 15)):
        assert quota_notice.apply("sw", store, reading) == []
    assert len(messages(store, row)) == 1
    next_life = agent(store, started_at=200)
    assert quota_notice.apply("sw", store, decision(15, 90)) == [f"sent {next_life.name} the quota hurry"]
    assert len(messages(store, row)) == 2


@pytest.mark.feature("quota-warning-rearms-after-refresh")
@pytest.mark.parametrize("five,week,kind", [(15, 90, "hurry"), (5, 90, "handoff")])
def test_a_known_healthy_reading_clears_the_mark_so_the_same_life_is_told_again(store, five, week, kind):
    row = agent(store)
    life = f"{row.name}:{row.started_at}"
    key = store.key("sw", "quota-notices")
    assert quota_notice.apply("sw", store, decision(five, week)) == [f"sent {row.name} the quota {kind}"]
    assert store.redis.hget(key, life) == kind
    assert quota_notice.apply("sw", store, decision(90, 90)) == []
    assert store.redis.hget(key, life) is None
    assert quota_notice.apply("sw", store, decision(five, week)) == [f"sent {row.name} the quota {kind}"]
    assert len(messages(store, row)) == 2


@pytest.mark.feature("quota-warning-rearms-after-refresh")
def test_an_unknown_reading_in_between_clears_no_mark(store):
    row = agent(store)
    life = f"{row.name}:{row.started_at}"
    key = store.key("sw", "quota-notices")
    quota_notice.apply("sw", store, decision(15, 90))
    assert quota_notice.apply("sw", store, decision(0, 0, state="UNKNOWN")) == []
    assert store.redis.hget(key, life) == "hurry"
    assert quota_notice.apply("sw", store, decision(15, 90)) == []
    assert len(messages(store, row)) == 1


@pytest.mark.feature("quota-warning-rearms-after-refresh")
def test_a_reading_with_no_window_values_clears_no_mark(store):
    row = agent(store)
    life = f"{row.name}:{row.started_at}"
    key = store.key("sw", "quota-notices")
    quota_notice.apply("sw", store, decision(15, 90))
    assert quota_notice.apply("sw", store, decision(None, None)) == []
    assert store.redis.hget(key, life) == "hurry"


def states(store: RedisStore, row: AgentRecord) -> list[str]:
    return [item.state for item in InboxStore(store.redis).inbox(row.name)]


@pytest.mark.feature("quota-message-keeps-its-record")
@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("week", [15, 2])
def test_a_refresh_withdraws_the_open_notice_and_leaves_other_mail(store: RedisStore, week: float, taken: bool) -> None:
    row, inbox = agent(store), InboxStore(store.redis, session_id="s1")
    other = inbox.send("swarm", row.name, "Rebase your branch")
    quota_notice.apply("sw", store, decision(90, week))
    order = messages(store, row)[-1]
    if taken:
        inbox.deliver(order.id, row.name)
        inbox.confirm(order.id, row.name)
    quota_notice.apply("sw", store, decision(0, 0, state="UNKNOWN"))
    assert inbox.get(order.id).state == ("confirmed" if taken else "pending")
    quota_notice.apply("sw", store, decision(90, 90))
    assert (inbox.get(order.id).state, inbox.get(other.id).state) == ("cancelled", "pending")


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_notice_just_delivered_keeps_its_mark_until_its_session_confirmed_it(store: RedisStore) -> None:
    row, inbox = agent(store), InboxStore(store.redis, session_id="s1")
    quota_notice.apply("sw", store, decision(90, 15))
    order = messages(store, row)[0]
    inbox.deliver(order.id, row.name)
    key, life = store.key("sw", "quota-notices"), f"{row.name}:{row.started_at}"
    quota_notice.apply("sw", store, decision(90, 90))
    assert (inbox.get(order.id).state, store.redis.hget(key, life)) == ("delivered", "hurry")
    inbox.confirm(order.id, row.name)
    quota_notice.apply("sw", store, decision(90, 90))
    assert (inbox.get(order.id).state, store.redis.hget(key, life)) == ("cancelled", None)


@pytest.mark.feature("quota-message-keeps-its-record")
def test_a_handoff_order_falls_back_to_hurry_and_is_given_again_at_the_next_crossing(store: RedisStore) -> None:
    row = agent(store)
    quota_notice.apply("sw", store, decision(90, 2))
    assert quota_notice.apply("sw", store, decision(90, 10)) == []
    assert states(store, row) == ["cancelled"]
    assert quota_notice.apply("sw", store, decision(90, 10)) == []
    assert quota_notice.apply("sw", store, decision(90, 2)) == [f"sent {row.name} the quota handoff"]


@pytest.mark.feature("quota-message-keeps-its-record")
def test_two_notices_with_the_same_numbers_both_arrive(store: RedisStore) -> None:
    from scripts.inbox.seen import claim

    row, inbox = agent(store), InboxStore(store.redis, session_id="s1")
    for _ in range(2):
        quota_notice.apply("sw", store, decision(90, 15))
        shown = claim(inbox, row.name)
        assert [item.text for item in shown] == [HURRY]
        inbox.confirm(shown[0].id, row.name)
        quota_notice.apply("sw", store, decision(90, 90))


@pytest.mark.feature("quota-message-keeps-its-record")
@pytest.mark.parametrize(
    ("five", "week", "harness", "windows"),
    [
        (90, 14, "claude", {"seven_day": (86, 85)}),
        (4, 2, "claude", {"five_hour": (96, 95), "seven_day": (98, 98)}),
        (4, 10, "codex", {"seven_day": (90, 85)}),
    ],
)
def test_a_notice_carries_the_windows_it_is_about(
    store: RedisStore, five: float, week: float, harness: str, windows: dict[str, tuple[float, float]]
) -> None:
    row = agent(store, harness=harness)
    quota_notice.apply("sw", store, decision(five, week, harness=harness))
    assert quota_refresh.order_windows(messages(store, row)[0].ref) == windows


def test_hurry_can_escalate_once_to_handoff_and_never_hurry_after_it(store):
    row = agent(store)
    quota_notice.apply("sw", store, decision(15, 90))
    quota_notice.apply("sw", store, decision(5, 90))
    for reading in (decision(5, 90), decision(90, 2), decision(15, 90)):
        assert quota_notice.apply("sw", store, reading) == []
    assert len(messages(store, row)) == 2


@pytest.mark.parametrize(
    "fields",
    [
        {"lane": "master"},
        {"lane": "interactive"},
        {"state": "finished"},
        {"state": "starting"},
        {"account": ""},
        {"account": "other"},
        {"harness": "codex"},
    ],
)
def test_only_running_lane_agents_on_the_observed_account_are_notified(store, fields):
    row = agent(store, **fields)
    assert quota_notice.apply("sw", store, decision(0, 0)) == []
    assert messages(store, row) == []


@pytest.mark.parametrize("lane", ["eng", "ci", "plan"])
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_each_lane_and_harness_uses_its_own_account(store, lane, harness):
    row = agent(store, lane=lane, harness=harness)
    readings = decision(15, 15, harness=harness)
    readings["accounts"].append(decision(0, 0, harness="other")["accounts"][0])
    quota_notice.apply("sw", store, readings)
    assert [item.text for item in messages(store, row)] == [HURRY]


@pytest.mark.parametrize("week,expected", [(15, "hurry"), (5, "hurry"), (2, "handoff")])
def test_weekly_only_codex_does_not_reuse_week_as_five_hour_window(store, week, expected):
    row = agent(store, harness="codex")
    assert quota_notice.apply("sw", store, decision(None, week, harness="codex")) == [
        f"sent {row.name} the quota {expected}"
    ]


def test_unknown_account_readings_are_ignored(store):
    row = agent(store)
    assert quota_notice.apply("sw", store, decision(0, 0, state="UNKNOWN")) == []
    assert messages(store, row) == []


def test_failed_send_can_retry_on_next_pass(store, monkeypatch):
    row = agent(store)
    original = InboxStore.send

    def refused(*args, **kwargs):
        raise RuntimeError("offline")

    with monkeypatch.context() as context:
        context.setattr(InboxStore, "send", refused)
        with pytest.raises(RuntimeError, match="offline"):
            quota_notice.apply("sw", store, decision(15, 90))
    assert InboxStore.send is original
    quota_notice.apply("sw", store, decision(15, 90))
    assert len(messages(store, row)) == 1


def test_tick_sends_notices_from_the_just_refreshed_accounts(store, monkeypatch):
    from scripts.swarm import capacity
    from scripts.swarm.tick import tick
    from tests.swarm.test_tick import FakeLedger, FakeRuntime

    row = agent(store)
    store.update("sw", state="paused")
    runtime = FakeRuntime()
    runtime.live.add(row.name)
    ledger = FakeLedger([{"id": "t1", "state": "claimed", "claimed_by": row.name, "difficulty": "M"}])
    readings = iter([decision(15, 90), decision(90, 2), decision(90, 2)])

    def refresh(slug, config, target, source, host, now_ms):
        assert (slug, target, source, host) == ("sw", store, ledger, runtime)
        assert now_ms in (1000, 2000, 3000)
        target.redis.set(target.key(slug, "quota-capacity"), json.dumps(next(readings)))
        return ["quota refreshed"]

    monkeypatch.setattr(capacity, "apply", refresh)
    actions = tick("sw", store, ledger, runtime, 1000)
    assert "quota refreshed" in actions
    assert f"sent {row.name} the quota hurry" in actions
    actions = tick("sw", store, ledger, runtime, 2000)
    assert f"early quota handoff warning sent to {row.name}" in actions
    actions = tick("sw", store, ledger, runtime, 3000)
    assert not any("quota handoff" in text for text in actions)
    assert len(messages(store, row)) == 2


def test_failed_capacity_refresh_never_sends_from_old_readings(store, monkeypatch):
    from scripts.swarm import capacity

    row = agent(store)
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(decision(0, 0)))

    def refused(*args):
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(capacity, "apply", refused)
    with pytest.raises(RuntimeError, match="refresh failed"):
        quota_notice.refresh("sw", store.ensure_code("sw"), store, object(), object(), 1000)
    assert messages(store, row) == []


def test_no_observation_and_an_unregistered_interactive_session_receive_nothing(store):
    row = agent(store)
    assert quota_notice.apply("sw", store, {}) == []
    assert messages(store, row) == []
    store.drop_agent("sw", row.name)
    assert quota_notice.apply("sw", store, decision(0, 0)) == []
    assert messages(store, row) == []


def test_hurry_is_tracked_separately_for_agents_sharing_an_account(store):
    first = agent(store)
    second = agent(store, name="engineer@a1b2c3-0002", task="t2", lane="ci")
    actions = quota_notice.apply("sw", store, decision(15, 90))
    assert set(actions) == {f"sent {first.name} the quota hurry", f"sent {second.name} the quota hurry"}
    assert quota_notice.apply("sw", RedisStore(store.redis), decision(90, 15)) == []
    assert [item.text for item in messages(store, first)] == [HURRY]
    assert [item.text for item in messages(store, second)] == [HURRY]


def test_notice_state_survives_a_later_pass_in_its_swarm(store):
    row = agent(store)
    quota_notice.apply("sw", store, decision(15, 90))
    life = f"{row.name}:{row.started_at}"
    assert store.redis.hget(store.key("sw", "quota-notices"), life) == "hurry"
    quota_notice.apply("sw", store, decision(5, 90))
    assert store.redis.hget(store.key("sw", "quota-notices"), life) == "handoff"


@pytest.mark.parametrize("skip", ["master", "missing", "unknown", "healthy", "hurry", "handoff"])
def test_skipped_agent_does_not_prevent_the_next_agent_notice(store, monkeypatch, skip):
    first = agent(store, account="skip", name="skip-agent")
    last = agent(store, name="last-agent")
    reading = decision(15, 90)
    if skip == "master":
        first = replace(first, lane="master")
    elif skip != "missing":
        skipped = {
            "harness": "claude",
            "name": "skip",
            "state": "UNKNOWN" if skip == "unknown" else "OPEN",
            "five_left": 90 if skip == "healthy" else 15,
            "week_left": 90,
        }
        reading["accounts"].append(skipped)
    if skip in ("hurry", "handoff"):
        store.redis.hset(store.key("sw", "quota-notices"), f"{first.name}:{first.started_at}", skip)
    monkeypatch.setattr(store, "agents", lambda slug: [first, last])
    assert quota_notice.apply("sw", store, reading) == [f"sent {last.name} the quota hurry"]
    assert messages(store, first) == []
    assert len(messages(store, last)) == 1


@pytest.mark.parametrize("five", [None, 0.0, 3.0])
@pytest.mark.parametrize("week,expected", [(73.0, ""), (15.0, "hurry"), (2.0, "handoff")])
def test_codex_notices_ignore_the_five_hour_window(store, five, week, expected):
    row = agent(store, harness="codex")
    observed = quota_notice.apply("sw", store, decision(five, week, harness="codex"))
    assert observed == ([f"sent {row.name} the quota {expected}"] if expected else [])
