"""The project banner of a repository for a harness that does not load the ``.claude`` tree itself.

Claude Code loads the rules and its project memory on its own, so there the connector says nothing. The
resources of its provider list and read the rule files on request in every harness.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from hooks.connectors.contract import Block, Cadence, Event

if TYPE_CHECKING:
    from fastmcp.server.providers import Provider

DIGEST = "digest"
RULES_URI = "project://rules"
JSON = "application/json"
MAX_CHARS = 12_000


def _root(cwd: str) -> Path | None:
    from hooks.context.project_bridge import _repo_root  # pyright: ignore[reportPrivateUsage]

    return _repo_root(cwd)


def _rules(cwd: str) -> dict[str, Path]:
    from hooks.context.project_bridge import rule_files

    root = _root(cwd)
    return rule_files(root) if root else {}


def _folder(folder: str) -> str:
    """The folder asked for as the caller means it, or the one the caller works in."""
    from hooks.mcp._session import caller_folder, caller_path

    return caller_path(folder) if folder else caller_folder()


def rules_resource(folder: str = "") -> str:
    """The root of a repository, its rule files and the address each is read at.

    Args:
        folder: a folder in the repository; empty means the caller's own folder.
    """
    from fastmcp.exceptions import ResourceError

    from hooks.context.project_bridge import RULES

    try:
        asked = _folder(folder)
    except ValueError as exc:
        raise ResourceError(str(exc)) from exc
    names = list(_rules(asked))
    query = f"?folder={quote(asked, safe='')}" if folder else ""
    listed = {
        "root": str(_root(asked) or ""),
        "rules": [(RULES / name).as_posix() for name in names],
        "addresses": [f"{RULES_URI}/{quote(name, safe='')}{query}" for name in names],
    }
    return json.dumps(listed, ensure_ascii=False)


def rule_resource(name: str, folder: str = "") -> str:
    """The text of one rule file of a repository.

    Args:
        name: the file, such as python-files.md.
        folder: a folder in the repository; empty means the caller's own folder.
    """
    from fastmcp.exceptions import ResourceError

    try:
        rules = _rules(_folder(folder))
        if name not in rules:
            raise ResourceError(f"no rule {name}; there are: {', '.join(rules) or 'none'}")
        return rules[name].read_text()
    except (OSError, ValueError) as exc:
        raise ResourceError(str(exc)) from exc


class ProjectRules:
    name = "project-rules"
    settings_prefix = "PROJECT_BRIDGE_"
    every = 0
    own_scheme = True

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
        from fastmcp.resources import ResourceSecurity
        from fastmcp.server.providers import LocalProvider

        from hooks.mcp._tools import off_loop

        def own_rules() -> str:
            """The root of the caller's repository, its rule files and the address each is read at."""
            return rules_resource()

        offered = LocalProvider()
        # A folder is an absolute path, and a name is only looked up among the files the repository holds.
        security = ResourceSecurity(exempt_params={"folder", "name"})
        offered.resource(RULES_URI, name="project_rules", mime_type=JSON)(off_loop(own_rules))
        offered.resource(f"{RULES_URI}{{?folder}}", name="project_rules_of", mime_type=JSON, security=security)(
            off_loop(rules_resource)
        )
        offered.resource(
            f"{RULES_URI}/{{name}}{{?folder}}", name="project_rule", mime_type="text/markdown", security=security
        )(off_loop(rule_resource))
        return offered


def connector() -> ProjectRules:
    return ProjectRules()
