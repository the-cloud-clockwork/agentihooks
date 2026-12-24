import asyncio
import json
import os
from typing import Any

from scripts import mcp_client


async def summary(slug: str, window: dict[str, str], timeout: float) -> dict[str, Any]:
    result = await mcp_client.gateway_call(
        os.environ["LANGFUSE_MCP_URL"],
        os.environ["MCP_KEY_GATEWAY"],
        "langfuse_tools",
        "langfuse_tools-swarm_error_latency_summary",
        {
            "swarm": slug,
            "project": "agent-swarm",
            "from_timestamp": window["fromTimestamp"],
            "to_timestamp": window["toTimestamp"],
        },
        timeout,
    )
    if result.is_error:
        raise RuntimeError("Langfuse summary tool failed")
    return json.loads(mcp_client.texts(result)[0])


def read_summary(slug: str, window: dict[str, str], timeout: float) -> dict[str, Any]:
    return asyncio.run(summary(slug, window, timeout))
