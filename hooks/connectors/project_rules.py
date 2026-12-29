"""The project banner of a repository for a harness that does not load the ``.claude`` tree itself.

Claude Code loads the rules and its project memory on its own, so there the connector says nothing. The resource and
the tool of its provider list and read the rule files on request in every harness.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.connectors.contract import Block, Cadence, Event

if TYPE_CHECKING:
    from fastmcp.server.providers import Provider

DIGEST = "digest"
RULES_URI = "project://rules"
MAX_CHARS = 12_000


def _root(cwd: str) -> Path | None:
    from hooks.context.project_bridge import _repo_root  # pyright: ignore[reportPrivateUsage]

    return _repo_root(cwd)


def _rules(cwd: str) -> dict[str, Path]:
    from hooks.context.project_bridge import rule_files

    root = _root(cwd)
    return rule_files(root) if root else {}


def rules_resource() -> str:
    """The root of the caller's repository and its rule files; the read tool gives the text of one."""
    from fastmcp.exceptions import ResourceError

    from hooks.context.project_bridge import RULES
    from hooks.mcp._session import caller_folder

    try:
        folder = caller_folder()
    except ValueError as exc:
        raise ResourceError(str(exc)) from exc
    files = [(RULES / name).as_posix() for name in _rules(folder)]
    return json.dumps({"root": str(_root(folder) or ""), "rules": files}, ensure_ascii=False)


def read_rule(folder: str = "", name: str = "") -> str:
    """Read one rule file of a repository, or list them.

    Args:
        folder: a folder in the repository; empty means the caller's own folder.
        name: the file, such as python-files.md; empty lists the names.
    """
    from hooks.mcp._session import caller_folder, caller_path

    try:
        rules = _rules(caller_path(folder) if folder else caller_folder())
        if not name:
            return json.dumps({"success": True, "rules": list(rules)})
        if name not in rules:
            return json.dumps({"success": False, "error": f"no rule {name}; there are: {', '.join(rules) or 'none'}"})
        return json.dumps({"success": True, "name": name, "text": rules[name].read_text()}, ensure_ascii=False)
    except (OSError, ValueError) as exc:
        return json.dumps({"success": False, "error": str(exc)})


class ProjectRules:
    name = "project-rules"
    settings_prefix = "PROJECT_BRIDGE_"
    every = 0

    def cadence(self) -> Cadence:
        from hooks import config

        return Cadence(every=None, on_compact=True, max_chars=config.PROJECT_BRIDGE_MAX_BYTES or MAX_CHARS)

    def _changed(self, event: Event) -> list[Block]:
        """The project banner when it differs from the one this session last got."""
        from hooks import config
        from hooks.context.project_bridge import build_banner
        from hooks.targets.capabilities import loads_project_rules

        if not config.PROJECT_BRIDGE_ENABLED or loads_project_rules(event.target):
            return []
        root = _root(event.cwd)
        text = build_banner(root) if root else ""
        digest = hashlib.sha256(text.encode()).hexdigest()
        if not text or event.state.get(DIGEST) == digest:
            return []
        event.state[DIGEST] = digest
        return [Block(text)]

    def start(self, event: Event) -> list[Block]:
        from hooks import config
        from hooks.context.project_bridge import link_repo_skills

        event.state.clear()
        if config.PROJECT_BRIDGE_ENABLED:
            link_repo_skills(event.cwd, event.target)
        return self._changed(event)

    def prompt(self, event: Event) -> Sequence[Block]:
        return []

    def refresh(self, event: Event) -> list[Block]:
        return self._changed(event)

    def compact(self, event: Event) -> None:
        event.state.clear()

    def status(self, event: Event) -> dict[str, Any]:
        from hooks import config
        from hooks.context.project_bridge import memory_file
        from hooks.mcp._session import caller_environ
        from hooks.targets.capabilities import loads_project_rules

        root = _root(event.cwd)
        rules = list(_rules(event.cwd))
        memory = memory_file(root, caller_environ()) if root else None
        return {
            "root": str(root or ""),
            "count": len(rules),
            "rules": rules,
            "memory": str(memory or ""),
            "read_by_the_harness": loads_project_rules(event.target),
            "settings": {name: value for name, value in vars(config).items() if name.startswith(self.settings_prefix)},
        }

    def provider(self) -> Provider:
        from fastmcp.server.providers import LocalProvider

        from hooks.mcp._tools import off_loop, tool

        offered = LocalProvider()
        tool(offered, reads=True, name="read")(read_rule)
        offered.resource(RULES_URI, name="project_rules", mime_type="application/json")(off_loop(rules_resource))
        return offered


def connector() -> ProjectRules:
    return ProjectRules()
