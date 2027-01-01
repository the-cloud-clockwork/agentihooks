import asyncio
import time
from typing import Any

import pytest
from nats.js.errors import ServerError

from scripts.events.nats import Refusals
from scripts.tick import engine
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Result
from tests.tick.test_engine import FakeStep, View

pytestmark = pytest.mark.unit


@pytest.mark.feature("pass-survives-server-restart")
@pytest.mark.wall_clock
def test_a_step_stops_asking_an_offline_stream_at_its_own_budget() -> None:
    asks: list[str] = []

    async def offline(subject: str, req: bytes, timeout: float) -> dict[str, Any]:
        asks.append(subject)
        raise ServerError(code=500, err_code=10118, description="stream is offline")

    def read(ctx: Context) -> Result:
        asyncio.run(Refusals().ending(offline)("$JS.API.STREAM.INFO.S"))
        return Result()

    began = time.monotonic()
    step = FakeStep("read", read, budget_s=0.6)
    engine.run_group("tasks", Context(View(), Deadline.after(60)), [step])
    while engine._working(engine._RUNNING.get((None, "read"))) and time.monotonic() - began < 5:
        time.sleep(0.01)
    assert time.monotonic() - began < 2
    assert len(asks) > 1
