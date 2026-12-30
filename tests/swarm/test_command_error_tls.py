from __future__ import annotations

import asyncio
import logging

import pytest

from scripts.feature_checks import command_error_last

pytestmark = pytest.mark.unit


@pytest.mark.feature("command-ends-with-its-error")
def test_upgraded_connection_emits_the_exact_warning_before_filtering(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("asyncio")
    monkeypatch.setattr(logger, "filters", [])
    with caplog.at_level(logging.WARNING, logger="asyncio"):
        asyncio.run(command_error_last._end_upgraded_connection())
    assert [record.getMessage() for record in caplog.records if record.name == "asyncio"] == [
        "returning true from eof_received() has no effect when using ssl"
    ]
