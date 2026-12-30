import asyncio
from contextlib import closing
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import nats as nats_client
import pytest
from nats.js import JetStreamContext

from scripts.events import nats, nats_readers, nkey
from scripts.hive import nats_grant
from scripts.hub.runner import report_ready
from tests.events.test_nats_open_swarms import started
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit


@pytest.mark.feature("handled-reader-position-audit")
def test_reader_position_counts_use_prefix_snapshots_and_stop_watchers() -> None:
    lasting = SimpleNamespace(
        updates=AsyncMock(side_effect=[SimpleNamespace(key="reader-position.same", value=b"4"), None]),
        stop=AsyncMock(),
    )
    legacy = SimpleNamespace(
        updates=AsyncMock(
            side_effect=[
                SimpleNamespace(key="reader-position.same", value=b"4"),
                SimpleNamespace(key="reader-position.old", value=b"2"),
                None,
            ]
        ),
        stop=AsyncMock(),
    )
    stores = [SimpleNamespace(watch=AsyncMock(return_value=watcher)) for watcher in (lasting, legacy)]
    js = SimpleNamespace(key_value=AsyncMock(side_effect=stores))

    assert asyncio.run(nats_readers.position_counts(cast(JetStreamContext, js))) == {
        "lasting": 1,
        "legacy": 2,
        "differing": 1,
    }
    assert [call.args for call in js.key_value.await_args_list] == [("hub-leases",), ("hub-versions",)]
    for store, watcher in zip(stores, (lasting, legacy), strict=True):
        store.watch.assert_awaited_once_with("reader-position.>", ignore_deletes=True)
        watcher.stop.assert_awaited_once_with()


@pytest.mark.parametrize("failed", [0, 1])
@pytest.mark.feature("handled-reader-position-audit")
def test_reader_position_snapshot_failure_stops_every_opened_watcher(failed: int) -> None:
    watchers = [SimpleNamespace(updates=AsyncMock(return_value=None), stop=AsyncMock()) for _ in range(2)]
    watchers[failed].updates.side_effect = TimeoutError("reader snapshot unavailable")
    stores = [SimpleNamespace(watch=AsyncMock(return_value=watcher)) for watcher in watchers]
    js = SimpleNamespace(key_value=AsyncMock(side_effect=stores))

    with pytest.raises(TimeoutError, match="reader snapshot unavailable"):
        asyncio.run(nats_readers.position_counts(cast(JetStreamContext, js)))
    for watcher in watchers[: failed + 1]:
        watcher.stop.assert_awaited_once_with()


async def controller_counts(signer: nats_grant.Signer) -> dict[str, int]:
    user = nkey.create(nkey.USER)
    credential = nkey.creds(
        nkey.encode_jwt(signer.account, user.public, "controller", nats_grant.controller_claims()), user.seed
    )
    connection = await nats_client.connect(signer.url, **nats.auth_options(credential))
    try:
        return await nats_readers.position_counts(connection.jetstream())
    finally:
        await connection.close()


@pytest.mark.feature("handled-reader-position-audit")
def test_live_reader_position_audit_ignores_marks_and_deletions_without_key_reads(
    signer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(started(signer)) as bus:
        lasting, legacy = (bus.state(bucket) for bucket in ("hub-leases", "hub-versions"))
        for store in (lasting, legacy):
            store.create("reader-position.same", b"4")
            removed = store.create("reader-position.deleted", b"5")
            store.delete("reader-position.deleted", removed)
            store.create("unrelated", b"not a position")
        lasting.create("reader-position.different", b"9")
        legacy.create("reader-position.different", b"8")
        lasting.create("reader-position.lasting-only", b"3")
        legacy.create("reader-position.legacy-only", b"2")
        before = [bus._loop.run(bus._js.stream_info(f"KV_{bucket}")) for bucket in ("hub-leases", "hub-versions")]
        with monkeypatch.context() as blocked:
            blocked.setattr(bus._js, "get_msg", AsyncMock(side_effect=AssertionError("no individual key reads")))
            for store in (lasting, legacy):
                blocked.setattr(store._kv, "keys", AsyncMock(side_effect=AssertionError("no key inventory")))
                blocked.setattr(store._kv, "get", AsyncMock(side_effect=AssertionError("no individual key reads")))
            assert bus.reader_position_counts() == {"lasting": 3, "legacy": 3, "differing": 3}
            assert asyncio.run(controller_counts(signer)) == {"lasting": 3, "legacy": 3, "differing": 3}
        after = [bus._loop.run(bus._js.stream_info(f"KV_{bucket}")) for bucket in ("hub-leases", "hub-versions")]
        for earlier, later in zip(before, after, strict=True):
            assert earlier.config == later.config
            assert earlier.state.messages == later.state.messages
        saved = lasting.get("reader-position.different")
        previous = legacy.get("reader-position.different")
        assert saved is not None and saved.value == b"9"
        assert previous is not None and previous.value == b"8"


@pytest.mark.feature("handled-reader-position-audit")
def test_hub_start_reports_both_position_counts_and_differences(capsys: pytest.CaptureFixture[str]) -> None:
    bus = Mock(spec=nats.NatsBus)
    bus.reader_position_counts = Mock(return_value={"lasting": 3, "legacy": 3, "differing": 0})
    bus.open_swarms.return_value = {}
    report_ready(cast(Any, bus), None)
    assert "hub: reader positions lasting=3 legacy=3 differing=0" in capsys.readouterr().err
    bus.reader_position_counts.assert_called_once_with()


@pytest.mark.feature("handled-reader-position-audit")
def test_failed_position_audit_names_failure_and_keeps_hub_starting(capsys: pytest.CaptureFixture[str]) -> None:
    bus = Mock(spec=nats.NatsBus)
    bus.reader_position_counts = Mock(side_effect=TimeoutError("reader snapshot unavailable"))
    bus.open_swarms.return_value = {}
    report_ready(cast(Any, bus), None)
    output = capsys.readouterr().err
    assert "hub: reader position audit failed: TimeoutError: reader snapshot unavailable" in output
    assert "reader positions lasting=" not in output
    bus.open_swarms.assert_called_once()
