import json
from typing import Any

import pytest

from scripts.hive import registry
from scripts.routing import aggregate


@pytest.fixture
def redis():
    from tests.store_double import StoreDouble

    return StoreDouble()


def report(redis, hive, counts, observed, used=20):
    registry.update(redis, hive, ["max-agents=8"])
    registry.beat(
        redis,
        hive,
        {
            "heartbeat_at": 100000,
            "slots": [
                {"harness": "claude", "account": "one", "kind": "subscription", "cap": 6},
                {"harness": "codex", "account": "one", "kind": "subscription", "cap": 6},
            ],
        },
    )
    redis.set(f"{registry.key(hive)}:sessions", json.dumps(counts), ex=45)
    redis.set(
        f"{registry.key(hive)}:quota",
        json.dumps(
            {
                "claude:one": {
                    "five_hour": {"used": used, "resets_at": 200},
                    "seven_day": {"used": 30, "resets_at": 300},
                    "observed_at": observed,
                },
            }
        ),
        ex=45,
    )


def test_aggregate_sums_hives_and_selects_freshest_slot_quota(redis):
    report(redis, "a", {"claude:one": 2, "codex:one": 1}, 90)
    report(redis, "b", {"claude:one": 3, "codex:one": 2}, 95, used=40)
    rows = aggregate.read(redis, 100)
    assert rows["claude:one"]["sessions"] == 5
    assert rows["codex:one"]["sessions"] == 3
    assert rows["claude:one"]["quota"] == {
        "five_hour": {"used": 40, "resets_at": 200},
        "seven_day": {"used": 30, "resets_at": 300},
        "observed_at": 95,
    }
    assert rows["codex:one"]["quota"] is None


@pytest.mark.feature("claim-account-reads-batched")
def test_the_sessions_and_quota_of_every_hive_are_read_in_one_request(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(5):
        report(redis, f"hive-{number}", {"claude:one": 1}, 90 + number, used=10 * number)
    registry.update(redis, "silent", ["max-agents=8"])
    registry.beat(redis, "silent", {"heartbeat_at": 100000, "slots": []})
    single: list[str] = []
    get = redis.get
    monkeypatch.setattr(redis, "get", lambda key: single.append(key) or get(key))
    rows = aggregate.read(redis, 100)
    assert rows["claude:one"]["sessions"] == 5 and rows["claude:one"]["quota"]["five_hour"]["used"] == 40
    assert not [key for key in single if key.endswith((":sessions", ":quota"))]


def test_sessions_add_every_harness_of_an_account_under_its_secret_key_spelling(redis: Any) -> None:
    report(redis, "a", {"claude:one_two": 2, "codex:one_two": 1, "claude:one": 4}, 90)
    registry.beat(
        redis,
        "a",
        {
            "heartbeat_at": 100000,
            "slots": [
                {"harness": "claude", "account": "one_two", "kind": "subscription", "cap": 6},
                {"harness": "codex", "account": "one_two", "kind": "subscription", "cap": 6},
                {"harness": "claude", "account": "one", "kind": "subscription", "cap": 6},
            ],
        },
    )

    assert aggregate.sessions(redis, 100) == {"one-two": 3, "one": 4}


def test_sessions_keep_everything_after_the_harness_as_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    given: Any = object()

    def rows(redis: object, now: float) -> dict[str, dict[str, int]]:
        assert redis is given and now == 100
        return {"codex:one:two": {"sessions": 2}}

    monkeypatch.setattr(aggregate, "read", rows)

    assert aggregate.sessions(given, 100) == {"one:two": 2}


def test_nonlocal_consumers_use_aggregate_without_credential_probes(redis, monkeypatch):
    from hooks.context import account_sessions
    from scripts.swarm import capacity

    report(redis, "a", {"claude:one": 2, "codex:one": 1}, 90)
    report(redis, "b", {"claude:one": 1, "codex:one": 3}, 95)
    monkeypatch.setenv("AGENTIHOOKS_RUNTIME_BACKEND", "kubernetes")
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: redis)
    monkeypatch.setattr("time.time", lambda: 100)

    def forbidden(*args, **kwargs):
        raise AssertionError("controller must use hive quota reports")

    monkeypatch.setattr(capacity.balancer.ClaudeTokenSource, "results", forbidden)
    monkeypatch.setattr(capacity.codex_router.CodexAccountSource, "readings", forbidden)
    assert account_sessions.sessions_by_account() == {"one": 3}
    assert account_sessions.codex_sessions_by_account() == {"one": 4}
    rows = capacity.accounts({"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}, 100)
    claude = next(row for row in rows if row.harness == "claude")
    assert (claude.sessions, claude.five_left, claude.week_left, claude.cap) == (3, 80, 70, 12)


def test_local_backend_counts_other_hives_and_unreported_launches_like_the_reservation(redis, monkeypatch):
    import time

    from hooks.context import account_sessions
    from scripts import claude_quota_balancer as balancer
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm import capacity

    now = int(time.time() * 1000)
    for hive, counts, heartbeat in (
        ("own", {"claude:one": 1, "_executions": {"claude:one": ["mine"], "codex:three": ["done"]}}, now),
        ("far", {"claude:one": 5, "interactive:claude:one": 1, "codex:one": 2}, now),
        ("near", {"claude:one": 3}, now),
        ("silent", None, now),
        ("gone", {"claude:one": 9}, now - registry.LIVE_MS - 1),
    ):
        registry.update(redis, hive, ["max-agents=8"])
        registry.beat(redis, hive, {"heartbeat_at": heartbeat})
        if counts is not None:
            redis.set(f"{registry.key(hive)}:sessions", json.dumps(counts))
    slots = LaunchSlots(redis)
    assert slots.reserve("claude:one", "mine", 20, 60_000)
    assert slots.reserve("claude:one", "starting", 20, 60_000)
    assert slots.reserve("codex:two:b", "spawning", 9, 60_000)
    assert slots.reserve("codex:three", "done", 9, 60_000)
    assert slots.release("done")
    monkeypatch.delenv("AGENTIHOOKS_RUNTIME_BACKEND", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "own")
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: None)
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    monkeypatch.setattr(account_sessions, "handed_off_pids", set)
    monkeypatch.setattr(account_sessions, "live_sessions", lambda proc, skip, environ=None: {11: "one"})
    monkeypatch.setattr(account_sessions, "_codex_processes", lambda proc: ({}, {}))
    monkeypatch.setattr(account_sessions, "managed_held", set)

    assert account_sessions.sessions_by_account() == {"one": 10}
    assert account_sessions.sessions_by_account(local=True) == {"one": 1}
    assert account_sessions.codex_sessions_by_account() == {"one": 2, "two:b": 1, "three": 0}
    assert not slots.reserve("claude:one", "next", 10, 60_000)
    assert not slots.reserve("codex:one", "codex-next", 2, 60_000)
    assert slots.reserve("codex:one", "codex-next", 3, 60_000)

    window = balancer.QuotaWindow(used=10)
    result = balancer.ProbeResult("one", "allowed", "NORMAL", 90, window, window)
    monkeypatch.setattr(balancer, "cached_observations", lambda **kw: [(time.time(), result)])
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([], "cached"))
    (row,) = capacity._claude({"AH_CC_TOKEN_one": "fake"}, time.time())
    assert row.sessions == 10
    assert slots.reserve("claude:one", "next", 11, 60_000)


@pytest.mark.parametrize("connected", [False, True])
def test_hive_held_tolerates_swarm_redis_failure(monkeypatch, connected):
    from hooks.context.account_sessions import hive_held
    from scripts.storage.errors import StoreGone

    def unavailable(*args):
        raise StoreGone("unavailable")

    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: object())
    monkeypatch.setattr("scripts.routing.aggregate.elsewhere", unavailable)
    if not connected:
        monkeypatch.setattr("scripts.swarm.store.redis_client", unavailable)

    assert hive_held("claude") == {}


def test_aggregate_includes_reservations_once_and_exit_releases(redis, monkeypatch):
    from scripts.routing import reservation

    monkeypatch.setattr("time.time", lambda: 100)
    report(redis, "a", {"claude:one": 0}, 95)
    slots = reservation.LaunchSlots(redis)
    assert slots.reserve("claude:one", "first", 1, 60_000)
    assert aggregate.read(redis, 100)["claude:one"]["sessions"] == 1
    assert slots.acknowledge("first")
    redis.set(
        f"{registry.key('a')}:sessions",
        json.dumps(
            {
                "claude:one": 1,
                "_executions": {"claude:one": ["first"]},
            }
        ),
        ex=45,
    )
    assert aggregate.read(redis, 100)["claude:one"]["sessions"] == 1
    assert not slots.reserve("claude:one", "second", 1, 60_000)
    before = redis.get(f"{registry.key('a')}:sessions")
    assert slots.release("first")
    assert redis.get(f"{registry.key('a')}:sessions") == before
    assert aggregate.read(redis, 100)["claude:one"]["sessions"] == 0
    assert slots.reserve("claude:one", "second", 1, 60_000)


def test_local_process_snapshot_preserves_harness_and_account(tmp_path, monkeypatch):
    from hooks.context import account_sessions
    from tests.context.test_account_sessions import _proc

    root = tmp_path / "proc"
    _proc(root, 1000, "claude", 1, ["claude"], {f"{account_sessions.TOKEN_PREFIX}one": "fixture"})
    _proc(root, 2000, "codex", 1, ["codex", "exec", "prompt"], {f"{account_sessions.CODEX_TOKEN_PREFIX}two": "fixture"})
    assert account_sessions.local_processes(root) == {"claude": {1000: "one"}, "codex": {2000: "two"}}
    assert account_sessions.local_processes(tmp_path / "gone") == {"claude": {}, "codex": {}}
    monkeypatch.setattr(account_sessions, "handed_off_pids", lambda: {1000})
    assert account_sessions.local_processes(root) == {"claude": {}, "codex": {2000: "two"}}


def test_aggregate_keeps_newer_quota_and_sums_interactive_masters(redis):
    report(redis, "a", {"claude:one": 1, "interactive:claude:one": 2}, 95, used=40)
    report(redis, "b", {"interactive:claude:one": 3}, 90)
    rows = aggregate.read(redis, 100)
    assert rows["claude:one"]["sessions"] == 1
    assert rows["claude:one"]["masters"] == 5
    assert rows["claude:one"]["quota"]["observed_at"] == 95
    assert rows["claude:one"]["quota"]["five_hour"]["used"] == 40
    assert rows["codex:one"]["sessions"] == 0
    assert rows["codex:one"]["masters"] == 0


def test_aggregate_excludes_stale_reports_and_handles_missing_quota(redis):
    report(redis, "a", {"claude:one": 1}, 90)
    redis.delete(f"{registry.key('a')}:quota")
    rows = aggregate.read(redis, 100)
    assert rows["claude:one"]["quota"] is None
    assert aggregate.read(redis, 191) == {}
    redis.delete(f"{registry.key('a')}:sessions")
    assert aggregate.read(redis, 100) == {}


@pytest.mark.parametrize("account", ["one", "tenant:one"])
def test_aggregate_retains_the_complete_unreported_reservation_slot(redis, account):
    from scripts.routing import reservation

    assert reservation.LaunchSlots(redis).reserve(f"codex:{account}", "pending", 1, 60_000)
    assert aggregate.read(redis, 100) == {
        f"codex:{account}": {
            "harness": "codex",
            "account": account,
            "kind": "subscription",
            "quota": None,
            "sessions": 1,
        }
    }


def test_global_capacity_preserves_api_policy_and_future_reset_fields(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing import reservation
    from scripts.swarm import capacity

    environ = {"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}
    report(redis, "a", {"claude:one": 2, "codex:one": 1}, 90)
    registry.beat(
        redis,
        "a",
        {
            "slots": [
                {"harness": "claude", "account": "one", "kind": "subscription", "cap": 6},
                {"harness": "codex", "account": "one", "kind": "api", "cap": 4},
            ]
        },
    )
    quota_key = f"{registry.key('a')}:quota"
    quota = json.loads(redis.get(quota_key))
    quota["claude:one"]["seven_day"]["used"] = 70
    redis.set(quota_key, json.dumps(quota))
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: redis)
    monkeypatch.setattr("time.time", lambda: 100)
    monkeypatch.setattr(capacity.place, "_client", lambda env: redis if env == environ else None)
    monkeypatch.setattr(
        capacity.place,
        "open_store",
        lambda client, env: (
            {"codex-api-max-sessions": 4, "codex-api-weight": 3} if client is redis and env == environ else {}
        ),
    )
    monkeypatch.setattr(
        reservation,
        "slot_gate",
        lambda harness, env: reservation.SlotGate(harness, frozenset({"one"}) if harness == "claude" else frozenset()),
    )
    rows = capacity.accounts(environ, 100)
    assert rows == [
        capacity.Account(
            "claude",
            "one",
            "CLOSED",
            2,
            80,
            30,
            0,
            300,
            five_resets_at=200,
            reserved=reservation.WORKER_REASON,
            unreserved_cap=12,
        ),
        capacity.Account("codex", "one", "OPEN", 1, None, None, 4, kind="api", weight=3),
    ]
    registry.beat(redis, "a", {"slots": [{"harness": "claude", "account": "one", "kind": "subscription", "cap": 6}]})
    redis.set(
        f"{registry.key('a')}:quota",
        json.dumps(
            {
                "claude:one": {
                    "five_hour": {"used": 100, "resets_at": 99},
                    "seven_day": {"used": 100, "resets_at": 99},
                    "observed_at": 90,
                }
            }
        ),
    )
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, env: reservation.SlotGate(harness, frozenset()))
    assert capacity.accounts(environ, 100) == [capacity.Account("claude", "one", "OPEN", 2, 100, 100, 12)]


@pytest.mark.parametrize("missing", ["stale", "sessions"])
def test_aggregate_keeps_reading_after_an_unavailable_hive(redis, missing):
    report(redis, "a", {"claude:one": 99}, 90)
    report(redis, "b", {"claude:one": 2}, 95)
    if missing == "stale":
        registry.beat(redis, "a", {"heartbeat_at": 1})
    else:
        redis.delete(f"{registry.key('a')}:sessions")
    assert aggregate.read(redis, 100)["claude:one"]["sessions"] == 2


def test_aggregate_uses_milliseconds_at_the_live_hive_boundary(redis):
    report(redis, "a", {"claude:one": 1}, 90)
    assert aggregate.read(redis, 190)["claude:one"]["sessions"] == 1


@pytest.mark.parametrize(("first", "second", "cap"), [(95, 90, 6), (90, 95, 4), (95, 95, 6)])
def test_aggregate_selects_slot_metadata_and_keeps_the_first_equal_observation(redis, first, second, cap):
    report(redis, "a", {"claude:one": 1}, first, used=20)
    report(redis, "b", {"claude:one": 2}, second, used=40)
    registry.beat(redis, "b", {"slots": [{"harness": "claude", "account": "one", "kind": "api", "cap": 4}]})
    row = aggregate.read(redis, 100)["claude:one"]
    assert row["cap"] == cap
    assert row["kind"] == ("subscription" if cap == 6 else "api")
    assert row["quota"]["five_hour"]["used"] == (20 if cap == 6 else 40)


def test_dashed_and_underscore_spellings_of_one_account_read_as_one_quota_row(redis, monkeypatch):
    from scripts.swarm import capacity

    for hive, account, sessions, quotas in (
        (
            "a",
            "nestor_coltatgmail_com",
            1,
            {
                "claude:nestor_coltatgmail_com": {
                    "five_hour": {"used": 20, "resets_at": 200},
                    "seven_day": {"used": 30, "resets_at": 300},
                    "observed_at": 95,
                }
            },
        ),
        ("b", "nestor-coltatgmail-com", 2, {}),
    ):
        registry.update(redis, hive, ["max-agents=8"])
        registry.beat(
            redis,
            hive,
            {
                "heartbeat_at": 100000,
                "slots": [{"harness": "claude", "account": account, "kind": "subscription", "cap": 6}],
            },
        )
        redis.set(f"{registry.key(hive)}:sessions", json.dumps({f"claude:{account}": sessions}), ex=45)
        redis.set(f"{registry.key(hive)}:quota", json.dumps(quotas), ex=45)
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: redis)
    monkeypatch.setattr("time.time", lambda: 100)
    rows = [
        row for row in capacity.accounts({"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}, 100) if row.harness == "claude"
    ]
    assert [(row.sessions, row.five_left, row.week_left) for row in rows] == [(3, 80, 70)]
    assert aggregate.counts("claude", 100) == {"nestor_coltatgmail_com": 3}


def test_an_account_holding_a_colon_keeps_every_part_in_its_key_and_count(redis, monkeypatch):
    from scripts.routing import reservation

    assert reservation.LaunchSlots(redis).reserve("codex:tenant_x:one_y", "pending", 1, 60_000)
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: redis)
    assert aggregate.name("codex:tenant_x:one_y") == "codex:tenant-x:one-y"
    assert list(aggregate.read(redis, 100)) == ["codex:tenant-x:one-y"]
    assert aggregate.counts("codex", 100) == {"tenant_x:one_y": 1}


def test_held_elsewhere_merges_dashed_and_underscore_spellings_under_the_token_slug(redis: Any) -> None:
    from scripts.routing.reservation import LaunchSlots

    for hive, counts in (("far", {"claude:one_x": 2, "codex:two_y": 1}), ("near", {"claude:one-x": 1})):
        registry.update(redis, hive, ["max-agents=8"])
        registry.beat(redis, hive, {"heartbeat_at": 100000})
        redis.set(f"{registry.key(hive)}:sessions", json.dumps(counts))
    assert LaunchSlots(redis).reserve("claude:one-x", "pending", 9, 60_000)
    assert LaunchSlots(redis).reserve("codex:two-y", "starting", 9, 60_000)
    assert aggregate.elsewhere(redis, "claude", 100, "own") == {"one_x": 4}
    assert aggregate.elsewhere(redis, "codex", 100, "own") == {"two_y": 2}


@pytest.mark.parametrize(("reported", "slot"), [("claude:one_x", "claude:one-x"), ("claude:one-x", "claude:one_x")])
def test_a_launch_reservation_counts_hive_sessions_reported_under_either_spelling(
    redis: Any, reported: str, slot: str
) -> None:
    import time

    from scripts.routing.reservation import LaunchSlots

    registry.update(redis, "far", ["max-agents=8"])
    registry.beat(redis, "far", {"heartbeat_at": int(time.time() * 1000)})
    redis.set(f"{registry.key('far')}:sessions", json.dumps({reported: 2}))
    slots = LaunchSlots(redis)
    assert slots.reserve(slot, "next", 3, 60_000)
    assert not slots.reserve(slot, "full", 3, 60_000)
