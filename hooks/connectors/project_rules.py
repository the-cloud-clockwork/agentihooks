"""The rules of a repository for a harness that does not read ``.claude/rules`` itself. An example: no profile names it.

Claude Code loads those files on its own, so there the connector says nothing. The tool of its provider reads one file
on request in every harness.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.connectors.contract import Block, Event

if TYPE_CHECKING:
    from fastmcp.server.providers import Provider

FOLDER = Path(".claude", "rules")
DIGEST = "digest"


def _rules(cwd: str) -> dict[str, Path]:
    """The rule files of the repository around a folder by name; a file that leads out of the repository is no rule."""
    from hooks.context.project_bridge import _repo_root  # pyright: ignore[reportPrivateUsage]

    root = _repo_root(cwd)
    if root is None:
        return {}
    files = sorted((root / FOLDER).glob("*.md"))
    return {
        path.name: path
        for path in files
        if path.name != "README.md" and path.is_file() and path.resolve().is_relative_to(root.resolve())
    }


def _text(rules: Mapping[str, Path]) -> str:
    parts = [f"--- {(FOLDER / name).as_posix()} ---\n{path.read_text().strip()}" for name, path in rules.items()]
    return "\n\n".join(parts)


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
    every = 20

    def _changed(self, event: Event) -> list[Block]:
        """The rules when they differ from those this session last got."""
        from hooks.targets.capabilities import loads_project_rules

        if loads_project_rules(event.target):
            return []
        text = _text(_rules(event.cwd))
        digest = hashlib.sha256(text.encode()).hexdigest()
        if not text or event.state.get(DIGEST) == digest:
            return []
        event.state[DIGEST] = digest
        return [Block(text, title="Rules of this repository")]

    def start(self, event: Event) -> list[Block]:
        event.state.clear()
        return self._changed(event)

    def prompt(self, event: Event) -> list[Block]:
        return []

    def refresh(self, event: Event) -> list[Block]:
        return self._changed(event)

    def compact(self, event: Event) -> None:
        event.state.clear()

    def status(self, event: Event) -> dict[str, Any]:
        from hooks.targets.capabilities import loads_project_rules

        return {"rules": list(_rules(event.cwd)), "read_by_the_harness": loads_project_rules(event.target)}

    def provider(self) -> Provider:
        from fastmcp.server.providers import LocalProvider

        from hooks.mcp._tools import tool

        offered = LocalProvider()
        tool(offered, reads=True, name="read")(read_rule)
        return offered


def connector() -> ProjectRules:
    return ProjectRules()
