import asyncio
import hashlib
import json
import os
import warnings
from pathlib import Path
from typing import Any

import nats
import pytest
from nats.js.api import KeyValueConfig

from tests.events.nats_server import Servers, cluster


def _rss(servers: Servers) -> list[int]:
    return [
        int(Path(f"/proc/{process.pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        for process in servers._processes.values()
    ]


async def _measure(servers: Servers) -> list[dict[str, Any]]:
    connection = await nats.connect(servers=list(servers))
    try:
        js = connection.jetstream(timeout=30, publish_async_max_pending=2048)
        await js.create_key_value(KeyValueConfig(bucket="hub-versions", history=1, replicas=3))
        samples: list[dict[str, Any]] = [{"marks": 0, "rss_bytes": _rss(servers)}]
        for start, end in ((0, 1_000_000), (1_000_000, 3_000_000)):
            for first in range(start, end, 1024):
                replies = []
                for index in range(first, min(first + 1024, end)):
                    digest = hashlib.sha256(f"swarm\0wake-{index}".encode()).hexdigest()
                    subject = f"$KV.hub-versions.inbox-wake.wake-request.{digest}"
                    replies.append(
                        await js.publish_async(subject, b"17", headers={"Nats-Expected-Last-Subject-Sequence": "0"})
                    )
                await asyncio.gather(*replies)
            await connection.flush(timeout=30)
            info = await js.stream_info("KV_hub-versions")
            assert info.state.messages == end
            sample = {"marks": end, "rss_bytes": _rss(servers), "stored_bytes": info.state.bytes}
            samples.append(sample)
            print("HANDLED_MARKS_MEMORY " + json.dumps(sample), flush=True)
        baseline, million, three_million = (sample["rss_bytes"] for sample in samples)
        projected = [
            max(last - base, last - base + (last - first) // 10)
            for base, first, last in zip(baseline, million, three_million, strict=True)
        ]
        samples.append({"marks": 3_200_000, "projected_incremental_rss_bytes": projected})
        return samples
    finally:
        await connection.close()


@pytest.mark.timeout(840)
@pytest.mark.skipif(os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch", reason="explicit CI capacity proof")
def test_three_servers_measure_one_and_three_million_handled_marks(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    with cluster(tmp_path, size=3, on_disk=True) as servers:
        samples = asyncio.run(_measure(servers))
    encoded = json.dumps(samples, sort_keys=True)
    request.node.user_properties.append(("handled_marks_memory", encoded))
    warnings.warn("HANDLED_MARKS_MEMORY_ALL " + encoded, RuntimeWarning, stacklevel=1)
