from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from nats.js.errors import BadRequestError

from scripts.events import nats
from scripts.events.config import BusConfig

from . import nats_server

pytestmark = pytest.mark.unit


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


def _changed(url: str, bucket: str, **settings: Any) -> None:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        bus.state(bucket, fleet=True).create("kept", b"value")
        js, run = bus._js, bus._loop.run  # pyright: ignore[reportPrivateUsage]
        info: Any = run(js.stream_info(f"KV_{bucket}"))
        run(js.update_stream(config=replace(info.config, **settings)))
    finally:
        bus.close()


@pytest.mark.feature("state-buckets-sealed")
@pytest.mark.parametrize("bucket", ["hives", "hive-credentials"])
def test_a_provisioning_bus_opens_a_bucket_that_refuses_rollups_and_leaves_it_so(url: str, bucket: str) -> None:
    _changed(url, bucket, allow_rollup_hdrs=False)

    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        store = bus.state(bucket, fleet=True)
        entry = store.get("kept")
        assert entry is not None and entry.value == b"value"
        store.update("kept", b"newer", entry.revision)
        info: Any = bus._loop.run(bus._js.stream_info(f"KV_{bucket}"))  # pyright: ignore[reportPrivateUsage]
        assert not info.config.allow_rollup_hdrs
    finally:
        bus.close()


@pytest.mark.feature("state-buckets-sealed")
def test_a_bucket_that_differs_in_more_than_rollups_is_still_refused(url: str) -> None:
    _changed(url, "hives", allow_rollup_hdrs=False, max_msgs_per_subject=5)

    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        with pytest.raises(BadRequestError, match="different configuration"):
            bus.state("hives", fleet=True)
    finally:
        bus.close()
