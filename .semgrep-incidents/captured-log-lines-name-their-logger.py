import logging

import pytest

LOGGER = "scripts.module"


def test_every_line_is_compared(caplog: pytest.LogCaptureFixture) -> None:
    # ruleid: captured-log-lines-name-their-logger
    assert caplog.record_tuples == [(LOGGER, logging.WARNING, "late")]
    # ruleid: captured-log-lines-name-their-logger
    assert caplog.messages == ["late"]
    # ruleid: captured-log-lines-name-their-logger
    assert caplog.records == []
    # ruleid: captured-log-lines-name-their-logger
    assert [] == caplog.records
    # ruleid: captured-log-lines-name-their-logger
    assert not caplog.records
    # ruleid: captured-log-lines-name-their-logger
    assert caplog.text == ""


def test_every_line_is_counted_or_indexed(caplog: pytest.LogCaptureFixture) -> None:
    # ruleid: captured-log-lines-name-their-logger
    assert len(caplog.records) == 1
    # ruleid: captured-log-lines-name-their-logger
    assert caplog.messages[1:] == ["late"]
    # ruleid: captured-log-lines-name-their-logger
    record = caplog.records[-1]
    assert record.name == LOGGER


def test_every_line_is_unpacked(caplog: pytest.LogCaptureFixture) -> None:
    # ruleid: captured-log-lines-name-their-logger
    [record] = caplog.records
    # ruleid: captured-log-lines-name-their-logger
    (message,) = caplog.messages
    assert record.getMessage() == message


def test_a_value_of_every_line_is_compared(caplog: pytest.LogCaptureFixture) -> None:
    # ruleid: captured-log-lines-name-their-logger
    assert [record.getMessage() for record in caplog.records] == ["late"]
    # ruleid: captured-log-lines-name-their-logger
    assert [(record.name, record.getMessage()) for record in caplog.records] == [(LOGGER, "late")]
    # ruleid: captured-log-lines-name-their-logger
    assert [record.getMessage() for record in caplog.records if record.name != "asyncio"] == ["late"]
    # ruleid: captured-log-lines-name-their-logger
    assert [record.getMessage() for record in caplog.records if record.levelno > logging.INFO] == ["late"]
    # ruleid: captured-log-lines-name-their-logger
    assert [record.getMessage() for record in caplog.records if record.args[0] == "late"] == ["late"]


def test_a_value_of_every_line_is_compared_later(caplog: pytest.LogCaptureFixture) -> None:
    # ruleid: captured-log-lines-name-their-logger
    logged = [record.getMessage() for record in caplog.records]
    assert logged == ["late"]


def test_the_lines_of_one_logger_are_compared(caplog: pytest.LogCaptureFixture) -> None:
    # ok: captured-log-lines-name-their-logger
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == ["late"]
    # ok: captured-log-lines-name-their-logger
    assert [line for line in caplog.record_tuples if line[0] == LOGGER] == [(LOGGER, logging.WARNING, "late")]
    # ok: captured-log-lines-name-their-logger
    assert [record.msg for record in caplog.records if record.name in (LOGGER, "scripts.other")] == ["late"]
    # ok: captured-log-lines-name-their-logger
    assert [record.msg for record in caplog.records if record.name.startswith("nats")] == ["late"]
    # ok: captured-log-lines-name-their-logger
    [record] = [record for record in caplog.records if record.name == LOGGER]
    assert record.getMessage() == "late"


def test_one_line_is_looked_for(caplog: pytest.LogCaptureFixture) -> None:
    # ok: captured-log-lines-name-their-logger
    assert "late" in caplog.text
    # ok: captured-log-lines-name-their-logger
    assert "late" in [record.getMessage() for record in caplog.records]
    # ok: captured-log-lines-name-their-logger
    assert caplog.text.count("late") == 1
    # ok: captured-log-lines-name-their-logger
    assert "secret" not in caplog.text
