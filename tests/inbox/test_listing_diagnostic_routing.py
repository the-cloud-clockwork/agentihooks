import asyncio
import io
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from nats.errors import TimeoutError as BusTimeout

from hooks import common
from scripts.inbox import records
from scripts.inbox.records import Record
from scripts.swarm import hook_process
from tests.inbox.test_records_wait import NEWEST, Clock, Connection, frozen, read

pytestmark = pytest.mark.feature("record-listing-command-silence")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    monkeypatch.setattr(hook_process, "active", False)
    return frozen(monkeypatch)


@pytest.fixture
def hook_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "hooks.log"
    monkeypatch.setattr(common, "LOG_ENABLED", True)
    monkeypatch.setattr(common, "LOG_FILE", str(path))
    return path


@pytest.mark.feature("record-listing-command-silence")
def test_a_pause_of_other_code_in_the_process_leaves_the_clock_of_a_read(clock: Clock) -> None:
    asyncio.run(asyncio.sleep(0.001))
    assert (clock.now, clock.pauses) == (0.0, [])


@pytest.mark.feature("record-listing-command-silence")
@pytest.mark.parametrize("seconds", [0.0, 2.0])
def test_empty_group_emits_no_diagnostic_even_when_slow(
    clock: Clock,
    hook_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    seconds: float,
) -> None:
    connection = Connection(clock, [(0.0, NEWEST)])

    async def empty(timeout: float) -> SimpleNamespace:
        clock.now = seconds
        return SimpleNamespace(data=b"", headers={"Status": "404"})

    monkeypatch.setattr(connection, "next_msg", empty)
    assert read(connection, ["a", "b"]) == (
        {"a": Record(b"leader", NEWEST), "b": Record(b"leader", NEWEST)},
        False,
    )
    assert not [row for row in caplog.messages if row.startswith("record-listing-answer ")]
    assert not hook_log.exists()
    assert list(connection.messages) == []


@pytest.mark.feature("record-listing-command-silence")
@pytest.mark.parametrize("service", [False, True])
@pytest.mark.parametrize("outcome", ["slow", "status", "timeout"])
def test_listing_diagnostics_use_service_or_hook_log_without_command_output(
    clock: Clock,
    hook_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    service: bool,
    outcome: str,
) -> None:
    logger = logging.getLogger(records.__name__)
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", service)
    connection = Connection(clock, [(0.0, NEWEST)])
    next_msg = connection.next_msg
    timeouts: list[float] = []

    async def reply(timeout: float) -> SimpleNamespace:
        timeouts.append(timeout)
        if outcome == "timeout":
            raise BusTimeout
        if outcome == "status":
            return SimpleNamespace(data=b"private", headers={"Status": "503"})
        clock.now += 2 / 3
        return await next_msg(timeout)

    monkeypatch.setattr(connection, "next_msg", reply)
    if outcome == "timeout":
        with pytest.raises(BusTimeout):
            read(connection, ["private-a", "private-b"])
    else:
        result, one = read(connection, ["private-a", "private-b"])
        assert one is (outcome == "slow")
        assert set(result) == {"private-a", "private-b"}
    captured = capsys.readouterr()
    assert captured.out == captured.err == ""
    if service:
        lines = [row for row in caplog.messages if row.startswith("record-listing-answer ")]
        assert len(lines) == 1
        report = json.loads(lines[0].removeprefix("record-listing-answer "))
        assert not hook_log.exists()
    else:
        entries = [json.loads(row) for row in hook_log.read_text().splitlines()]
        assert len(entries) == 1
        assert entries[0]["message"] == "record-listing-answer"
        report = entries[0]["payload"]
    assert set(report) == {
        "stream",
        "reply",
        "subjects",
        "requested_at",
        "published_at",
        "last_reply_at",
        "finished_at",
        "wall_ms",
        "replies",
        "last_sequence",
        "last_status",
        "phase",
        "outcome",
    }
    assert report["stream"] == "KV_proof"
    assert report["reply"] == connection.subject
    assert report["subjects"] == 3
    assert report["wall_ms"] == pytest.approx(2000 if outcome == "slow" else 0)
    assert report["replies"] == (3 if outcome == "slow" else 1 if outcome == "status" else 0)
    assert report["last_sequence"] == (2 if outcome == "slow" else 0)
    assert report["last_status"] == ("204" if outcome == "slow" else "503" if outcome == "status" else None)
    assert report["phase"] == {"slow": "complete", "status": "status", "timeout": "reply"}[outcome]
    assert report["outcome"] == {"slow": "returned", "status": "status", "timeout": "TimeoutError"}[outcome]
    assert "private" not in json.dumps(report)
    assert timeouts and set(timeouts) == {5.0}
    assert list(connection.messages) == []


@pytest.mark.feature("record-listing-refusal-silence")
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("warning", [False, True])
@pytest.mark.parametrize("outcome", ["slow", "status", "timeout"])
def test_listing_diagnostic_stays_in_hook_log_during_guard_refusal(
    clock: Clock,
    hook_log: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stream: str,
    warning: bool,
    outcome: str,
) -> None:
    from hooks import hook_manager
    from hooks.context import claim_fence, swarm_pin
    from hooks.observability import token_monitor

    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.setattr(hook_process, "active", False)
    monkeypatch.setattr(hook_manager.presence, "mark", lambda payload: None)
    monkeypatch.setattr(hook_manager, "_recover_reinstall", lambda: None)
    monkeypatch.setattr(token_monitor, "record_lifecycle_context", lambda payload: None)
    monkeypatch.setattr(swarm_pin, "unpin", lambda: None)
    monkeypatch.setattr(hook_manager.otel, "flush", lambda: None)
    monkeypatch.setattr(logging.getLogger(), "handlers", [logging.StreamHandler(getattr(sys, stream))])
    logger = logging.getLogger(records.__name__)
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", True)
    connection = Connection(clock, [(0.0, NEWEST)])
    next_msg = connection.next_msg

    async def reply(timeout: float) -> SimpleNamespace:
        if outcome == "timeout":
            raise BusTimeout
        if outcome == "status":
            return SimpleNamespace(data=b"", headers={"Status": "503"})
        clock.now += 2 / 3
        return await next_msg(timeout)

    monkeypatch.setattr(connection, "next_msg", reply)
    reason = "BLOCKED: this guard refused the tool call."

    def guard(payload: dict[str, object]) -> None:
        if outcome == "timeout":
            with pytest.raises(BusTimeout):
                read(connection, ["private-a", "private-b"])
        else:
            read(connection, ["private-a", "private-b"])
        if warning:
            logger.warning("unrelated warning")
        raise hook_manager.BlockAction(reason)

    def leave(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(claim_fence, "enforce", guard)
    monkeypatch.setattr(hook_manager, "leave", leave)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "session_id": "listing-refusal"})
        ),
    )
    with pytest.raises(SystemExit) as stopped:
        hook_manager.main()
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    extra = "unrelated warning\n" if warning else ""
    assert captured.out == (extra if stream == "stdout" else "")
    assert captured.err == (extra if stream == "stderr" else "") + reason + "\n"
    entries = [json.loads(row) for row in hook_log.read_text().splitlines()]
    [report] = [entry["payload"] for entry in entries if entry["message"] == "record-listing-answer"]
    assert report["stream"] == "KV_proof"
    assert report["outcome"] == {"slow": "returned", "status": "status", "timeout": "TimeoutError"}[outcome]
    assert report["phase"] == {"slow": "complete", "status": "status", "timeout": "reply"}[outcome]
    assert report["wall_ms"] == pytest.approx(2000 if outcome == "slow" else 0)
    assert "private" not in json.dumps(report)
