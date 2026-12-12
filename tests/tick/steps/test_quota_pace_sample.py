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
    """A pass over the reading already sampled adds nothing; a newer reading appends one sample."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    _pass(store, monkeypatch, NOW_S + 600)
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
def test_rebuilt_row_after_a_reset_writes_no_reading(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once the probed reset passed, capacity rebuilds the row with a full week left and no reset; that row clears
    the old window and writes no sample dated before the reset."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    _decide(store, [{**CLAUDE, "week_left": 100.0, "week_resets_at": None}])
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


@pytest.mark.feature("quota-pace-samples")
def test_decision_without_accounts_writes_nothing(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored decision that carries no accounts field samples nothing."""
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({}))
    assert _pass(store, monkeypatch) == []
    assert store.redis.keys(quota_samples.key("*", "*")) == []


@pytest.mark.feature("quota-pace-samples")
def test_api_account_with_a_week_reading_is_skipped(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """An api account is skipped even when its row carries a week reading."""
    _decide(store, [{**CLAUDE, "name": "key", "kind": "api"}])
    _pass(store, monkeypatch)
    assert not store.redis.exists(quota_samples.key("claude", "key"))


@pytest.mark.feature("quota-pace-samples")
def test_repeat_of_the_newest_of_many_samples_writes_nothing(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reading equal to the newest of several stored samples is deduplicated against the newest one."""
    for index in range(3):
        _decide(store, [{**CLAUDE, "observed_at": NOW_S + float(index)}])
        _pass(store, monkeypatch, NOW_S + index)
    _pass(store, monkeypatch, NOW_S + 10)
    assert [sample["observed_at"] for sample in _samples(store, "claude", "one")] == [
        NOW_S + 0.0,
        NOW_S + 1.0,
        NOW_S + 2.0,
    ]


@pytest.mark.feature("quota-pace-samples")
@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"kind": "subscription", "harness": "claude", "name": "one"}, True),
        ({"kind": "api", "harness": "claude", "name": "key"}, False),
        ({"kind": "subscription", "harness": "claude", "name": ""}, False),
        ({"kind": "subscription", "harness": "", "name": "one"}, False),
    ],
)
def test_only_named_subscription_rows_are_sampled(row: dict[str, Any], expected: bool) -> None:
    """A row is sampled only when it is not an api account and names both its harness and its account."""
    assert quota_samples.subscription(row) is expected


@pytest.mark.feature("quota-pace-samples")
def test_row_without_week_left_gives_no_sample() -> None:
    """A row that carries a reading time but no week left yields no sample."""
    assert quota_samples.sample({"observed_at": 1.0, "week_left": None, "sessions": 0}) is None


@pytest.mark.feature("quota-pace-samples")
def test_stored_form_sorts_its_keys() -> None:
    """A sample is stored as JSON with its keys sorted."""
    found = quota_samples.Sample(1.0, 2.0, 3, 4)
    assert quota_samples.encode(found) == ('{"observed_at": 1.0, "sessions": 4, "week_left": 2.0, "week_resets_at": 3}')


def _apply(
    store: RedisStore, stored: list[quota_samples.Sample], reading: quota_samples.Sample, now: float
) -> list[quota_samples.Sample]:
    key = quota_samples.key("claude", "one")
    for found in stored:
        store.redis.rpush(key, quota_samples.encode(found))
    store.redis.eval(*quota_samples.apply_args(key, reading, now))
    return [quota_samples.decode(raw) for raw in store.redis.lrange(key, 0, -1)]


@pytest.mark.feature("quota-pace-samples")
def test_reset_at_the_current_second_counts_as_passed(store: RedisStore) -> None:
    """A reset equal to the current time clears the stored list and keeps the reading out."""
    reading = quota_samples.Sample(90.0, 40.0, 100, 1)
    assert _apply(store, [quota_samples.Sample(10.0, 50.0, 100, 1)], reading, 100.0) == []
    assert _apply(store, [], reading, 100.0) == []


@pytest.mark.feature("quota-pace-samples")
def test_older_reading_inside_the_window_changes_nothing(store: RedisStore) -> None:
    """A reading no newer than the newest stored sample neither clears nor appends."""
    stored = [quota_samples.Sample(50.0, 50.0, 1000, 1)]
    assert _apply(store, stored, quota_samples.Sample(40.0, 45.0, 1000, 1), 60.0) == stored
    assert _apply(store, [], quota_samples.Sample(50.0, 44.0, 1000, 1), 60.0) == stored


@pytest.mark.feature("quota-pace-samples")
def test_subscription_row_without_a_reading_only_clears(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A subscription row that lost its week reading keeps the samples inside their window and clears them once the
    weekly reset passed."""
    _decide(store, [CLAUDE])
    _pass(store, monkeypatch)
    _decide(store, [{**CLAUDE, "observed_at": None, "week_left": None}])
    _pass(store, monkeypatch, NOW_S + 600)
    assert [sample["week_left"] for sample in _samples(store, "claude", "one")] == [72.5]
    _pass(store, monkeypatch, RESET_S)
    assert _samples(store, "claude", "one") == []


@pytest.mark.feature("quota-pace-samples")
def test_each_account_is_one_atomic_store_write(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass reads only the stored decision and changes each account's list in one script, so no other writer
    can act between its tail check, reset clear, append and trim."""
    _decide(store, [CLAUDE, CODEX])
    calls: list[tuple[str, str]] = []
    read, write = StoreCoordination.store_read, StoreCoordination.store_write

    def spy_read(self: StoreCoordination, operation: str, *rest: Any, **kwargs: Any) -> Any:
        calls.append(("read", operation))
        return read(self, operation, *rest, **kwargs)

    def spy_write(self: StoreCoordination, operation: str, *rest: Any, **kwargs: Any) -> Any:
        calls.append(("write", operation))
        return write(self, operation, *rest, **kwargs)

    monkeypatch.setattr(StoreCoordination, "store_read", spy_read)
    monkeypatch.setattr(StoreCoordination, "store_write", spy_write)
    _pass(store, monkeypatch)
    assert calls == [("read", "redis.get"), ("write", "redis.eval"), ("write", "redis.eval")]


@pytest.mark.feature("quota-pace-samples")
def test_two_swarms_sharing_an_account_keep_unique_ordered_samples(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two swarms sampling the same account interleave without duplicating a reading or appending an older one
    after a newer one."""
    newer = {**CLAUDE, "observed_at": NOW_S + 60.0, "week_left": 70.0}
    _decide(store, [CLAUDE], "other")
    _decide(store, [newer])
    _pass(store, monkeypatch, NOW_S, "other")
    _pass(store, monkeypatch, NOW_S + 90)
    _pass(store, monkeypatch, NOW_S + 90, "other")
    _pass(store, monkeypatch, NOW_S + 120)
    assert [sample["observed_at"] for sample in _samples(store, "claude", "one")] == [NOW_S - 30.0, NOW_S + 60.0]


@pytest.mark.feature("quota-pace-samples")
def test_stale_swarm_after_a_reset_keeps_the_fresh_history(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """After one swarm starts the new weekly window, a swarm whose decision still holds the old window neither
    clears nor appends to the fresh history."""
    _decide(store, [CLAUDE])
    _decide(store, [CLAUDE], "other")
    _pass(store, monkeypatch)
    after = RESET_S + 60
    fresh = {**CLAUDE, "observed_at": after - 10.0, "week_left": 100.0, "week_resets_at": RESET_S + 7 * 86_400}
    _decide(store, [fresh])
    _pass(store, monkeypatch, after)
    _pass(store, monkeypatch, after + 5, "other")
    assert [sample["week_left"] for sample in _samples(store, "claude", "one")] == [100.0]
