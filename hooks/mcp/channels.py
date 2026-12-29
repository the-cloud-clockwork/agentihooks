"""Channel + brain MCP tools — publish to broadcast channels.

Subscriptions are not exposed as MCP tools — they are operator-configured via
the `AGENTIHOOKS_BASE_CHANNELS` env var (settings.overrides.json env block,
per-repo settings.local.json, or container launch ENV). See
docs/hooks/broadcast.md#channel-subscriptions for the full layering.
"""

import json
import re
from typing import Any

import anyio.to_thread

from hooks.common import log
from hooks.mcp._tags import DEPRECATED, replaced_by

_VALID_CHANNEL_NAME = re.compile(r"^[a-zA-Z0-9._-]+$")


def _validate_channel(channel: str) -> str | None:
    """Return error message if channel name is invalid, None if OK."""
    if not channel or len(channel) > 64:
        return "Channel name required (max 64 chars)"
    if not _VALID_CHANNEL_NAME.match(channel):
        return "Channel name may only contain letters, digits, dots, dashes, underscores"
    return None


def _publisher() -> str:
    """The calling session; on a server of many sessions never the server's own name."""
    from hooks.mcp._session import caller_environ, env_fallback_allowed, resolve_session_id
    from scripts.inbox import channel_send, cli

    if env_fallback_allowed():
        return channel_send.sender()
    return caller_environ().get("AGENTIHOOKS_AGENT_NAME") or resolve_session_id() or cli.BROADCAST


async def channel_publish(channel: str, message: str, severity: str = "info", ttl_seconds: int = 3600) -> str:
    """Publish a message to a named broadcast channel.

    It lands in the inbox of every live session on this host that listens to the channel: those whose
    `AGENTIHOOKS_BASE_CHANNELS` names it or holds `*`. The calling session gets no copy.

    Args:
        channel: Channel name (e.g. "brain", "ops-alerts", "deploy-status")
        message: Message content to send
        severity: "info", "alert", or "critical" (default: info); the last two are named in the text
        ttl_seconds: The text names the time this many seconds from now as its end; 0 names none (default: 3600)

    Returns:
        JSON with success status and the sessions reached.
    """

    def action() -> str:
        try:
            from scripts.inbox import channel_send

            notice = channel_send.Notice(message, severity, ttl_seconds, channel)
            reached = channel_send.publish(notice, _publisher())
            fault = reached.fault(channel)
            return json.dumps(
                {
                    "success": not fault,
                    "channel": channel,
                    "sent": reached.sent,
                    "queued": reached.queued,
                    "unknown": reached.unknown,
                    **({"error": fault} if fault else {}),
                }
            )
        except Exception as e:
            log("MCP channel_publish failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


async def brain_refresh() -> str:
    """Force the brain adapter to re-read its source.

    An older name for connector_refresh with the name brain.

    Returns:
        JSON with success status and whether the content changed.
    """

    def action() -> str:
        try:
            from hooks.connectors import brain
            from hooks.mcp.connectors import caller

            published = brain.refresh(caller())
            return json.dumps({"success": True, "published": published})
        except Exception as e:
            log("MCP brain_refresh failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


async def brain_status() -> str:
    """Return current brain adapter state: source type, path, entry count, channel.

    An older name for connector_status with the name brain.

    Returns:
        JSON with brain adapter status details.
    """

    def action() -> str:
        try:
            from hooks.connectors import brain
            from hooks.mcp.connectors import caller

            status = brain.status(caller())
            return json.dumps({"success": True, **status})
        except Exception as e:
            log("MCP brain_status failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    return await anyio.to_thread.run_sync(action)


TOOLS = (
    channel_publish,
    brain_refresh,
    brain_status,
)
READERS = (brain_status,)


def register(mcp: Any) -> None:
    from mcp.types import ToolAnnotations

    for function in TOOLS:
        replacement = {"brain_refresh": "connector_refresh", "brain_status": "connector_status"}.get(function.__name__)
        mcp.tool(
            function,
            output_schema=None,
            tags={DEPRECATED} if replacement else None,
            annotations=ToolAnnotations(read_only_hint=function in READERS),
            meta=replaced_by(replacement) if replacement else None,
        )
