import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from nats.errors import TimeoutError as BusTimeout

from hooks import common
from scripts.inbox import records
from scripts.inbox.records import Record
from tests.inbox.test_records_wait import NEWEST, Clock, Connection, read

pytestmark = pytest.mark.feature("record-listing-command-silence")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(records, "time", found)
    monkeypatch.setattr(asyncio, "sleep", found.sleep)
    return found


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
