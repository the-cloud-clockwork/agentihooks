"""Profile homes for tests of the shared MCP server, and callers that name one in their request."""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hooks.context import profile_chain
from scripts.profiles import doctrine

if TYPE_CHECKING:
    from fastmcp import Client, FastMCP

HEADER = "x-agentihooks-claude-config-dir"


def write_home(
    root: Path,
    docs: Mapping[str, str],
    *,
    role: str = "",
    instructions: str = "",
    assets: Mapping[str, Mapping[str, str]] | None = None,
    connectors: tuple[str, ...] = (),
    roles: Mapping[str, list[str]] | None = None,
) -> Path:
    """A home that keeps these documents; the text of a skill/ id is also its SKILL.md."""
    (root / doctrine.DIR / "docs").mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, str]] = []
    for position, (key, text) in enumerate(docs.items()):
        file = f"{doctrine.DIR}/docs/{position:03d}.md"
        (root / file).write_text(text)
        group = key.partition("#")[0]
        rows.append({"id": key, "group": group, "description": f"about {key}", "place": "demand", "file": file})
        if key.startswith("skill/"):
            folder = root / doctrine.DIR / "skills" / key.removeprefix("skill/")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "SKILL.md").write_text(text)
    sections: dict[str, Any] = {}
    for position, (key, files) in enumerate((assets or {}).items()):
        kept = {name: f"{doctrine.DIR}/assets/{position:03d}/{name}" for name in files}
        for name, text in files.items():
            (root / kept[name]).parent.mkdir(parents=True, exist_ok=True)
            (root / kept[name]).write_text(text)
        sections[key] = {"digest": f"digest of {key}", "triggers": ["edit"], "enforcements": [], "assets": kept}
    for key, named in (roles or {}).items():
        sections[key] = {"digest": "", "triggers": [], "enforcements": [], "assets": {}, "roles": named}
    record: dict[str, Any] = {"home": str(root), "aliases": {}, "docs": rows, "connectors": list(connectors)}
    record["sidecar"] = {"instructions": instructions, "sections": sections}
    (root / doctrine.DIR / doctrine.INDEX).write_text(json.dumps(record))
    if role:
        (root / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": [profile_chain.PACKAGE_PREFIX + role]}))
    return root


def skill(name: str, body: str = "Do it.") -> str:
    return f"---\nname: {name}\ndescription: Does {name}\n---\n\n{body}\n"


def caller(
    server: FastMCP[Any], home: Path | None, *, sent: Mapping[str, str] | None = None, **options: Any
) -> AbstractAsyncContextManager[Client[Any]]:
    """A client whose requests name this home and carry these headers, over the whole HTTP stack without a port."""
    from fastmcp.utilities.tests import asgi_client

    headers = {**({HEADER: str(home)} if home else {}), **(sent or {})}
    return asgi_client(server, headers=headers, cache=False, **options)


async def read_text(client: Client[Any], uri: str) -> str:
    """The text a resource read answers with; a blob is no answer to it."""
    from mcp.types import TextResourceContents

    content = (await client.read_resource(uri))[0]
    assert isinstance(content, TextResourceContents)
    return content.text


async def text_of(client: Client[Any], tool: str, **arguments: Any) -> str:
    from scripts import mcp_client

    return mcp_client.texts(await client.call_tool_mcp(tool, arguments))[0]


async def reply(client: Client[Any], tool: str, **arguments: Any) -> dict[str, Any]:
    return json.loads(await text_of(client, tool, **arguments))


async def typed(client: Client[Any], name: str, line: str) -> str:
    """The prompt as Claude Code asks for it: one word or quoted phrase for each argument, the rest dropped."""
    prompt = next(found for found in await client.list_prompts() if found.name == name)
    sent = dict(zip([argument.name for argument in prompt.arguments or []], shlex.split(line), strict=False))
    result = await client.get_prompt(name, sent)
    return "\n".join(getattr(message.content, "text", "") for message in result.messages)
