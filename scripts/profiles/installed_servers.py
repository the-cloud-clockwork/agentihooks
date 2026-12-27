"""The MCP server lists the global install wrote, finished once the shared server runs.

A session on the installed home sets no home variable, so its entry of the shared server names that home. The direct
brain server leaves the list when the shared server serves the brain to that home. A rendered home settles its own list
at its render, except that of Copilot, which names no home there and keeps the list it has.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from hooks.connectors.settings import settings
from hooks.mcp._library import OWN_HOME
from hooks.mcp._session import header
from scripts.profiles import binding, brain_server, connectors
from scripts.swarm import brain_binding
from scripts.targets import get_adapter
from scripts.targets._common import (
    MCP_SERVER_NAME,
    _atomic_write,  # pyright: ignore[reportPrivateUsage]
    _install_module,  # pyright: ignore[reportPrivateUsage]
    managed_mcp_names,
    with_home_named,
)

Servers = dict[str, Any]


def _installer() -> Any:
    return cast(Any, _install_module)()


def _shared(
    target: str, home: Path, direct: Mapping[str, Any] | None, named: Mapping[str, str] | None = None
) -> tuple[dict[str, Any], bool]:
    """The entry of the shared server with the headers in ``named`` added, and whether it takes the place of the direct
    brain in this home."""
    _i = _installer()
    entry = _i._build_mcp_config(target)["mcpServers"][MCP_SERVER_NAME]
    entry = {**entry, "headers": {**entry["headers"], **(named or {})}}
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
    """Claude's list holds no tool filter, so a direct brain that carries one stays. Running sessions write the file
    too, so it is read again after the shared server was asked."""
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
    doc = _i.load_json(_i._CLAUDE_JSON)
    plain = {key: value for key, value in entry.items() if key not in connectors.CODEX_ONLY}
    _settle(doc["mcpServers"], with_home_named(MCP_SERVER_NAME, plain, home), served, "Claude")
    _i.save_json(_i._CLAUDE_JSON, doc)
    if served:
        state = _i._load_state()
        state["managed_mcp_servers"] = sorted(ours - {brain_binding.SERVER})
        _i._save_state(state)


def _give_up(target: str) -> None:
    """Take the direct brain off the record of this harness, so one the user adds later stays."""
    _i = _installer()
    state = _i._load_state()
    record = _i._global_record(state, target, create=True)
    record["managed_mcp"] = sorted({*record.get("managed_mcp", [])} - {brain_binding.SERVER})
    _i._save_state(state)


def _codex(home: Path) -> None:
    """Codex expands no default, so the home goes out as a fixed header, which the variable's own header replaces in a
    session that sets it."""
    from scripts.targets.codex_target import CodexAdapter, codex_mcp_entry

    adapter: Any = CodexAdapter()
    path, ours = home / "config.toml", managed_mcp_names("codex")
    written: Servers = adapter._load_toml(path).get("mcp_servers") or {}
    if MCP_SERVER_NAME not in written or MCP_SERVER_NAME not in ours:
        return
    direct = written.get(brain_binding.SERVER) if brain_binding.SERVER in ours else None
    entry, served = _shared("codex", home, direct)
    mounted, _ = codex_mcp_entry(MCP_SERVER_NAME, entry)
    if mounted is None:
        return
    mounted["http_headers"][header(binding.HOMES["codex"])] = str(home)
    doc = adapter._load_toml(path)
    _settle(doc["mcp_servers"], mounted, served, "Codex")
    adapter._dump_toml(path, doc)
    if served:
        _give_up("codex")


def _copilot(home: Path) -> None:
    """Copilot sends a header as it stands and each of its homes has its own list, so this one names the home as a fixed
    header. A direct brain with a tool filter stays."""
    adapter: Any = get_adapter("copilot")
    path, ours = home / "mcp-config.json", managed_mcp_names("copilot")
    written: Servers = adapter._load_json(path).get("mcpServers") or {}
    if MCP_SERVER_NAME not in written or MCP_SERVER_NAME not in ours:
        return
    direct = written.get(brain_binding.SERVER) if brain_binding.SERVER in ours else None
    if direct and not direct.keys().isdisjoint(("tools", "excludeTools")):
        direct = None
    entry, served = _shared("copilot", home, direct, {header(OWN_HOME["copilot"]): str(home)})
    mounted = adapter.mcp_entries({MCP_SERVER_NAME: entry}).get(MCP_SERVER_NAME)
    if mounted is None:
        return
    doc = adapter._load_json(path)
    _settle(doc["mcpServers"], mounted, served, "Copilot")
    _atomic_write(path, json.dumps(doc, indent=2) + "\n")
    if served:
        _give_up("copilot")


def finish(target: str) -> None:
    """Settle the list of this harness, and Claude's, which every install writes again from its sources."""
    _claude(get_adapter("claude").home())
    if target == "codex":
        _codex(get_adapter("codex").home())
    if target == "copilot":
        _copilot(get_adapter("copilot").home())
