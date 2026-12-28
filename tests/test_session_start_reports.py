import pickle
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import fresh_receipt, hive_join
from scripts.swarm import store
from tests.test_hive_join_hook import _root_session
from tests.test_hook_manager import quiet_session_start as quiet_session_start


@pytest.fixture
def reports(
    quiet_session_start: None, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]]:
    jobs = []

    def fork(func: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        if kwargs.pop("task_name", "") == "session-start-reports":
            kwargs.pop("timeout_sec", None)
            jobs.append(pickle.loads(pickle.dumps((func, args, kwargs))))

    monkeypatch.setattr("hooks._async.fork_and_call", fork)
    for name in (
        "_herdr_resume",
        "_swarm_ledger",
        "_request_trace_flush",
        "_register_broadcast_session",
        "_start_documentation_session",
    ):
        monkeypatch.setattr(hook_manager, name, lambda *args: None)
    return jobs


def finish(jobs: list[tuple[Callable[..., Any], tuple[Any, ...], dict[str, Any]]]) -> None:
    assert len(jobs) == 1
    func, args, kwargs = jobs.pop()
    func(*args, **kwargs)


@pytest.mark.wall_clock
@pytest.mark.parametrize("slow_report", ["join", "receipt"])
@pytest.mark.feature("session-start-background-reports")
def test_a_slow_store_does_not_hold_session_start(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, slow_report: str
) -> None:
    released = Event()
    calls = []

    def connect() -> None:
        calls.append(slow_report)
        released.wait(10)
        raise store.Unreachable("store unavailable")

    monkeypatch.setattr(store, "connect", connect)
    monkeypatch.setattr(hive_join, "run", lambda *args: store.connect() if slow_report == "join" else None)
    monkeypatch.setattr(
        fresh_receipt, "run", lambda *args, **kwargs: store.connect() if slow_report == "receipt" else []
    )
    started = time.monotonic()
    hook_manager.on_session_start({"session_id": "slow", "source": "startup", "cwd": str(tmp_path)})
    elapsed = time.monotonic() - started
    released.set()
    assert elapsed < 1
    assert calls == []
    finish(reports)
    assert calls == [slow_report]


@pytest.mark.feature("session-start-background-reports")
def test_a_delayed_report_keeps_the_parent_start_and_join_precedes_receipt(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = [1234.0]
    seen = []
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(hive_join, "run", lambda *args: seen.append("join"))
    monkeypatch.setattr(fresh_receipt, "_record", lambda *args: seen.append(args) or [])
    hook_manager.on_session_start({"session_id": "original", "source": "startup", "cwd": str(tmp_path)})
    assert seen == []
    now[0] += 300
    finish(reports)
    assert seen == ["join", ("original", "startup", 1234000)]


@pytest.mark.feature("session-start-background-reports")
def test_background_errors_reach_the_hook_log_and_both_reports_are_attempted(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logged = []

    def broken_join(*args: Any) -> None:
        raise RuntimeError("private store details")

    def broken_receipt(*args: Any, **kwargs: Any) -> list[Any]:
        raise ValueError("private receipt details")

    monkeypatch.setattr(hive_join, "run", broken_join)
    monkeypatch.setattr(fresh_receipt, "run", broken_receipt)
    hook_manager.on_session_start({"session_id": "errors", "source": "startup", "cwd": str(tmp_path)})
    monkeypatch.setattr(hook_manager, "log", lambda *args: logged.append(args))
    finish(reports)
    assert logged == [
        ("hive join report failed", {"error": "RuntimeError"}),
        ("fresh session receipt failed", {"error": "ValueError"}),
    ]


@pytest.mark.feature("session-start-background-reports")
def test_a_background_join_keeps_the_required_miss_named_and_failed(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    missing = join_report.REQUIRED[0]
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    checks[missing] = False
    monkeypatch.setattr(join_checks, "startup", lambda *args: checks)
    monkeypatch.setattr(fresh_receipt, "run", lambda *args, **kwargs: [])
    hook_manager.on_session_start(payload)
    assert join_report.read(client.redis, agent) == {}
    finish(reports)
    report = join_report.read(client.redis, agent)
    assert report["session_id"] == payload["session_id"]
    assert report["agent"] == agent.name
    assert report["grade"] == "failed"
    assert report["misses"] == {missing: {"required": True}}


@pytest.mark.feature("session-start-background-reports")
def test_a_session_ended_during_background_checks_stays_ended(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)

    def startup(*args: Any) -> dict[Any, bool]:
        hive_join.run({**payload, "reason": "logout", "exit_status": 0}, "end")
        return dict(checks)

    monkeypatch.setattr(join_checks, "startup", startup)
    monkeypatch.setattr(fresh_receipt, "run", lambda *args, **kwargs: [])
    hook_manager.on_session_start(payload)
    finish(reports)
    report = join_report.read(client.redis, agent)
    assert report["status"] == 0
    assert report["exit_reason"] == "logout"


@pytest.mark.feature("session-start-background-reports")
def test_a_delayed_background_join_does_not_replace_a_newer_session(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    now = [1234.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(join_checks, "startup", lambda *args: dict.fromkeys(join_report.REQUIRED, True))
    monkeypatch.setattr(fresh_receipt, "run", lambda *args, **kwargs: [])
    hook_manager.on_session_start(payload)
    now[0] += 60
    hive_join.run({**payload, "session_id": "newer"}, "start")
    finish(reports)
    assert join_report.read(client.redis, agent)["session_id"] == "newer"


@pytest.mark.feature("session-start-background-reports")
def test_a_newer_join_wins_even_between_an_older_read_and_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_report

    client, agent, _ = _root_session(monkeypatch, tmp_path)
    original_read = join_report.read
    interleaved = False

    def read(redis: Any, found: Any) -> dict[str, Any]:
        nonlocal interleaved
        previous = original_read(redis, found)
        if not interleaved:
            interleaved = True
            join_report.start(client.redis, "sw", agent, "newer", {}, {}, 2000)
        return previous

    monkeypatch.setattr(join_report, "read", read)
    result = join_report.start(client.redis, "sw", agent, "older", {}, {}, 1000)
    assert result["session_id"] == "newer"
    assert original_read(client.redis, agent)["session_id"] == "newer"


@pytest.mark.feature("session-start-background-reports")
def test_a_tool_does_not_repeat_pending_background_join_checks(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    checked = []
    monkeypatch.setattr(
        join_checks, "startup", lambda *args: checked.append(True) or dict.fromkeys(join_report.REQUIRED, True)
    )
    monkeypatch.setattr(fresh_receipt, "run", lambda *args, **kwargs: [])
    hook_manager.on_session_start(payload)
    hive_join.run(payload, "tool")
    assert checked == []
    finish(reports)
    hive_join.run(payload, "tool")
    assert checked == [True]
    assert join_report.read(client.redis, agent)["session_id"] == payload["session_id"]


@pytest.mark.feature("session-start-background-reports")
def test_a_dead_background_worker_does_not_hold_tool_recovery_forever(
    reports: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import join_checks, join_report

    client, agent, payload = _root_session(monkeypatch, tmp_path)
    now = [time.time()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(join_checks, "startup", lambda *args: dict.fromkeys(join_report.REQUIRED, True))
    hook_manager.on_session_start(payload)
    hive_join.run(payload, "tool")
    assert join_report.read(client.redis, agent) == {}
    now[0] += 61
    hive_join.run(payload, "tool")
    assert join_report.read(client.redis, agent)["session_id"] == payload["session_id"]
