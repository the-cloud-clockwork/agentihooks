"""Channel + brain MCP tools — publish to and list broadcast channels.

Subscriptions are not exposed as MCP tools — they are operator-configured via
the `AGENTIHOOKS_BASE_CHANNELS` env var (settings.overrides.json env block,
per-repo settings.local.json, or container launch ENV). See
docs/hooks/broadcast.md#channel-subscriptions for the full layering.
"""

import json
import re
from typing import Any

from hooks.common import log
from hooks.mcp._tools import tool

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


def register(mcp: Any) -> None:
    @tool(mcp)
    def channel_publish(channel: str, message: str, severity: str = "info", ttl_seconds: int = 3600) -> str:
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

    @tool(mcp, reads=True)
    def channel_list() -> str:
        """List all channels with active (non-expired) messages.

        Returns:
            JSON with channels list, message counts per channel, and global message count.
        """
        try:
            from hooks.context.broadcast import list_broadcasts

            msgs = list_broadcasts()
            channels: dict[str, int] = {}
            global_count = 0
            for m in msgs:
                ch = m.get("channel")
                if ch:
                    channels[ch] = channels.get(ch, 0) + 1
                else:
                    global_count += 1

            return json.dumps(
                {
                    "success": True,
                    "channels": channels,
                    "global_messages": global_count,
                    "total_messages": len(msgs),
                }
            )
        except Exception as e:
            log("MCP channel_list failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    @tool(mcp)
    def channel_acknowledge(message_id: str, session_id: str = "") -> str:
        """Acknowledge a broadcast message — stops it from re-injecting for this session.

        Use when you've processed a persistent broadcast and don't need to see it again.
        The message remains active for other sessions that haven't acknowledged it.
        The message ID is shown in broadcast banners as 'ID: <id>'.

        Args:
            message_id: The broadcast message ID to acknowledge
            session_id: THIS session's own id, shown to you at session start.
                The ack is recorded against it, so it must name a real session
                — required under a network MCP transport, which has no
                per-caller environment to fall back on.

        Returns:
            JSON with success status.
        """
        try:
            from hooks.context.broadcast import acknowledge_broadcast
            from hooks.mcp._session import resolve_session_id

            caller = resolve_session_id(session_id)
            if not caller:
                # Previously this defaulted to the literal "unknown", which
                # recorded the ack against a session that does not exist — the
                # broadcast then kept re-injecting for every real session
                # forever. Failing loudly is the fix.
                return json.dumps({"success": False, "error": "no session id resolvable — pass session_id explicitly"})
            found = acknowledge_broadcast(caller, message_id)
            if found:
                return json.dumps({"success": True, "message_id": message_id, "acknowledged": True})
            return json.dumps({"success": False, "error": f"Message {message_id} not found"})
        except Exception as e:
            log("MCP channel_acknowledge failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    @tool(mcp)
    def channel_clear(channel: str = "", message_id: str = "") -> str:
        """Clear broadcast messages.

        If message_id is provided: clear that specific message.
        If channel is provided: clear all messages on that channel.
        If neither: clear all broadcasts.

        Args:
            channel: Channel name to clear (optional)
            message_id: Specific message ID to clear (optional)

        Returns:
            JSON with success status and count of messages removed.
        """
        try:
            from hooks.context.broadcast import clear_broadcasts

            count = clear_broadcasts(
                message_id=message_id or None,
                channel=channel or None,
            )
            return json.dumps({"success": True, "cleared": count})
        except Exception as e:
            log("MCP channel_clear failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    @tool(mcp)
    def brain_refresh() -> str:
        """Force the brain adapter to re-read its source.

        An older name for connector_refresh with the name brain.

        Returns:
            JSON with success status and whether the content changed.
        """
        try:
            from hooks.connectors import brain
            from hooks.mcp.connectors import caller

            published = brain.refresh(caller())
            return json.dumps({"success": True, "published": published})
        except Exception as e:
            log("MCP brain_refresh failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})

    @tool(mcp, reads=True)
    def brain_status() -> str:
        """Return current brain adapter state: source type, path, entry count, channel.

        An older name for connector_status with the name brain.

        Returns:
            JSON with brain adapter status details.
        """
        try:
            from hooks.connectors import brain
            from hooks.mcp.connectors import caller

            status = brain.status(caller())
            return json.dumps({"success": True, **status})
        except Exception as e:
            log("MCP brain_status failed", {"error": str(e)})
            return json.dumps({"success": False, "error": str(e)})
