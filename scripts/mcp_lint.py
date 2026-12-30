"""Lint of the shared MCP server: what each category under hooks/mcp registers, and how the server is built.

    python -m scripts.mcp_lint

Prints one line per fault and exits 1 on any. It needs the FastMCP release the server runs on.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import inspect
import os
import pkgutil
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("hooks/mcp", "scripts/mcp_serving")
OLD_SERVER = "mcp.server.fastmcp"
PRIVATE_MANAGER = re.compile(r"_\w*manager")
PARAGRAPH_LIMIT = 1_024
READERS = frozenset({"read", "list", "show", "status", "lookup"})
PROBE = "lint_probe"
DETAIL = "detail only the log may hold"
EVERY_TOOL = {
    "AGENTIHOOKS_SESSION_CATALOG": "lint",
    "AGENTIHOOKS_SESSION_ALIASES": "1",
    "AGENTIHOOKS_DOCTRINE_SAMPLER": "borrow_caller_model",
}
Register = Callable[[Any], object]
Build = Callable[[], Any]


def _old_server(node: ast.AST) -> bool:
    if isinstance(node, ast.Import):
        return any(name.name.startswith(OLD_SERVER) for name in node.names)
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        return any(f"{module}.{name.name}".startswith(OLD_SERVER) for name in node.names)
    return False


def _reached(node: ast.AST) -> str:
    """The attribute an expression reads, by a dot or by getattr with its name written out."""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
        named = node.args[1] if len(node.args) > 1 else None
        if isinstance(named, ast.Constant) and isinstance(named.value, str):
            return named.value
    return ""


def source_faults(name: str, text: str) -> list[str]:
    """The old server's import and every reach into a private manager in one module."""
    faults: list[str] = []
    for node in ast.walk(ast.parse(text)):
        if _old_server(node):
            faults.append(f"{name} imports the old server {OLD_SERVER}")
        if (reached := _reached(node)) and PRIVATE_MANAGER.fullmatch(reached):
            faults.append(f"{name} reaches into the private {reached}")
    return faults


def instruction_faults(name: str, text: str) -> list[str]:
    """Instructions past their limit, or whose opening a client that shows only the start would cut inside a sentence."""
    from scripts.profiles.doctrine_check import BUDGETS

    faults: list[str] = []
    if len(text) > BUDGETS["instructions"]:
        faults.append(f"{name} says {len(text)} characters of instructions, over {BUDGETS['instructions']}")
    opening = text.split("\n\n", 1)[0].rstrip()
    if len(opening) > BUDGETS["opening"] or not opening.endswith((".", "!", "?")):
        faults.append(f"{name} opens its instructions with no whole sentence within {BUDGETS['opening']} characters")
    return faults


def _tool_faults(where: str, tool: Any) -> Iterator[str]:
    paragraph = (tool.description or "").split("\n\n", 1)[0]
    if len(paragraph) > PARAGRAPH_LIMIT:
        yield f"{where} opens its docstring with {len(paragraph)} characters, over {PARAGRAPH_LIMIT}"
    reads = tool.annotations is not None and tool.annotations.read_only_hint
    if READERS & set(tool.name.split("_")) and not reads:
        yield f"{where} only reads by its name and carries no read only hint"


async def registration_faults(category: str, register: Register) -> list[str]:
    """What one category registers on an empty server: blocking functions, long docstrings, readers without the hint."""
    from fastmcp import FastMCP

    server: FastMCP[Any] = FastMCP(PROBE)
    register(server)
    tools = await server.list_tools()
    components = [*tools, *await server.list_resource_templates(), *await server.list_prompts()]
    faults: list[str] = []
    for component in components:
        function = getattr(component, "fn", None)
        if function is not None and not inspect.iscoroutinefunction(function):
            faults.append(f"{category} registers {component.name} as a blocking function")
    for tool in tools:
        faults += _tool_faults(f"{category} tool {tool.name}", tool)
    return faults


async def server_faults(build: Build) -> list[str]:
    """Whether the built server refuses a second component of one name and keeps the detail of an error to itself."""
    from fastmcp import Client

    async def broken() -> str:
        raise RuntimeError(DETAIL)

    faults: list[str] = []
    server = build()
    server.tool(name=PROBE)(broken)
    async with Client(server) as client:
        result = await client.call_tool(PROBE, raise_on_error=False)
    if DETAIL in str(result.content):
        faults.append("the server shows a caller the detail of an unexpected error")
    try:
        server.tool(name=PROBE)(broken)
    except ValueError:
        return faults
    return [*faults, "the server takes a second tool of one name without an error"]


def discovered() -> dict[str, Register]:
    from hooks import mcp
    from hooks.mcp import tools

    names = {
        f"{package.__name__}.{found.name}"
        for package in (mcp, tools)
        for found in pkgutil.iter_modules(package.__path__)
        if not found.name.startswith("_") and not found.ispkg
    }
    modules = {name: importlib.import_module(name) for name in sorted(names)}
    return {name: module.register for name, module in modules.items() if hasattr(module, "register")}


def _files(roots: Sequence[str]) -> list[Path]:
    return [path for root in roots for path in sorted((ROOT / root).rglob("*.py"))]


async def faults() -> list[str]:
    """Every fault of the server this checkout ships."""
    from hooks.mcp import build_server
    from scripts.profiles import sidecar

    found: list[str] = []
    for path in _files(SOURCES):
        found += source_faults(path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8"))
    package = sidecar.load(sidecar.PACKAGE, sidecar.registered([sidecar.PACKAGE]))
    found += instruction_faults(sidecar.NAME, package.instructions if package else "")
    with mock.patch.dict(os.environ, EVERY_TOOL):
        for category, register in discovered().items():
            found += await registration_faults(category, register)
    return found + await server_faults(lambda: build_server([]))


def main() -> int:
    found = asyncio.run(faults())
    for fault in found:
        print(f"FAULT: {fault}")
    print(f"{len(found)} faults")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
