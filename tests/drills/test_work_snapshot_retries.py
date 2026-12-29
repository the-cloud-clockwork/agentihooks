import asyncio
import json
import signal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import nats
import pytest
from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError

from scripts.drills import work_ledger, work_sources
from scripts.events import nats_batch
from scripts.events.config import BusConfig
from scripts.events.nats import open_bus
from scripts.events.subjects import stream_name
from tests.events.nats_server import cluster
from tests.store_double import StoreDouble


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_retries_a_late_server_answer_and_keeps_every_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with cluster(tmp_path / "servers", size=1) as servers:
        bus = open_bus(BusConfig(backend="nats", url=servers.urls[0], scoped=True))
        try:
            state = bus.for_swarm("drill").state("inbox")
            for number in range(40):
                state.create(f"mail-{number}", json.dumps({"id": f"mail-{number}", "state": "queued"}).encode())

            async def capture() -> None:
                nc = await nats.connect(servers.urls[0])
                process = servers.processes[0]
                resumed: asyncio.TimerHandle | None = None
                try:
                    js = nc.jetstream()
                    client = StoreDouble()
                    baseline = await work_ledger.snapshot(js, client, swarms=["drill"], tasks={"drill": []})
                    request = nc.request
                    paused = False
                    creates = 0

                    async def delayed(address: str, *args: Any, **kwargs: Any) -> Any:
                        nonlocal paused, resumed, creates
                        if f".CONSUMER.CREATE.{stream_name('drill', 'STATE_inbox')}" in address:
                            creates += 1
                            if not paused:
                                paused = True
                                process.send_signal(signal.SIGSTOP)
                                resumed = asyncio.get_running_loop().call_later(
                                    0.35, process.send_signal, signal.SIGCONT
                                )
                        return await request(address, *args, **kwargs)

                    with (
                        patch.object(nc, "request", side_effect=delayed),
                        patch.object(nats_batch, "TIMEOUT_S", 0.2),
                        patch.object(js, "publish", side_effect=AssertionError("published work")),
                        patch.object(js, "add_stream", side_effect=AssertionError("created stream")),
                        patch.object(js, "create_key_value", side_effect=AssertionError("created state")),
                    ):
                        recovered = await work_ledger.snapshot(js, client, swarms=["drill"], tasks={"drill": []})
                    assert paused and creates == 2
                    baseline.pop("captured_ms")
                    recovered.pop("captured_ms")
                    assert recovered == baseline
                finally:
                    process.send_signal(signal.SIGCONT)
                    if resumed is not None:
                        resumed.cancel()
                    await nc.close()

            asyncio.run(capture())
        finally:
            bus.close()
    lines = capsys.readouterr().err
    assert "state inbox of drill: timeout; retry 2/3" in lines
    assert "state listing of " in lines
    assert "state transfer of " in lines
    assert "state decode of inbox of drill" in lines


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_timeout_retries_end_with_the_original_error_and_no_file(tmp_path: Path) -> None:
    failure = BusTimeout("server stayed late")
    calls = 0

    async def failed() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise failure

    async def capture(swarms: list[str] | None) -> dict[str, Any]:
        with work_sources.reading("NATS streams and state"):
            return await work_sources.read_step("state inbox", failed)

    output = tmp_path / "snapshot.json"
    with (
        patch.object(work_ledger, "capture_live", side_effect=capture),
        pytest.raises(work_sources.Unreadable, match="server stayed late") as raised,
    ):
        work_ledger.main(["snapshot", "--out", str(output), "--swarm", "drill"])
    assert calls == 3
    assert raised.value.__cause__ is failure
    assert not output.exists()


@pytest.mark.parametrize(
    "failure", [APIError(code=403, description="denied"), ValueError("bad record"), TimeoutError()]
)
@pytest.mark.feature("drill-work-ledger")
def test_snapshot_read_does_not_retry_other_errors(failure: Exception) -> None:
    calls = 0

    async def failed() -> None:
        nonlocal calls
        calls += 1
        raise failure

    with pytest.raises(type(failure)) as raised:
        asyncio.run(work_sources.read_step("inbox", failed))
    assert raised.value is failure
    assert calls == 1


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_read_does_not_retry_cancellation() -> None:
    calls = 0

    async def cancelled() -> None:
        nonlocal calls
        calls += 1
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(work_sources.read_step("inbox", cancelled))
    assert calls == 1


@pytest.mark.feature("drill-work-ledger")
def test_snapshot_budget_cancels_the_read_without_writing_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cancelled = False

    async def slow(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal cancelled
        try:
            await asyncio.sleep(0.1)
            raise AssertionError("capture budget was not enforced")
        finally:
            cancelled = True

    async def capture(swarms: list[str] | None) -> dict[str, Any]:
        return await work_ledger.snapshot(None, None, swarms=swarms)

    monkeypatch.setattr(work_ledger, "SNAPSHOT_S", 0.02, raising=False)
    output = tmp_path / "snapshot.json"
    with (
        patch.object(work_ledger, "bus_sources", side_effect=slow),
        patch.object(work_ledger, "capture_live", side_effect=capture),
        pytest.raises(TimeoutError),
    ):
        work_ledger.main(["snapshot", "--out", str(output), "--swarm", "drill"])
    assert cancelled
    assert not output.exists()
