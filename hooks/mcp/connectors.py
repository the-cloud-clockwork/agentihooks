"""Connector MCP tools: how the connectors of the caller's home stand, and one refresh on request."""

import asyncio
import json
from typing import Any

from hooks.connectors import brain, contract, discovery, host
from hooks.connectors.host import Caller
from hooks.connectors.settings import settings
from hooks.mcp import _session
from hooks.mcp._tags import DEPRECATED, KEEP_SHORT, replaced_by
from hooks.mcp._tools import tool

ANOTHER = "this server's brain is not the one of your swarm session: use the agentibrain server of your own home"


def caller(session_id: str = "", cwd: str = "") -> Caller:
    """The caller of this request: its home, its session where one is known, its folder and its harness."""
    from hooks.context.doctrine_triggers import session_home
    from hooks.mcp._library import caller_root
    from hooks.targets import DEFAULT_TARGET

    home = caller_root() or (session_home() if _session.env_fallback_allowed() else None)
    folder = _session.caller_path(cwd) if cwd else _session.caller_environ().get("PWD", "")
    target = _session.caller_value(_session.TARGET) or DEFAULT_TARGET
    return Caller(home, _session.resolve_session_id(session_id), folder, target)


def _another_brain(asked: Caller, name: str, kind: str) -> bool:
    from scripts.mcp_serving.visibility import another_brain

    return name in brain.NAMES and another_brain(asked.home, kind)


def connector_status(name: str = "", session_id: str = "", cwd: str = "") -> str:
    """Tell which connectors are installed, which your profile home names, how often each refreshes and its state.

    Args:
        name: one connector, such as brain; empty means every connector of your home.
        session_id: your own session id, for what a connector keeps for this session.
        cwd: the folder a connector reports on; empty means yours.
    """
    try:
        asked = caller(session_id, cwd)
        named = settings(asked.home)
        wanted = [discovery.spelled(name, named)] if name else list(named)
        rows: dict[str, Any] = {}
        for one in wanted:
            if one in named:
                hidden = _another_brain(asked, one, "mcp") and _another_brain(asked, one, "api")
                rows[one] = {"fault": ANOTHER} if hidden else host.status(asked, one)
            else:
                raise contract.ConnectorError(f"your home names no connector {one!r}; it names: {', '.join(named)}")
        reply = {"success": True, "installed": sorted(discovery.installed()), "connectors": rows}
        return json.dumps(reply, ensure_ascii=False, default=str)
    except (OSError, ValueError) as exc:
        return json.dumps({"success": False, "error": str(exc)})


def connector_refresh(name: str, session_id: str = "", cwd: str = "") -> str:
    """Make one connector of your profile home read its source again and tell you what it says now.

    Args:
        name: the connector, such as brain.
        session_id: your own session id, shown to you at session start.
        cwd: the folder you work in; empty means yours.
    """
    try:
        asked = caller(session_id, cwd)
        named = settings(asked.home)
        name = discovery.spelled(name, named)
        if name not in named:
            raise contract.ConnectorError(f"your home names no connector {name!r}")
        if not asked.session:
            raise contract.ConnectorError("no session id resolvable: pass session_id")
        if _another_brain(asked, name, "api"):
            raise contract.ConnectorError(ANOTHER)
        discovery.load(name)
        said = host.ask(asked, contract.REFRESH, [name])
        if said.faults:
            raise contract.ConnectorError(f"connector {name!r} failed: {said.faults[name]}")
        text = "\n\n".join(text for _, text in said.texts)
        return json.dumps({"success": True, "text": text}, ensure_ascii=False)
    except (OSError, ValueError) as exc:
        return json.dumps({"success": False, "error": str(exc)})


def brain_status(session_id: str = "", cwd: str = "") -> str:
    """Deprecated alias for connector_status with the agentibrain connector."""
    return connector_status("agentibrain", session_id, cwd)


def brain_refresh(session_id: str = "", cwd: str = "") -> str:
    """Deprecated alias for connector_refresh with the agentibrain connector."""
    return connector_refresh("agentibrain", session_id, cwd)


def register(mcp: Any) -> None:
    from fastmcp import Context

    from scripts.mcp_serving.connectors import mount

    async def refresh(name: str, ctx: Context, session_id: str = "", cwd: str = "") -> str:
        await ctx.info("Refreshing connector")
        await ctx.debug("Reading the connector source")
        await ctx.report_progress(0, 1, "Refreshing connector")
        answer = await asyncio.to_thread(connector_refresh, name, session_id, cwd)
        await ctx.report_progress(1, 1, "Connector refresh finished")
        return answer

    mount(mcp)
    tool(mcp, reads=True, meta=KEEP_SHORT)(connector_status)
    tool(mcp, reads=True, tags={DEPRECATED}, meta=replaced_by("connector_status"))(brain_status)
    tool(mcp, reads=False, tags={DEPRECATED}, meta=replaced_by("connector_refresh"))(brain_refresh)
    mcp.tool(name="connector_refresh", description=connector_refresh.__doc__, output_schema=None)(refresh)
