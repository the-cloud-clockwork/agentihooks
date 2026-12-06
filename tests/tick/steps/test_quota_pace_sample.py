"""The quota pace sample tick step keeps a bounded list of weekly quota readings per subscription account."""

import json
from dataclasses import replace
from importlib import import_module
from typing import Any

import pytest

from scripts.swarm import capacity, quota_samples
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick import registry
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.steps import CallStep, budgets

pytestmark = pytest.mark.unit

SLUG = "sw"
OTHER = "sw2"
NOW_S = 1_800_000_000
RESET_S = NOW_S + 3 * 86_400
CLAUDE = capacity.record(
    capacity.Account("claude", "one", "OK", 3, 60.0, 72.5, week_resets_at=RESET_S, observed_at=NOW_S - 30.0)
)
CODEX = {**CLAUDE, "harness": "codex", "name": "two", "sessions": 1, "week_left": 40.0}
API_ROW = {**CLAUDE, "name": "key", "kind": "api", "week_left": None, "week_resets_at": None, "observed_at": None}


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    result.create(SwarmConfig(SLUG, "/repo", 1, 1))
    return result


def _step() -> CallStep:
    import_module("scripts.tick.steps.observe")
    found = {step.name: step for step in registry.steps()}["quota pace sample"]
    assert isinstance(found, CallStep)
    return found


def _decide(store: RedisStore, rows: list[dict[str, Any]], slug: str = SLUG) -> None:
    store.redis.set(store.key(slug, "quota-capacity"), json.dumps({"accounts": rows}))


def _pass(store: RedisStore, monkeypatch: pytest.MonkeyPatch, now_s: float = NOW_S, slug: str = SLUG) -> list[str]:
    tick = import_module("scripts.swarm.tick")
    monkeypatch.setattr(quota_samples, "now_s", lambda: now_s)
    tools = replace(fake_tools(), coordination=StoreCoordination(store, slug, "test"))
    state = {"slug": slug, "tools": tools.for_effects(frozenset({"coordination"})), "deadline": Deadline.after(5)}
    found: list[str] = _step().call(tick, state.__getitem__)
    return found


def _samples(store: RedisStore, harness: str, name: str) -> list[dict[str, Any]]:
    return [json.loads(raw) for raw in store.redis.lrange(quota_samples.key(harness, name), 0, -1)]


@pytest.mark.feature("quota-pace-samples")
def test_quota_pace_sample() -> None:
    """The quota pace sample step registers in group observe on the slow lane every ten minutes with the
    coordination port."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects, found.interval_s) == (
        "observe",
        "slow",
        "quota-pace-samples",
        frozenset({"coordination"}),
        budgets.SLOW_S,
    )


@pytest.mark.feature("quota-pace-samples")
def test_one_pass_writes_one_sample_per_subscription_account(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pass writes the week left, weekly reset, session count and reading time of each Claude and Codex
    subscription account, and nothing for an api account."""
    _decide(store, [CLAUDE, CODEX, API_ROW])
    _pass(store, monkeypatch)
    assert _samples(store, "claude", "one") == [
        {"observed_at": NOW_S - 30.0, "week_left": 72.5, "week_resets_at": RESET_S, "sessions": 3}
    ]
    assert _samples(store, "codex", "two") == [
        {"observed_at": NOW_S - 30.0, "week_left": 40.0, "week_resets_at": RESET_S, "sessions": 1}
    ]
    assert not store.redis.exists(quota_samples.key("claude", "key"))


@pytest.mark.feature("quota-pace-samples")
def test_repeated_reading_writes_nothing(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass over the reading already sampled writes nothing; a newer reading appends one sample."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    writes: list[str] = []
    real = StoreCoordination.store_write

    def spy(self: StoreCoordination, operation: str, *rest: Any, **kwargs: Any) -> Any:
        writes.append(operation)
        return real(self, operation, *rest, **kwargs)

    monkeypatch.setattr(StoreCoordination, "store_write", spy)
    _pass(store, monkeypatch, NOW_S + 600)
    assert writes == []
    assert len(_samples(store, "claude", "one")) == 1
    _decide(store, [{**CLAUDE, "observed_at": NOW_S + 570.0, "week_left": 71.0}])
    _pass(store, monkeypatch, NOW_S + 600)
    assert [sample["week_left"] for sample in _samples(store, "claude", "one")] == [72.5, 71.0]


@pytest.mark.feature("quota-pace-samples")
def test_passed_reset_clears_the_account_samples(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the stored weekly reset passes, the account's samples are dropped and only the new window's reading
    stays."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    after = RESET_S + 60
    fresh = {**CLAUDE, "observed_at": after - 10.0, "week_left": 100.0, "week_resets_at": RESET_S + 7 * 86_400}
    _decide(store, [fresh])
    _pass(store, monkeypatch, after)
    assert _samples(store, "claude", "one") == [
        {"observed_at": after - 10.0, "week_left": 100.0, "week_resets_at": RESET_S + 7 * 86_400, "sessions": 3}
    ]


@pytest.mark.feature("quota-pace-samples")
def test_passed_reset_without_a_new_reading_clears(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A passed reset clears the samples even when the stored decision still holds the old window's reading."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    _pass(store, monkeypatch, RESET_S + 60)
    assert _samples(store, "claude", "one") == []


@pytest.mark.feature("quota-pace-samples")
def test_list_never_exceeds_its_bound(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Past its bound the list keeps only the newest samples."""
    total = quota_samples.BOUND + 5
    for index in range(total):
        _decide(store, [{**CLAUDE, "observed_at": NOW_S + float(index)}])
        _pass(store, monkeypatch, NOW_S + index)
    kept = _samples(store, "claude", "one")
    assert len(kept) == quota_samples.BOUND == 288
    assert kept[0]["observed_at"] == NOW_S + 5.0
    assert kept[-1]["observed_at"] == NOW_S + float(total - 1)


@pytest.mark.feature("quota-pace-samples")
def test_no_stored_decision_writes_nothing(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A swarm with no stored quota decision yet samples nothing."""
    assert _pass(store, monkeypatch) == []
    assert store.redis.keys(quota_samples.key("*", "*")) == []


def _interleaved(store: RedisStore, monkeypatch: pytest.MonkeyPatch, now_s: float) -> None:
    real = quota_samples.change

    def other_swarm_first(*args: Any) -> quota_samples.Change:
        monkeypatch.setattr(quota_samples, "change", real)
        decided = real(*args)
        _pass(store, monkeypatch, now_s, OTHER)
        return decided

    monkeypatch.setattr(quota_samples, "change", other_swarm_first)
    _pass(store, monkeypatch, now_s)


@pytest.mark.feature("quota-pace-samples")
def test_two_swarms_reading_the_same_tail_keep_one_ordered_sample(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A swarm that read the tail before another swarm appended a newer reading neither duplicates it nor appends
    its own older reading after it."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    _decide(store, [{**CLAUDE, "observed_at": NOW_S + 500.0, "week_left": 71.0}])
    _decide(store, [{**CLAUDE, "observed_at": NOW_S + 570.0, "week_left": 70.0}], OTHER)
    _interleaved(store, monkeypatch, NOW_S + 600)
    assert [sample["observed_at"] for sample in _samples(store, "claude", "one")] == [NOW_S - 30.0, NOW_S + 570.0]


@pytest.mark.feature("quota-pace-samples")
def test_reset_clear_keeps_fresh_history_another_swarm_wrote(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A swarm that decided to clear a passed window before another swarm cleared it and appended the new
    window's reading keeps that fresh reading."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    after = RESET_S + 60
    window = RESET_S + 7 * 86_400
    _decide(store, [{**CLAUDE, "observed_at": after - 20.0, "week_left": 100.0, "week_resets_at": window}])
    _decide(store, [{**CLAUDE, "observed_at": after - 10.0, "week_left": 99.0, "week_resets_at": window}], OTHER)
    _interleaved(store, monkeypatch, after)
    assert [sample["observed_at"] for sample in _samples(store, "claude", "one")] == [after - 10.0]
