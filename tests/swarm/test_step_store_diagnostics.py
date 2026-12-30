import json
from contextvars import Context
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import store_calls
from scripts.inbox.records import Records
from scripts.swarm import timing

pytestmark = pytest.mark.unit


def _read_wait(clock: list[float], seconds: float, value: str = "") -> str:
    with store_calls.request():
        clock[0] += seconds
        return value


def _read_history(clock: list[float], seconds: float) -> None:
    with store_calls.request():
        clock[0] += seconds


def _wait_from_records(records: Records) -> None:
    records.get("private key")


@pytest.mark.feature("swarm-tick-store-calls")
def test_request_names_the_domain_caller_above_the_record_transport(clock: list[float]) -> None:
    def run(call: Any) -> tuple[list[None], bool]:
        call.close()
        clock[0] += 0.1
        return [None], True

    records = Records(SimpleNamespace(_config=SimpleNamespace(credentials=None)), "proof", run)
    count = store_calls.Count(trace=True)
    with store_calls.into(count):
        _wait_from_records(records)
    assert count.calls == 1
    assert count.slowest[0] == f"{__name__}._wait_from_records"
    assert count.slowest[1] == pytest.approx(0.1)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    held = [0.0]
    monkeypatch.setattr(store_calls.time, "perf_counter", lambda: held[0])
    return held


@pytest.mark.feature("swarm-tick-store-calls")
def test_slowest_request_is_individual_and_functions_count_every_request(clock: list[float]) -> None:
    count = store_calls.Count(trace=True)
    with store_calls.into(count):
        _read_wait(clock, 0.4)
        for _ in range(3):
            _read_history(clock, 0.2)
    assert count.calls == 4
    assert count.seconds == pytest.approx(1.0)
    assert count.functions[f"{__name__}._read_wait"] == pytest.approx((0.4, 1))
    assert count.functions[f"{__name__}._read_history"] == pytest.approx((0.6, 3))
    assert count.slowest[0] == f"{__name__}._read_wait"
    assert count.slowest[1] == pytest.approx(0.4)


@pytest.mark.feature("swarm-tick-store-calls")
def test_nested_and_joined_counts_keep_their_requests_and_longest_call(clock: list[float]) -> None:
    outer = store_calls.Count(trace=True)
    inner = store_calls.Count(outer)
    joined = store_calls.Count(trace=True)
    with store_calls.into(inner):
        _read_wait(clock, 0.2)
    with store_calls.into(joined):
        _read_history(clock, 0.5)
    outer.join(joined)
    assert (inner.calls, outer.calls) == (1, 2)
    assert outer.seconds == pytest.approx(0.7)
    assert outer.functions[f"{__name__}._read_wait"] == pytest.approx((0.2, 1))
    assert outer.functions[f"{__name__}._read_history"] == pytest.approx((0.5, 1))
    assert outer.slowest == joined.slowest


@pytest.mark.feature("swarm-tick-store-calls")
def test_failed_request_is_named_and_an_unrelated_context_is_not_counted(clock: list[float]) -> None:
    count = store_calls.Count(trace=True)
    with store_calls.into(count):
        with pytest.raises(ValueError), store_calls.request():
            clock[0] += 0.25
            raise ValueError("a request failed")
        Context().run(_read_history, clock, 0.5)
    assert store_calls.CURRENT.get() is None
    assert count.calls == 1
    assert count.slowest[0].endswith("test_failed_request_is_named_and_an_unrelated_context_is_not_counted")
    assert count.slowest[1] == pytest.approx(0.25)


@pytest.mark.parametrize("step", ["long waits", "seat crons"])
@pytest.mark.feature("swarm-tick-store-calls")
def test_selected_step_logs_function_counts_and_slowest_milliseconds_without_values(
    capsys: pytest.CaptureFixture[str], clock: list[float], step: str
) -> None:
    with timing.tick("sw"), timing.step(step):
        assert _read_wait(clock, 0.4, "private wait contents") == "private wait contents"
        for _ in range(3):
            _read_history(clock, 0.2)
    output = capsys.readouterr().err
    row = next(json.loads(line) for line in output.splitlines() if json.loads(line).get("phase") == "finished")
    assert row["store_calls"] == 4
    assert sum(part["calls"] for part in row["store_functions"].values()) == 4
    assert row["store_slowest"]["function"] == f"{__name__}._read_wait"
    assert row["store_slowest"]["milliseconds"] == pytest.approx(400)
    assert "private wait contents" not in output
    assert "store_parts" not in row


@pytest.mark.feature("swarm-tick-store-calls")
def test_unselected_steps_do_not_capture_functions_or_gain_fields(
    capsys: pytest.CaptureFixture[str], clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> str:
        raise AssertionError("unselected steps must not walk frames")

    monkeypatch.setattr(store_calls, "_caller", refuse)
    with timing.tick("sw"), timing.step("other"):
        _read_wait(clock, 0.4)
    row = next(
        json.loads(line) for line in capsys.readouterr().err.splitlines() if json.loads(line).get("phase") == "finished"
    )
    assert row["store_calls"] == 1
    assert "store_slowest" not in row
    assert "store_functions" not in row
    assert "store_parts" not in row
