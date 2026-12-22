"""Throwaway: the tool that gives streams more copies changes the copies and nothing else, and goes back."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest

from . import nats_server

ROOT = Path(__file__).resolve().parents[2]
TOOL = Path(__file__).with_name("raise_copies.py")
CONFIGS = [
    {"name": "KV_records", "subjects": ["$KV.records.>"], "max_msgs_per_subject": 1, "allow_atomic": True,
     "allow_direct": True, "allow_msg_ttl": True, "deny_delete": True, "discard": "new", "max_bytes": 1 << 28},
    {"name": "KV_old", "subjects": ["$KV.old.>"], "max_msgs_per_subject": 64, "metadata": {"mark": "kept"}},
    {"name": "EVENTS", "subjects": ["events.>"], "duplicate_window": 60_000_000_000},
]  # fmt: skip


async def _ask(nc: Any, subject: str, body: Any = None) -> dict[str, Any]:
    found = json.loads((await nc.request(f"$JS.API.{subject}", json.dumps(body).encode() if body else b"")).data)
    assert "error" not in found, found
    return found


async def _made(url: str) -> dict[str, Any]:
    nc = await nats_py.connect(url)
    try:
        for config in CONFIGS:
            await _ask(nc, f"STREAM.CREATE.{config['name']}", {**config, "num_replicas": 1})
            for number in range(20):
                await nc.jetstream().publish(f"{config['subjects'][0][:-1]}k{number}", b"value")
        await _ask(
            nc,
            "CONSUMER.CREATE.EVENTS.worker",
            {"stream_name": "EVENTS", "config": {"name": "worker", "durable_name": "worker", "ack_policy": "explicit"}},
        )
        return await _read(nc)
    finally:
        await nc.close()


async def _read(nc: Any) -> dict[str, Any]:
    return {config["name"]: await _ask(nc, f"STREAM.INFO.{config['name']}") for config in CONFIGS}


async def _held(url: str) -> dict[str, Any]:
    nc = await nats_py.connect(url)
    try:
        return await _read(nc)
    finally:
        await nc.close()


def _tool(url: str, *args: str) -> str:
    environ = {**os.environ, "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": url}
    with TOOL.open() as text:
        found = subprocess.run(
            [sys.executable, "-", *args], stdin=text, cwd=ROOT, env=environ, capture_output=True, text=True
        )
    assert found.returncode == 0, found.stderr[-3000:]
    return found.stdout


def _without_copies(found: dict[str, Any]) -> dict[str, Any]:
    return {
        name: ({**one["config"], "num_replicas": 0}, one["state"]["last_seq"], one["state"]["messages"])
        for name, one in found.items()
    }


@pytest.mark.timeout(120)
def test_the_tool_changes_the_copies_and_nothing_else(tmp_path: Path) -> None:
    with nats_server.cluster(tmp_path) as urls:
        url = urls[0]
        before = asyncio.run(_made(url))
        said = _tool(url, "KV_records", "EVENTS")
        assert "would change KV_records: 1 to 3" in said
        assert asyncio.run(_held(url))["KV_records"]["config"]["num_replicas"] == 1
        said = _tool(url, "--apply", "KV_records", "EVENTS")
        after = asyncio.run(_held(url))
        assert [after[name]["config"]["num_replicas"] for name in ("KV_records", "KV_old", "EVENTS")] == [3, 1, 3], said
        assert _without_copies(after) == _without_copies(before)
        said = _tool(url, "--apply", "--smallest", "5")
        assert asyncio.run(_held(url))["KV_old"]["config"]["num_replicas"] == 3, said
        _tool(url, "--apply", "--copies", "1", "KV_records")
        back = asyncio.run(_held(url))
        assert back["KV_records"]["config"] == before["KV_records"]["config"]
        assert _without_copies(back) == _without_copies(before)
