from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote

from scripts.feature_checks.mcp_template_resources import home, run

if TYPE_CHECKING:
    from fastmcp import Client

SOURCES = {
    "release_dance": ("CI-MANIFESTO#4.1", "skill/dev-cycle"),
    "audit_ci": ("DELIVERY-REQUIREMENTS-MANIFESTO#0", "skill/audit-ci"),
    "handoff": ("rule/handoffs", "skill/handoff"),
    "init_swarm": ("skill/init-swarm",),
    "take_master": ("skill/take-master",),
}
TEMPLATES = {
    "handoff": "template://handoff/handoff-v2",
    "init_swarm": "template://ledger/ledger-content",
    "take_master": "template://ledger/ledger-content",
}


def prepare(root: Path) -> None:
    from scripts.profiles import doctrine

    home(root, "package:engineer")
    docs = root / doctrine.DIR / "docs"
    docs.mkdir()
    rows: list[dict[str, str]] = []
    sections = {}
    for position, source in enumerate(dict.fromkeys(source for sources in SOURCES.values() for source in sources)):
        text = f"workflow source {source}"
        if source.startswith("skill/"):
            name = source.removeprefix("skill/")
            text = f"---\nname: {name}\ndescription: Workflow check\n---\n\n{text}\n"
            folder = root / doctrine.DIR / "skills" / name
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text(text)
        file = f"{doctrine.DIR}/docs/{position:03d}.md"
        (root / file).write_text(text)
        rows.append(
            {"id": source, "group": source.partition("#")[0], "description": source, "place": "demand", "file": file}
        )
        sections[source] = {"digest": f"digest of {source}", "triggers": [], "enforcements": [], "assets": {}}
    (root / doctrine.DIR / doctrine.INDEX).write_text(
        json.dumps(
            {
                "home": str(root),
                "aliases": {},
                "docs": rows,
                "connectors": ["project-rules"],
                "sidecar": {"sections": sections},
            }
        )
    )


def content_matches(name: str, text: str, sources: tuple[str, ...]) -> bool:
    if "Asked for: current work" not in text:
        return False
    for source in sources:
        if f"workflow source {source}" not in text or f"digest of {source}" not in text:
            return False
        if source.startswith("skill/") and f"skill://{source.removeprefix('skill/')}/SKILL.md" not in text:
            return False
    if name in TEMPLATES and TEMPLATES[name] not in text:
        return False
    if name == "release_dance":
        return (
            "publish this repository" in text
            and "check its version" in text
            and "private surrounding text" not in text
            and "unrelated trailing text" not in text
        )
    return True


async def whole_request_arrives(client: Client[Any], name: str) -> bool:
    line = "current work of this whole session"
    prompt = next(row for row in await client.list_prompts() if row.name == name)
    sent = dict(zip([row.name for row in prompt.arguments or []], line.split(), strict=False))
    result = await client.get_prompt(name, sent)
    return any(f"Asked for: {line}\n" in getattr(row.content, "text", "") for row in result.messages)


async def verify(client: Client[Any], name: str, sources: tuple[str, ...]) -> bool:
    result = await client.get_prompt(name, {"request": "current work"})
    text = "\n".join(getattr(row.content, "text", "") for row in result.messages)
    if not result.messages or any(row.role != "user" for row in result.messages):
        return False
    if not content_matches(name, text, sources):
        return False
    if not await whole_request_arrives(client, name):
        return False
    for uri in re.findall(r"(?m)^(?:skill|template)://\S+", text):
        if not await client.read_resource(uri):
            return False
    via_tool = await client.call_tool("get_prompt", {"name": name, "arguments": {"request": "current work"}})
    if not any(content_matches(name, getattr(row, "text", ""), sources) for row in via_tool.content):
        return False
    for arguments in ({"unknown": "value"}, {"request": "x" * 4001}):
        try:
            await client.get_prompt(name, arguments)
        except Exception:
            pass
        else:
            return False
    return True


async def rules_arrive(client: Client[Any], package: Path) -> bool:
    nested = f"?folder={quote(str(package), safe='')}"
    for address, text in {
        "workflow.md": "Use this repository's workflow.\n",
        f"workflow.md{nested}": "Use this package's workflow.\n",
        f"root.md{nested}": "Holds everywhere.\n",
    }.items():
        (rule,) = await client.read_resource(f"project://rules/{address}")
        if getattr(rule, "text", "") != text:
            return False
    return True


def slot_directory(root: Path, repo: Path) -> dict[str, str] | None:
    from unittest.mock import patch

    from scripts.routing import claude_ai

    slot = root.parent / "slot"
    with (
        patch.object(claude_ai.login, "numbers", return_value=[1]),
        patch.object(claude_ai.login, "home", return_value=slot),
        patch.object(claude_ai, "_home", return_value=root),
    ):
        child = claude_ai.session({"PWD": str(root), "AGENTIHOOKS_CALLER_CWD": str(root)}, slot, root.name)
    if (
        child.get("PWD") == str(repo)
        and child.get("AGENTIHOOKS_CALLER_CWD") == str(repo)
        and child.get("CLAUDE_CONFIG_DIR") == str(root)
        and child.get(claude_ai.STORE) == str(slot)
    ):
        return child
    return None


async def inspect(root: Path) -> bool:
    from fastmcp.utilities.tests import asgi_client

    from hooks.mcp import build_server
    from hooks.mcp.__main__ import caller_headers
    from hooks.mcp._session import set_env_fallback_allowed

    prepare(root)
    repo = root.parent / "repo"
    repo.mkdir()
    (repo / "CLAUDE.md").write_text(
        "# Repository\nprivate surrounding text\n## Release dance\npublish this repository\n"
        "### Verify\ncheck its version\n## Other\nunrelated trailing text\n"
    )
    rules = repo / ".claude" / "rules"
    rules.mkdir(parents=True)
    (rules / "workflow.md").write_text("Use this repository's workflow.\n")
    (rules / "root.md").write_text("Holds everywhere.\n")
    package = repo / "packages" / "hub"
    (package / ".claude" / "rules").mkdir(parents=True)
    (package / ".claude" / "rules" / "workflow.md").write_text("Use this package's workflow.\n")
    command = ["git", "init", "-q", str(repo)]
    process = await asyncio.create_subprocess_exec(*command)
    if returncode := await process.wait():
        raise subprocess.CalledProcessError(returncode, command)
    set_env_fallback_allowed(False)
    os.chdir(repo)
    child = slot_directory(root, repo)
    if child is None:
        return False
    os.environ.update(child)
    os.environ["PWD"] = str(root)
    os.chdir(root)
    headers = caller_headers()
    if headers.get("x-agentihooks-helper-pwd") != str(root):
        return False
    connection = cast(
        "AbstractAsyncContextManager[Client[Any]]",
        asgi_client(
            build_server(["doctrine", "disclosure", "connectors"]),
            headers=headers,
            cache=False,
        ),
    )
    async with connection as client:
        if not SOURCES.keys() <= {row.name for row in await client.list_prompts()}:
            return False
        for name, sources in SOURCES.items():
            if not await verify(client, name, sources):
                return False
        return await rules_arrive(client, package)


def probe(root: Path) -> bool:
    try:
        return asyncio.run(inspect(root))
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return False


def read() -> bool:
    return run(__name__)


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
