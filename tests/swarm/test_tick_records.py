import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import tick_stop, timing

pytestmark = pytest.mark.unit


def monotonic_clock(readings: list[float]) -> Any:
    """Replace the timing module's clock only, leaving the global time module to other callers."""
    clock = SimpleNamespace(monotonic=iter(readings).__next__, perf_counter=time.perf_counter, time_ns=time.time_ns)
    return patch.object(timing, "time", clock)


@pytest.mark.feature("swarm-tick-cost-report")
@pytest.mark.parametrize("outcome", ["success", "error", "stopped"])
def test_step_history_is_bounded_and_keeps_the_journal(outcome: str, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    failure = {"error": ValueError("private message"), "stopped": tick_stop.Stopped()}.get(outcome)
    with patch.object(store.redis, "xadd", wraps=store.redis.xadd) as append:
        with timing.tick("sw", store):
            try:
                with timing.step("launch"):
                    if failure is not None:
                        raise failure
            except (ValueError, tick_stop.Stopped) as exc:
                assert exc is failure
        assert append.call_count == 1
        assert append.call_args.kwargs == {"maxlen": 50000, "approximate": False}
    rows = store.redis.xrange(store.key("sw", "tick:steps"))
    assert len(rows) == 1
    record = json.loads(rows[0][1]["record"])
    journal = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert record == journal[-1]
    assert record["step"] == "launch"
    assert record["outcome"] == outcome
    assert "private message" not in rows[0][1]["record"]


def test_recording_scope_restores_the_parent_store() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    parent = RedisStore(StoreDouble())
    child = RedisStore(StoreDouble())
    with timing.tick("outer", parent):
        with timing.tick("inner", child), timing.step("inner"):
            pass
        with timing.step("outer"):
            pass
    with timing.step("outside"):
        pass
    assert parent.redis.xlen(parent.key("outer", "tick:steps")) == 1
    assert child.redis.xlen(child.key("inner", "tick:steps")) == 1
    assert parent.redis.xlen(parent.key("outside", "tick:steps")) == 0


@pytest.mark.feature("swarm-tick-cost-report")
@pytest.mark.parametrize(("ended", "late"), [(12.5, False), (12.6, True)])
def test_budgeted_step_record_reads_late_past_its_budget_and_not_failed(ended: float, late: bool) -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        with monotonic_clock([9.0, 10.0, ended, ended]):
            assert timing.within(2.5, sorted, [2, 1]) == [1, 2]
        return ["finished"]

    assert run_tick(store, "sw") == ["finished"]
    rows = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:steps"))]
    assert (rows[0]["step"], rows[0]["outcome"], rows[0]["budget_s"], rows[0]["late"]) == (
        "builtins.sorted",
        "success",
        2.5,
        late,
    )
    assert rows[0]["wall_s"] == pytest.approx(ended - 9.0)
    passes = store.redis.xrange(store.key("sw", "tick:passes"))
    assert json.loads(passes[0][1]["record"])["failed_steps"] == []


@pytest.mark.feature("swarm-tick-cost-report")
def test_budgeted_step_record_carries_its_lane_only_when_given() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    with timing.tick("sw", store):
        timing.within(1.0, sorted, [1], lane="critical")
        timing.within(1.0, sorted, [1])
    rows = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:steps"))]
    assert rows[0]["lane"] == "critical"
    assert "lane" not in rows[1]


@pytest.mark.feature("swarm-tick-cost-report")
def test_budgeted_step_records_and_fails_under_the_name_it_is_given() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    def fail() -> None:
        raise ValueError("broken")

    store = RedisStore(StoreDouble())
    with timing.tick("sw", store), timing.pass_record(store, "sw"):
        timing.within(1.0, sorted, [1], name="spawn")
        with pytest.raises(ValueError):
            timing.within(1.0, fail, name="reap")
    rows = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:steps"))]
    assert [row["step"] for row in rows] == ["spawn", "reap"]
    passes = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:passes"))]
    assert passes[0]["failed_steps"] == ["reap"]


def test_budgeted_step_that_raises_is_an_error_not_late() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())

    def fail() -> None:
        raise ValueError("private message")

    with timing.tick("sw", store), monotonic_clock([0.0, 0.0, 9.0]):
        with pytest.raises(ValueError):
            timing.within(1.0, fail)
    record = json.loads(store.redis.xrange(store.key("sw", "tick:steps"))[0][1]["record"])
    assert (record["outcome"], record["budget_s"]) == ("error", 1.0)
    assert "late" not in record


def test_unbudgeted_step_record_carries_no_budget() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    with timing.tick("sw", store), monotonic_clock([0.0, 99.0]):
        timing.call(sorted, [])
    record = json.loads(store.redis.xrange(store.key("sw", "tick:steps"))[0][1]["record"])
    assert record["outcome"] == "success"
    assert "budget_s" not in record


@pytest.mark.feature("swarm-tick-cost-report")
@pytest.mark.parametrize("outcome", ["success", "error", "stopped", "caught"])
def test_tick_pass_is_recorded_even_when_a_step_raises(outcome: str) -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    failure = tick_stop.Stopped() if outcome == "stopped" else ValueError("private message")

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        assert actual is store
        assert slug == "sw"
        try:
            with timing.step("launch"):
                if outcome != "success":
                    raise failure
        except ValueError:
            if outcome != "caught":
                raise
        return ["finished"]

    try:
        result = run_tick(store, "sw")
        assert result == ["finished"]
    except (ValueError, tick_stop.Stopped) as exc:
        assert exc is failure
    passes = store.redis.xrange(store.key("sw", "tick:passes"))
    assert len(passes) == 1
    record = json.loads(passes[0][1]["record"])
    assert record["start_ms"] <= record["end_ms"]
    assert record["wall_s"] >= 0
    assert record["agent_count"] == 0
    assert record["outcome"] == ("success" if outcome == "caught" else outcome)
    expected = [] if outcome == "success" else ["launch"]
    if outcome in ("error", "stopped"):
        expected.append("run_tick")
    assert record["failed_steps"] == expected
    assert "private message" not in passes[0][1]["record"]
    steps = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:steps"))]
    assert [row["step"] for row in steps] == ["launch", "run_tick"]
    assert all(row["pass_id"] == record["pass_id"] for row in steps)


def test_pass_records_exact_clocks_active_agents_and_cap() -> None:
    from types import SimpleNamespace

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agents = [SimpleNamespace(state="working"), SimpleNamespace(state="idle"), SimpleNamespace(state="finished")]
    with (
        patch.object(timing.time, "time_ns", side_effect=[1000000000, 3000000000]),
        patch.object(timing.time, "perf_counter", side_effect=[2.0, 8.0]),
        patch.object(timing, "uuid4", return_value=SimpleNamespace(hex="identity")),
        patch.object(store, "agents", return_value=agents) as listing,
        patch.object(store.redis, "xadd", wraps=store.redis.xadd) as append,
        timing.pass_record(store, "sw"),
    ):
        current = timing.PASS.get()
        assert current is not None
        assert current["pass_id"] == "identity"
    listing.assert_called_once_with("sw")
    append.assert_called_once_with(
        store.key("sw", "tick:passes"),
        {
            "record": json.dumps(
                {
                    "pass_id": "identity",
                    "start_ms": 1000,
                    "failed_steps": [],
                    "outcome": "success",
                    "end_ms": 3000,
                    "wall_s": 6.0,
                    "agent_count": 2,
                }
            )
        },
        maxlen=50000,
        approximate=False,
    )
    assert timing.PASS.get() is None


def test_record_storage_failure_is_reported_without_masking_the_tick(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.storage.errors import StoreGone
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    with patch.object(store.redis, "xadd", side_effect=StoreGone("private connection details")):
        timing.append_record(store, "sw", "tick:steps", {"value": 1})
    assert (
        capsys.readouterr().err
        == json.dumps({"event": "swarm_tick_record_failed", "slug": "sw", "stream": "tick:steps"}) + "\n"
    )
    with patch.object(store, "agents", side_effect=StoreGone("private connection details")):
        timing.finish_pass(store, "sw", {})
    assert (
        capsys.readouterr().err
        == json.dumps({"event": "swarm_tick_record_failed", "slug": "sw", "stream": "tick:passes"}) + "\n"
    )


@pytest.mark.feature("swarm-tick-pass-errors")
def test_a_pass_error_is_read_back_from_the_store_after_a_controller_restart() -> None:
    from scripts.swarm import tick_report
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble, StoreServer

    server = StoreServer()
    store = RedisStore(StoreDouble(server))

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        raise RuntimeError("ledger refused the pass")

    with pytest.raises(RuntimeError):
        run_tick(store, "sw")
    record = json.loads(store.redis.xrange(store.key("sw", "tick:passes"))[0][1]["record"])
    restarted = RedisStore(StoreDouble(server))
    (kept,) = tick_report.read(restarted, "sw", 10)["pass_errors"]
    assert (kept["pass_id"], kept["end_ms"]) == (record["pass_id"], record["end_ms"])
    assert (kept["error"], kept["step"]) == ("RuntimeError: ledger refused the pass", "run_tick")


@pytest.mark.feature("swarm-tick-pass-errors")
def test_a_pass_ended_by_a_held_step_failure_keeps_its_pass_error_off_the_pass_row() -> None:
    from scripts.swarm.store import RedisStore
    from scripts.tick.steps import host
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    held = ValueError("ledger answered 503")
    with timing.tick("sw", store), timing.pass_record(store, "sw"):
        assert host.end_held({"raised": held}) == ["pass failed: a step raised ValueError: ledger answered 503"]
    passes = store.redis.xrange(store.key("sw", "tick:passes"))
    record = json.loads(passes[0][1]["record"])
    assert record["outcome"] == "error"
    assert "ledger answered 503" not in passes[0][1]["record"]
    assert timing.pass_errors(store, "sw") == [
        {
            "pass_id": record["pass_id"],
            "end_ms": record["end_ms"],
            "error": "ValueError: ledger answered 503",
            "step": "run_tick",
            "call": "",
        }
    ]


@pytest.mark.feature("swarm-tick-pass-errors")
def test_pass_errors_keep_only_the_newest_within_their_bound() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str, number: int) -> list[str]:
        raise ValueError(f"pass {number}")

    for number in range(timing.PASS_ERRORS_KEPT + 2):
        with pytest.raises(ValueError):
            run_tick(store, "sw", number)
    kept = timing.pass_errors(store, "sw")
    assert len(kept) == timing.PASS_ERRORS_KEPT
    assert kept[0]["error"] == f"ValueError: pass {timing.PASS_ERRORS_KEPT + 1}"
    assert kept[-1]["error"] == "ValueError: pass 2"


@pytest.mark.feature("swarm-tick-pass-errors")
@pytest.mark.parametrize("outcome", ["success", "stopped"])
def test_a_pass_that_ends_without_an_error_keeps_no_pass_error(outcome: str) -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        if outcome == "stopped":
            raise tick_stop.Stopped()
        return []

    try:
        run_tick(store, "sw")
    except tick_stop.Stopped:
        pass
    assert timing.pass_errors(store, "sw") == []


@pytest.mark.feature("swarm-tick-pass-errors")
def test_a_long_pass_error_is_cut_to_its_bound() -> None:
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        raise ValueError("x" * (timing.PASS_ERROR_CHARS * 2))

    with pytest.raises(ValueError):
        run_tick(store, "sw")
    assert len(timing.pass_errors(store, "sw")[0]["error"]) == timing.PASS_ERROR_CHARS


@pytest.mark.feature("swarm-tick-pass-errors")
def test_a_refused_pass_error_write_is_journalled(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.storage.errors import StoreError

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise StoreError("down")

    store = SimpleNamespace(key=lambda slug, name: f"{slug}:{name}", redis=SimpleNamespace(lpush=refuse, lrange=refuse))
    timing.pass_error(store, "sw", {"pass_id": "p", "end_ms": 1, "error": "boom"})
    assert (
        capsys.readouterr().err
        == json.dumps({"event": "swarm_tick_record_failed", "slug": "sw", "stream": "tick:pass-errors"}) + "\n"
    )
    assert timing.pass_errors(store, "sw") == []
