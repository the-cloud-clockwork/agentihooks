import asyncio
import json
from pathlib import Path
from typing import Any


def capture_sends(path: Path) -> None:
    from scripts.inbox import channel_send, cli, outbox
    from scripts.inbox.store import InboxStore, Item
    from tests.store_double import StoreDouble

    store = InboxStore(StoreDouble())
    cli.connected = lambda operation: store
    channel_send.receivers = lambda channel, skipped: (("http-proof-recipient",), ())
    original = outbox.post

    def post(store: Any, message: outbox.Post) -> Item | None:
        item = original(store, message)
        assert item is not None
        with path.open("a") as output:
            output.write(json.dumps({"sender": item.sender, "text": item.text}) + "\n")
        return item

    outbox.post = post


async def send(url: str) -> None:
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    from scripts import mcp_client

    async def publish(name: str) -> None:
        headers = {"X-Agentihooks-Agent": name, "x-agentihooks-target": "claude"}
        async with Client(StreamableHttpTransport(url, headers=headers)) as client:
            result = await client.call_tool_mcp(
                "channel_publish", {"channel": "http-proof", "message": name, "ttl_seconds": 0}
            )
            assert json.loads(mcp_client.texts(result)[0])["success"]

    await asyncio.gather(*(publish(name) for name in ("first-claude-agent", "second-claude-agent")))
