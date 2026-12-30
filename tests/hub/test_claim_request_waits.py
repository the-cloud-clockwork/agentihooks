import asyncio
import gc
import json
import os
import time
from collections.abc import Coroutine
from threading import get_native_id
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import record_waits, store_calls
from scripts.inbox.records import Records
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

pytestmark = pytest.mark.unit


@pytest.mark.feature("hub-claim-request-waits")
@pytest.mark.parametrize("case", ["slow", "failed", "short", "threshold", "unscoped", "rejected"])
@pytest.mark.parametrize("stage", ["claim", "before_claim"])
def test_slow_claim_requests_name_the_operation_and_wait_without_changing_the_answer(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    recwarn: pytest.WarningsRecorder,
    case: str,
    stage: str,
) -> None:
    now = [0.0]
    failure = RuntimeError("private-error-value")
    backend_calls: list[str] = []
    delay = {"short": 0.125, "threshold": 0.625}.get(case, 1.25)

    async def get_msg(stream: str, subject: str) -> SimpleNamespace:
        backend_calls.append(subject)
        now[0] += delay
        await asyncio.sleep(0)
        if case == "failed":
            raise failure
        return SimpleNamespace(data=b"private-record-value", headers=None, seq=7)

    def run(coro: Coroutine[Any, Any, Any]) -> Any:
        assert getattr(coro, "__qualname__") == "Records._last_all"
        now[0] += 0.25
        if case == "rejected":
            coro.close()
            now[0] += 1.375
            raise failure
        try:
            return asyncio.run(coro)
        finally:
            now[0] += 0.125

    bus = SimpleNamespace(_config=SimpleNamespace(credentials=None), _js=SimpleNamespace(get_msg=get_msg))
    records = Records(bus, "private-bucket-name", run)
    method = "claim" if stage == "claim" else "slugs"
    original = getattr(rig.store, method)
    requests: list[tuple[int, int]] = []

    def read_record() -> None:
        reading = store_calls.Count(store_calls.CURRENT.get())
        try:
            with store_calls.into(reading):
                assert records.get("private-record-name").value == b"private-record-value"
        finally:
            requests.append((reading.calls, reading.in_row))

    def claim(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(rig.store, method, original)
        read_record()
        return original(*args, **kwargs)

    serving, counter = get_native_id(), time.perf_counter
    monkeypatch.setattr(time, "perf_counter", lambda: now[0] if get_native_id() == serving else counter())
    if case != "unscoped":
        monkeypatch.setattr(rig.store, method, claim)

    count = store_calls.Count()
    with store_calls.into(count):
        if case == "unscoped":
            read_record()
        if case in ("failed", "rejected"):
            with pytest.raises(RuntimeError) as raised:
                rig.admitter.admit(SLUG, ask())
            assert raised.value is failure
            assert rig.store.claimant(SLUG, "t1") is None
        else:
            admitted = rig.admitter.admit(SLUG, ask())
            assert admitted is not None
            assert rig.store.claimant(SLUG, "t1") == admitted["name"]

    gc.collect()
    assert not [warning for warning in recwarn if "was never awaited" in str(warning.message)]
    assert requests == [(1, 1)]
    assert backend_calls == ([] if case == "rejected" else ["$KV.private-bucket-name.private-record-name"])
    lines = [
        record.message
        for record in caplog.records
        if record.name == record_waits.__name__ and record.message.startswith("claim-record-request ")
    ]
    if case in ("short", "threshold", "unscoped"):
        assert lines == []
    else:
        [line] = lines
        report = json.loads(line.removeprefix("claim-record-request "))
        assert report["operation"] == "Records._last_all"
        assert report["claim_process_id"] == report["process_id"] == os.getpid()
        assert report["claim_native_thread_id"] == report["native_thread_id"] == get_native_id()
        assert report["wall_ms"] == 1625
        assert report["outcome"] == ("RuntimeError" if case in ("failed", "rejected") else "returned")
        if case == "rejected":
            assert report["queue_ms"] is None
            assert report["coroutine_ms"] is None
            assert report["resume_ms"] is None
            assert report["waits"] == {}
        else:
            assert report["queue_ms"] == 250
            assert report["coroutine_ms"] == 1250
            assert report["resume_ms"] == 125
            assert report["waits"]["leader_reply"] == {"wall_ms": 1250, "calls": 1}
        assert "private-" not in line
