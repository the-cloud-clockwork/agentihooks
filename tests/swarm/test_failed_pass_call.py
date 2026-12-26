"""Every failed tick pass records the step that ended it and the call that step waited for."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nats import errors
from nats.js import JetStreamContext

from scripts.events.nats import _Loop
from scripts.storage.errors import StoreError, StoreSilent
from scripts.swarm import outage, timing
from scripts.swarm.store import RedisStore
from scripts.tick.steps.common import skip_refused
from scripts.tick.steps.host import end_held

pytestmark = pytest.mark.unit

HERE = "tests/swarm/test_failed_pass_call.py"
STEP = f"{__name__}._ask_the_stream"
CALL = f"{HERE}:{{line}} _ask_the_stream, waiting on nats.js.manager.JetStreamManager.stream_info"


def _ask_the_stream() -> None:
    """Ask a silent message server for a stream over the bus loop the swarm uses."""
    server: Any = SimpleNamespace(request=AsyncMock(side_effect=errors.TimeoutError))
    loop = _Loop()
    try:
        loop.run(JetStreamContext(server).stream_info("EVENTS"))
    finally:
        loop.close()


def _call() -> str:
    lines = Path(__file__).read_text().splitlines()
    return CALL.format(line=next(n for n, text in enumerate(lines, 1) if "loop.run(" in text))


@contextmanager
def _translated() -> Generator[None, None, None]:
    try:
        yield
    except errors.TimeoutError as error:
        raise StoreSilent(f"nats did not answer: {error}") from error


def _silent_store() -> None:
    with _translated():
        _ask_the_stream()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> RedisStore:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(outage, "HOME", tmp_path)
    return RedisStore(StoreDouble())


def _row(store: RedisStore) -> dict[str, Any]:
    row: dict[str, Any] = json.loads(store.redis.xrange(store.key("sw", "tick:passes"))[0][1]["record"])
    return row


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_a_pass_ended_by_a_held_step_names_the_step_and_the_call_it_waited_for(store: RedisStore) -> None:
    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        box: dict[str, Any] = {}
        try:
            timing.call(_ask_the_stream)
        except errors.TimeoutError as exc:
            box["raised"] = exc
        return end_held(box)

    run_tick(store, "sw")
    (error,) = timing.pass_errors(store, "sw")
    assert (error["error"], error["step"], error["call"]) == ("TimeoutError: nats: timeout", STEP, _call())
    assert not {"step", "call"} & set(_row(store))


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_a_pass_the_outage_guard_ends_is_a_failed_pass_that_names_its_step_and_call(store: RedisStore) -> None:
    @timing.instrument_tick
    @outage.guard_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        timing.call(_silent_store)
        return []

    assert run_tick(store, "sw") == ["Redis operation failed: StoreSilent"]
    assert _row(store)["outcome"] == "error"
    (error,) = timing.pass_errors(store, "sw")
    assert error["error"] == "StoreSilent: nats did not answer: nats: timeout"
    assert (error["step"], error["call"]) == (f"{__name__}._silent_store", _call())


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_an_error_that_is_its_own_cause_still_names_its_call() -> None:
    with pytest.raises(errors.TimeoutError) as caught:
        _ask_the_stream()
    caught.value.__cause__ = caught.value
    assert timing.ended_by(caught.value) == {"step": "", "call": _call()}


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_a_pass_refused_by_the_ping_names_the_pass_itself_and_the_ping(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ping() -> None:
        raise StoreSilent("no answer")

    @timing.instrument_tick
    @outage.guard_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        raise AssertionError("a pass ran on a store that did not answer")

    monkeypatch.setattr(store.redis, "ping", ping)
    assert run_tick(store, "sw") == ["Redis ping check failed: StoreSilent"]
    (error,) = timing.pass_errors(store, "sw")
    assert error["step"] == "run_tick"
    assert error["call"].startswith(HERE)
    assert error["call"].endswith(" ping")


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_the_step_named_is_the_innermost_one_that_reports_and_never_a_call_timed_inside_it(store: RedisStore) -> None:
    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        with timing.step("reap"), timing.step("verify"):
            timing.timed(_ask_the_stream)
        return []

    with pytest.raises(errors.TimeoutError):
        run_tick(store, "sw")
    assert timing.pass_errors(store, "sw")[0]["step"] == "verify"


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_a_failed_pass_names_its_step_and_call_in_the_log_when_the_store_takes_no_record(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise StoreError("down")

    monkeypatch.setattr(store.redis, "lpush", refuse)
    monkeypatch.setattr(store.redis, "xadd", refuse)

    @timing.instrument_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        timing.call(_ask_the_stream)
        return []

    with pytest.raises(errors.TimeoutError):
        run_tick(store, "sw")
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    (line,) = [line for line in lines if line["event"] == "swarm_tick_pass_failed"]
    assert (line["slug"], line["step"], line["call"]) == ("sw", STEP, _call())


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_a_step_that_is_safe_to_skip_leaves_its_pass_a_success_with_no_pass_error(store: RedisStore) -> None:
    @timing.instrument_tick
    @outage.guard_tick
    def run_tick(actual: RedisStore, slug: str) -> list[str]:
        return skip_refused(_silent_store)

    assert run_tick(store, "sw") == [f"skipped {__name__}._silent_store: its Redis read timed out"]
    assert _row(store)["outcome"] == "success"
    assert timing.pass_errors(store, "sw") == []


@pytest.mark.feature("swarm-tick-failed-pass-call")
def test_the_tick_report_prints_the_step_and_the_call_and_reads_an_older_entry(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm import tick_report

    old = {"pass_id": "old", "end_ms": 1794377295000, "error": "TimeoutError: nats: timeout"}
    timing.pass_error(store, "sw", old)
    timing.pass_error(store, "sw", {**old, "pass_id": "new", "step": "verify", "call": "scripts/a.py:1 ask"})
    tick_report.command(store, SimpleNamespace(slug="sw", passes=1))  # pyright: ignore[reportArgumentType]
    out = capsys.readouterr().out
    assert "new  2026-11-11T06:08:15Z  TimeoutError: nats: timeout  step verify  call scripts/a.py:1 ask\n" in out
    assert "old  2026-11-11T06:08:15Z  TimeoutError: nats: timeout\n" in out


@pytest.mark.feature("swarm-tick-failed-pass-call")
@pytest.mark.parametrize("fault", ["", "open not translated", "pass not marked", "no call"])
def test_the_registered_check_fails_once_the_open_or_the_record_goes_back(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import failed_pass_call
    from scripts.hub import reconciler
    from scripts.swarm import fresh_proof

    if fault == "open not translated":
        monkeypatch.setattr(reconciler, "StoreSilent", RuntimeError)
    if fault == "pass not marked":
        monkeypatch.setattr(timing, "pass_failed", lambda exc: None)
    if fault == "no call":
        monkeypatch.setattr(timing, "_call", lambda exc: "")
    assert fresh_proof.CHECKS["failed-pass-names-call"] is failed_pass_call.named
    assert fresh_proof._observe("failed-pass-names-call") is not bool(fault)
