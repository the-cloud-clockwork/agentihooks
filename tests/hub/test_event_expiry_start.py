import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from nats.js import JetStreamContext

from scripts.events import nats
from scripts.events.config import BusConfig
from scripts.events.subjects import stream_name
from scripts.hub import runner
from tests.events.test_nats_event_expiry import _info, _Page

pytestmark = pytest.mark.unit


@pytest.mark.feature("handled-events-expire")
def test_hub_names_a_failed_stream_and_becomes_ready(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ended = _info(stream_name("ended", "EVENTS"))
    js = Mock(
        streams_info_iterator=AsyncMock(return_value=_Page([ended], 1)),
        update_stream=AsyncMock(side_effect=RuntimeError("refused")),
    )
    bus = object.__new__(nats.NatsBus)
    bus._js = cast(JetStreamContext, js)
    bus._config = BusConfig()
    bus._loop = Mock(run=asyncio.run)
    bus.open_swarms = Mock(return_value={})
    ready = tmp_path / "serving"
    runner.report_ready(bus, str(ready))
    assert ready.exists()
    assert ended.config.name in caplog.text
    assert "refused" in caplog.text
    js.update_stream.assert_awaited_once()


@pytest.mark.feature("handled-events-expire")
def test_hub_inventory_failure_does_not_prevent_readiness(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    bus = object.__new__(nats.NatsBus)
    bus._js = cast(JetStreamContext, Mock(streams_info_iterator=AsyncMock(side_effect=RuntimeError("no inventory"))))
    bus._config = BusConfig()
    bus._loop = Mock(run=asyncio.run)
    bus.open_swarms = Mock(return_value={})
    ready = tmp_path / "serving"
    runner.report_ready(bus, str(ready))
    assert ready.exists()
    assert "no inventory" in caplog.text
