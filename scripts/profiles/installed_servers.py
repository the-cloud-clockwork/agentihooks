"""The MCP server lists the global install wrote, finished once the shared server runs.

A session on the installed home sets no home variable, so its entry of the shared server names that home. The direct
brain server leaves the list when the shared server serves the brain to that home. A rendered home settles its own list
at its render; Copilot tells the shared server no home and keeps the list it has.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from hooks.connectors.settings import settings
from hooks.mcp._session import header
from scripts.profiles import binding, brain_server, connectors
from scripts.swarm import brain_binding
from scripts.targets import get_adapter
from scripts.targets._common import (
    MCP_SERVER_NAME,
    _install_module,  # pyright: ignore[reportPrivateUsage]
    managed_mcp_names,
)

Servers = dict[str, Any]


def _installer() -> Any:
    return cast(Any, _install_module)()


def _named(target: str, home: Path | None) -> dict[str, str]:
    """The header of this harness's own home variable, with the installed home where the variable is not set."""
    variable = binding.HOMES[target]
    return {header(variable): f"${{{variable}:-{home or ''}}}"}


def as_registered(entry: object) -> object:
    """Claude's entry of the shared server as the install writes it at first, before ``finish`` names the home in it."""
    if not isinstance(entry, dict):
        return entry
    found = cast(dict[str, Any], entry)
    headers = cast(dict[str, str], found.get("headers") or {})
    named = _named("claude", get_adapter("claude").home())
    return {**found, "headers": {**headers, **_named("claude", None)}} if named.items() <= headers.items() else found


def _shared(target: str, home: Path, direct: Mapping[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """The entry of the shared server that names this home, and whether it takes the place of the direct brain."""
    _i = _installer()
    entry = _i._build_mcp_config(target)["mcpServers"][MCP_SERVER_NAME]
    entry["headers"].update(_named(target, home))
    if direct is None or brain_server.NAME not in settings(home):
        return entry, False
    servers = {MCP_SERVER_NAME: entry, brain_binding.SERVER: dict(direct)}
    tools = brain_server.proxied(servers, {}, Path(_i.AGENTIHOOKS_STATE_DIR))
    kept = brain_server.without_direct(servers, tools)
    return kept[MCP_SERVER_NAME], brain_binding.SERVER not in kept


def _settle(servers: Servers, entry: dict[str, Any], served: bool, target: str) -> None:
    servers[MCP_SERVER_NAME] = entry
    if served and servers.pop(brain_binding.SERVER, None) is not None:
        _installer()._cprint(f"  [OK] {target} reads the brain through the shared MCP server")


def _claude(home: Path) -> None:
    """Claude's list holds no tool filter, so a direct brain that carries one stays."""
    _i = _installer()
    if not _i._CLAUDE_JSON.exists():
        return
    ours: set[str] = set(_i._load_state().get("managed_mcp_servers", []))
    written: Servers = _i.load_json(_i._CLAUDE_JSON).get("mcpServers") or {}
    if MCP_SERVER_NAME not in ours & written.keys():
        return
    direct = written.get(brain_binding.SERVER) if brain_binding.SERVER in ours else None
    if direct and any(direct.get(key) for key in brain_server.FILTERS):
        direct = None
    entry, served = _shared("claude", home, direct)
    # Running sessions write this file too, so it is read again after the shared server was asked.
    doc = _i.load_json(_i._CLAUDE_JSON)
    plain = {key: value for key, value in entry.items() if key not in connectors.CODEX_ONLY}
    _settle(doc["mcpServers"], plain, served, "Claude")
    _i.save_json(_i._CLAUDE_JSON, doc)


def _codex(home: Path) -> None:
    from scripts.targets.codex_target import CodexAdapter, codex_mcp_entry

    adapter: Any = CodexAdapter()
    path, ours = home / "config.toml", managed_mcp_names("codex")
    doc = adapter._load_toml(path)
    servers: Any = doc.get("mcp_servers") or {}
    if MCP_SERVER_NAME not in servers or MCP_SERVER_NAME not in ours:
        return
    direct = servers.get(brain_binding.SERVER) if brain_binding.SERVER in ours else None
    entry, served = _shared("codex", home, direct)
    mounted, _ = codex_mcp_entry(MCP_SERVER_NAME, entry)
    if mounted is not None:
        _settle(servers, mounted, served, "Codex")
        adapter._dump_toml(path, doc)


def finish(target: str) -> None:
    """Settle the list of this harness, and Claude's, which every install writes again from its sources."""
    _claude(get_adapter("claude").home())
    if target == "codex":
        _codex(get_adapter("codex").home())
