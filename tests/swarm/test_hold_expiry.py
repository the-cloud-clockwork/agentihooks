"""A hold a fix adds names the number it moves and is retired when that number has not moved after 48 hours."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import hold_expiry
from tests.swarm.test_delivery_week import dev_pushes, landing

FEATURE = "swarm-fix-hold-metric-expiry"
HOUR = 3600_000
PROBE = {"probe": hold_expiry.HoldSpec("probe", "median_hours_open", hold_expiry.DOWN, hold_expiry.GITHUB)}


def measuring(before: float | None, after: float | None) -> Any:
    def measure(metric: str, since_ms: int, until_ms: int) -> float | None:
        return before if since_ms < 0 else after

    return measure


def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_every_registered_hold_names_a_known_metric_and_direction() -> None:
    for name, spec in hold_expiry.HOLDS.items():
        assert spec.name == name
        assert spec.metric in hold_expiry.METRICS
        assert spec.direction in (hold_expiry.DOWN, hold_expiry.UP)


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_each_registered_hold_is_measured_by_the_reader_its_entry_names(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, str]] = []

    def reader(name: str) -> Any:
        def measure(metric: str, since_ms: int, until_ms: int) -> float:
            asked.append((name, metric))
            return 1.0

        return lambda repo_dir: measure

    assert all(spec.read in hold_expiry.READERS for spec in hold_expiry.HOLDS.values())
    holds = {
        "one": hold_expiry.HoldSpec("one", "merged", hold_expiry.UP, "first"),
        "two": hold_expiry.HoldSpec("two", "median_hours_open", hold_expiry.DOWN, "second"),
    }
    monkeypatch.setattr(hold_expiry, "HOLDS", holds)
    monkeypatch.setattr(hold_expiry, "READERS", {"first": reader("first"), "second": reader("second")})
    assert len(hold_expiry.evaluate_registered(redis(), 0, "o/r")) == 2
    assert asked == [("first", "merged"), ("second", "median_hours_open")]


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_the_first_evaluation_records_the_baseline_and_nothing_is_judged_before_48_hours() -> None:
    store = redis()
    actions = hold_expiry.evaluate(store, 0, measuring(10.0, 10.0), PROBE)
    assert actions == ["hold probe watched: median_hours_open 10.0 over the 48 hours before"]
    assert hold_expiry.evaluate(store, 47 * HOUR, measuring(10.0, 10.0), PROBE) == []
    assert hold_expiry.state(store, "probe")["status"] == hold_expiry.WATCHING
    assert hold_expiry.live(store, "probe") is True


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_number_that_moved_keeps_the_hold() -> None:
    store = redis()
    hold_expiry.evaluate(store, 0, measuring(10.0, 4.0), PROBE)
    actions = hold_expiry.evaluate(store, 48 * HOUR, measuring(10.0, 4.0), PROBE)
    assert actions == ["hold probe kept: median_hours_open 10.0 then 4.0, aim down"]
    assert hold_expiry.state(store, "probe") == {
        "metric": "median_hours_open",
        "activated_ms": 0,
        "baseline": 10.0,
        "current": 4.0,
        "status": "kept",
        "why": "median_hours_open 10.0 then 4.0, aim down",
        "judged_ms": 48 * HOUR,
    }
    assert hold_expiry.live(store, "probe") is True
    assert hold_expiry.evaluate(store, 100 * HOUR, measuring(10.0, 40.0), PROBE) == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_number_that_did_not_move_retires_the_hold_and_reads_back() -> None:
    store = redis()
    hold_expiry.evaluate(store, 0, measuring(10.0, 10.0), PROBE)
    actions = hold_expiry.evaluate(store, 48 * HOUR, measuring(10.0, 12.0), PROBE)
    assert actions == ["hold probe retired: median_hours_open 10.0 then 12.0, aim down"]
    assert hold_expiry.live(store, "probe") is False


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
@pytest.mark.parametrize(("before", "after"), [(None, 3.0), (10.0, None), (None, None)])
def test_a_missing_measurement_at_48_hours_keeps_the_hold_and_says_why_once(
    before: float | None,
    after: float | None,
) -> None:
    store = redis()
    hold_expiry.evaluate(store, 0, measuring(before, after), PROBE)
    assert hold_expiry.evaluate(store, 48 * HOUR, measuring(before, after), PROBE) == [
        "hold probe kept: median_hours_open was not measured"
    ]
    assert hold_expiry.live(store, "probe") is True
    assert hold_expiry.state(store, "probe") == {
        "metric": "median_hours_open",
        "activated_ms": 0,
        "baseline": before,
        "current": after,
        "status": "kept",
        "why": "median_hours_open was not measured",
        "judged_ms": 48 * HOUR,
    }
    assert hold_expiry.evaluate(store, 49 * HOUR, measuring(10.0, 3.0), PROBE) == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_retirement_that_does_not_read_back_is_reported() -> None:
    class Stale:
        def get(self, key: str) -> str:
            return '{"metric": "median_hours_open", "activated_ms": 0, "baseline": 10.0, "status": "watching"}'

        def set(self, key: str, value: str) -> None:
            return None

    actions = hold_expiry.evaluate(Stale(), 48 * HOUR, measuring(10.0, 12.0), PROBE)
    assert actions == ["hold probe retirement did not read back"]


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_hold_left_unmeasured_by_the_old_rule_is_kept_at_its_next_retry() -> None:
    store = redis()
    store.set(
        f"{hold_expiry.KEY}:probe",
        '{"metric": "median_hours_open", "activated_ms": 0, "baseline": null, "status": "unmeasured", "judged_ms": '
        + str(48 * HOUR)
        + "}",
    )
    assert hold_expiry.evaluate(store, 48 * HOUR + 10, measuring(0.0, 0.0), PROBE) == []
    assert hold_expiry.evaluate(store, 49 * HOUR, measuring(0.0, 0.0), PROBE) == [
        "hold probe kept: median_hours_open was not measured"
    ]
    assert hold_expiry.state(store, "probe")["status"] == hold_expiry.KEPT
    assert hold_expiry.live(store, "probe") is True
    assert hold_expiry.evaluate(store, 50 * HOUR, measuring(0.0, 0.0), PROBE) == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_retiring_one_hold_leaves_the_others_alone() -> None:
    store = redis()
    holds = {**PROBE, "other": hold_expiry.HoldSpec("other", "merged", hold_expiry.UP, hold_expiry.GITHUB)}
    hold_expiry.evaluate(store, 0, measuring(10.0, 10.0), holds)
    hold_expiry.evaluate(store, 48 * HOUR, measuring(10.0, 20.0), holds)
    assert hold_expiry.live(store, "probe") is False
    assert hold_expiry.live(store, "other") is True


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_the_start_spawns_the_judgement_only_when_a_hold_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hold_expiry, "HOLDS", PROBE)
    store = redis()
    spawned: list[int] = []
    assert hold_expiry.start(store, 0, lambda: spawned.append(1)) is True
    assert hold_expiry.start(store, 0, lambda: spawned.append(1)) is False
    store.delete(hold_expiry.STARTED)
    for name in hold_expiry.HOLDS:
        judged = '{"metric": "median_hours_open", "status": "kept", "activated_ms": 0}'
        store.set(f"{hold_expiry.KEY}:{name}", judged)
    assert hold_expiry.start(store, 0, lambda: spawned.append(1)) is False
    assert spawned == [1]


@pytest.mark.feature("swarm-hold-zero-median-unmeasured")
def test_a_zero_median_is_no_measurement_and_a_zero_count_is() -> None:
    assert hold_expiry.measured("median_hours_open", 0.0) is None
    assert hold_expiry.measured("median_runs_per_merge", 0.0) is None
    assert hold_expiry.measured("median_hours_open", 0.4) == pytest.approx(0.4)
    assert hold_expiry.measured("merged", 0.0) == pytest.approx(0.0)
    assert hold_expiry.measured("merged", None) is None


@pytest.mark.feature("swarm-hold-zero-median-unmeasured")
def test_a_zero_median_window_watches_with_no_baseline() -> None:
    store = redis()
    actions = hold_expiry.evaluate(store, 0, measuring(0.0, 0.0), PROBE)
    assert actions == ["hold probe watched: median_hours_open None over the 48 hours before"]
    assert hold_expiry.state(store, "probe")["baseline"] is None


@pytest.mark.feature("swarm-hold-zero-median-unmeasured")
def test_a_stored_zero_median_baseline_is_measured_again_before_the_hold_is_judged() -> None:
    stored = '{"metric": "median_hours_open", "activated_ms": 0, "baseline": 0.0, "status": "watching"}'
    store = redis()
    store.set(f"{hold_expiry.KEY}:probe", stored)
    assert hold_expiry.evaluate(store, 48 * HOUR, measuring(0.0, 3.0), PROBE) == [
        "hold probe kept: median_hours_open was not measured"
    ]
    assert hold_expiry.live(store, "probe") is False
    measured_again = redis()
    measured_again.set(f"{hold_expiry.KEY}:probe", stored)
    actions = hold_expiry.evaluate(measured_again, 48 * HOUR, measuring(10.0, 3.0), PROBE)
    assert actions == ["hold probe kept: median_hours_open 10.0 then 3.0, aim down"]
    assert hold_expiry.live(measured_again, "probe") is True


@pytest.mark.feature("swarm-hold-zero-median-unmeasured")
def test_a_zero_median_after_the_hold_is_no_measurement_either() -> None:
    store = redis()
    hold_expiry.evaluate(store, 0, measuring(10.0, 0.0), PROBE)
    assert hold_expiry.evaluate(store, 48 * HOUR, measuring(10.0, 0.0), PROBE) == [
        "hold probe kept: median_hours_open was not measured"
    ]
    assert hold_expiry.live(store, "probe") is True


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_window_with_landings_and_no_pull_request_measures_the_untested_modules_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import delivery_week

    now = datetime.now(UTC)
    at = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pushes = (landing(1, at), landing(2, at), landing(3, at, note=False), landing(4, at))
    heads = {"success": ("note1",), "failure": ("note2", "repair3"), "cancelled": ("note4",)}
    monkeypatch.setattr(delivery_week.merge_path, "_gh", dev_pushes(pushes, heads))
    spec = hold_expiry.HOLDS["_untested_step"]
    until = int(now.timestamp() * 1000)
    measure = hold_expiry.READERS[spec.read]("o/r")
    assert spec.direction == hold_expiry.DOWN
    assert measure(spec.metric, until - hold_expiry.WINDOW_MS, until) == pytest.approx(1.0)


@pytest.mark.feature("swarm-hold-without-number-stays")
def test_the_priority_hold_without_merged_pull_requests_stays_in_force_after_48_hours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import delivery_week

    monkeypatch.setattr(delivery_week.merge_path, "_gh", dev_pushes((), {}))
    store = redis()
    spec = hold_expiry.HOLDS["swarm_priority.hold"]
    holds = {spec.name: spec}
    measure = hold_expiry.READERS[spec.read]("o/r")
    assert measure(spec.metric, -hold_expiry.WINDOW_MS, 0) is None
    hold_expiry.evaluate(store, 0, measure, holds)
    assert hold_expiry.evaluate(store, 48 * HOUR - 1, measure, holds) == []
    assert hold_expiry.evaluate(store, 48 * HOUR, measure, holds) == [
        "hold swarm_priority.hold kept: median_hours_open was not measured"
    ]
    assert hold_expiry.live(store, spec.name) is True
    assert hold_expiry.evaluate(store, 96 * HOUR, measure, holds) == []


@pytest.mark.feature("swarm-hold-without-number-stays")
@pytest.mark.parametrize(("baseline", "current"), [(None, 3.0), (10.0, None), (0.0, 0.0)])
def test_a_priority_hold_retired_without_a_number_is_restored_once(
    baseline: float | None,
    current: float | None,
) -> None:
    store = redis()
    spec = hold_expiry.HOLDS["swarm_priority.hold"]
    store.set(
        f"{hold_expiry.KEY}:{spec.name}",
        json.dumps(
            {
                "metric": spec.metric,
                "activated_ms": 0,
                "baseline": baseline,
                "current": current,
                "status": "retired",
                "why": "median_hours_open was not measured",
                "judged_ms": 48 * HOUR,
            }
        ),
    )
    assert hold_expiry.live(store, spec.name) is True
    assert hold_expiry.evaluate(store, 49 * HOUR, measuring(None, None), {spec.name: spec}) == [
        "hold swarm_priority.hold kept: median_hours_open was not measured"
    ]
    assert hold_expiry.state(store, spec.name)["activated_ms"] == 0
    assert hold_expiry.state(store, spec.name)["status"] == hold_expiry.KEPT
    assert hold_expiry.evaluate(store, 50 * HOUR, measuring(None, None), {spec.name: spec}) == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
@pytest.mark.parametrize(("second", "found"), [(1.5, 4.0), (None, None)])
def test_the_long_wait_hold_is_judged_by_the_hours_its_waits_kept_places(
    monkeypatch: pytest.MonkeyPatch, second: float | None, found: float | None
) -> None:
    from scripts.swarm import long_wait, store

    kept = {"one": 2.5, "two": second}
    monkeypatch.setattr(store, "connect", lambda: SimpleNamespace(slugs=lambda: ["one", "two"]))
    monkeypatch.setattr(long_wait, "hours", lambda _store, slug, since_ms, until_ms: kept[slug])
    spec = hold_expiry.HOLDS["long-wait"]
    assert spec.direction == hold_expiry.DOWN
    assert hold_expiry.READERS[spec.read]("o/r")(spec.metric, 0, hold_expiry.WINDOW_MS) == found


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
@pytest.mark.parametrize("status", [hold_expiry.WATCHING, hold_expiry.KEPT, hold_expiry.RETIRED])
@pytest.mark.parametrize("named", [{"metric": "merged"}, {}], ids=["another number", "no number"])
def test_a_hold_whose_number_changed_drops_the_old_baseline_and_is_watched_again(
    monkeypatch: pytest.MonkeyPatch, named: dict[str, str], status: str
) -> None:
    store = redis()
    store.set(f"{hold_expiry.KEY}:probe", json.dumps({"activated_ms": 0, "baseline": 3.0, "status": status, **named}))
    monkeypatch.setattr(hold_expiry, "HOLDS", PROBE)
    assert hold_expiry.live(store, "probe") is True
    assert hold_expiry.start(store, 10 * HOUR, lambda: None) is True
    assert hold_expiry.evaluate(store, 10 * HOUR, measuring(7.0, 7.0), PROBE) == [
        "hold probe watched: median_hours_open 7.0 over the 48 hours before"
    ]
    assert hold_expiry.state(store, "probe") == {
        "metric": "median_hours_open",
        "activated_ms": 10 * HOUR,
        "baseline": 7.0,
        "status": "watching",
    }
    assert hold_expiry.live(store, "probe") is True
    assert hold_expiry.evaluate(store, 57 * HOUR, measuring(7.0, 7.0), PROBE) == []


@pytest.mark.feature("swarm-fix-hold-metric-expiry")
@pytest.mark.feature("swarm-hold-without-number-stays")
def test_a_hold_stays_in_force_when_the_store_cannot_answer() -> None:
    class Down:
        def get(self, key: str) -> str:
            raise ConnectionError(key)

    assert hold_expiry.live(Down(), "probe") is True
    assert hold_expiry.live(None, "probe") is True
