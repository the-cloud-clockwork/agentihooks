from typing import Any

from scripts.targets._common import (
    _install_module,
    drop_if_credentialed,
    is_shipped,
    sanitize_env_and_headers,
)
from scripts.targets.mcp_platform import declaration, for_host


def merge(servers: dict[str, Any]) -> None:
    installer = _install_module()
    path = installer._CLAUDE_JSON
    home = installer.CLAUDE_HOME
    existing = installer.load_json(path) if path.exists() else {}
    current = existing.get("mcpServers", {})
    ours = set(installer._load_state().get("managed_mcp_servers", []))
    added, updated, skipped, claimed = [], [], [], []
    for name, source in servers.items():
        previous = current.get(name)
        owned = name in ours or is_shipped(name, previous, declaration(source), home)
        config = for_host(source)
        if config is None:
            if owned:
                current.pop(name, None)
            continue
        if drop_if_credentialed(name, config, str(path)):
            continue
        config = sanitize_env_and_headers(name, config, str(path))
        if name in current:
            if not (owned or is_shipped(name, previous, config, home) or installer._is_legacy_mcp(name, previous)):
                skipped.append(name)
                continue
            if previous != config:
                updated.append(name)
        else:
            added.append(name)
        current[name] = config
        claimed.append(name)
    existing["mcpServers"] = current
    installer.save_json(path, existing)
    installer._state_mark_foreign_mcp(set(skipped))
    installer._state_claim_mcp(set(claimed))
    if added:
        installer._cprint(f"  [OK] Added user-scope MCP servers  : {', '.join(added)}")
    if updated:
        installer._cprint(f"  [OK] Updated user-scope MCP servers: {', '.join(updated)}")
    if skipped:
        installer._cprint(
            f"  [!!] Kept your existing MCP server(s), not overwritten: {', '.join(sorted(skipped))}\n"
            "       A profile defines the same name. Rename one to let the profile's version apply."
        )
    if not added and not updated and not skipped:
        installer._cprint(f"  [--] User-scope MCP servers unchanged: {', '.join(servers)}")
