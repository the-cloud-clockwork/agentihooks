from typing import Any, cast

import pytest

from scripts.events import nats_batch
from scripts.events.bus import StateConflict
from tests.events.test_nats_state_delete import hub as hub
from tests.hive.test_nats_grant import signer as signer

pytestmark = [pytest.mark.unit, pytest.mark.feature("inbox-wake-record-ends")]


def _names(hub: Any) -> list[str]:
    return hub._loop.run(nats_batch.subjects_under(hub._js, "KV_inbox-wake", "$KV.inbox-wake.>"))


@pytest.mark.feature("inbox-wake-record-ends")
def test_wake_forgetting_removes_subject_and_every_old_revision(hub: Any) -> None:
    from scripts.hub.inbox_wake_store import WakeRecords

    records = WakeRecords(hub)
    first = records.state.create("closed", b"old")
    last = records.state.update("closed", b"cancelled", first)
    records.state.create("open", b"kept")
    with pytest.raises(StateConflict):
        records.forget("closed", first)
    assert records.forget("closed", last)
    assert records.state.get("closed") is None
    assert _names(hub) == ["$KV.inbox-wake.open"]
    assert hub._loop.run(hub._js.stream_info("KV_inbox-wake")).state.messages == 1


@pytest.mark.feature("inbox-wake-record-ends")
def test_wake_forgetting_preserves_a_concurrent_newer_revision(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hub.inbox_wake_store import WakeRecords

    records = WakeRecords(hub)
    revision = records.state.create("closed", b"cancelled")
    purge = hub._js.purge_stream

    async def raced(stream: str, **kwargs: Any) -> Any:
        await cast(Any, records.state)._kv.update("closed", b"newer", last=revision)
        return await purge(stream, **kwargs)

    monkeypatch.setattr(hub._js, "purge_stream", raced)
    assert not records.forget("closed", revision)
    entry = records.state.get("closed")
    assert entry is not None and entry.value == b"newer"
    assert _names(hub) == ["$KV.inbox-wake.closed"]


@pytest.mark.feature("inbox-wake-record-ends")
def test_legacy_wake_scan_is_bounded_and_eventually_reaches_every_subject(hub: Any) -> None:
    from scripts.hub.inbox_wake_store import WakeRecords

    records = WakeRecords(hub)
    for index in range(7):
        records.state.create(f"key{index}", b"cancelled")
    seen = set()
    for _ in range(8):
        page = records.page(2)
        assert len(page) <= 2
        seen.update(entry.key for entry in page)
    assert seen == {f"key{index}" for index in range(7)}
