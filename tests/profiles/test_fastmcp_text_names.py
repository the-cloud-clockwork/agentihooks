"""Every FastMCP and MCP SDK name the package's texts teach exists in the installed release, and its server runs."""

import ast
import importlib
import inspect
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
SKILL = PACKAGE / "skills" / "fastmcp-build"
MIGRATION = SKILL / "references" / "migration.md"
SERVER = SKILL / "templates" / "server.py"
TEXTS = [PACKAGE / "manifestos" / "FASTMCP-MANIFESTO.md", *sorted(SKILL.rglob("*.md"))]
BLOCK = re.compile(r"^```python\n(.*?)^```", re.M | re.S)
SHELL = re.compile(r"^ *```bash\n(.*?)^ *```", re.M | re.S)
CODE = re.compile(r"`([^`\n]+)`")
DOTTED = re.compile(r"(?:fastmcp|mcp|FastMCP|Client|Context|client|ctx)(?:\.\w+)+")
BARE = re.compile(r"(?<![\w./\"'{])(?:[a-z]+(?:_[a-z]+)+(?![\w./])|[a-z]+(?==))")
OWNERS = [
    "FastMCP",
    "FastMCP.enable",
    "FastMCP.mount",
    "FastMCP.tool",
    "Client",
    "fastmcp.FastMCP.run_http_async",
    "fastmcp.client.transports.StreamableHttpTransport",
    "fastmcp.server.dependencies",
    "fastmcp.server.dependencies.get_http_headers",
    "fastmcp.server.middleware.Middleware",
    "fastmcp.server.middleware.Middleware.on_call_tool",
    "fastmcp.server.middleware.rate_limiting.RateLimitingMiddleware",
    "fastmcp.server.middleware.response_limiting.ResponseLimitingMiddleware",
    "mcp.types.CallToolResult",
    "mcp.types.ResourceTemplate",
    "mcp.types.Tool",
    "mcp.types.ToolAnnotations",
]
ROW = re.compile(r"^\| (`[^|]*`) \| (.*) \|$", re.M)
OBJECTS = {"mcp": "FastMCP", "client": "Client", "ctx": "Context"}
FORWARDS = {"FastMCP.run": "fastmcp.FastMCP.run_http_async", "fastmcp.utilities.tests.asgi_client": "fastmcp.Client"}


def _resolve(name: str) -> object:
    """What a dotted name means in the installed packages; ImportError or AttributeError when nothing does."""
    head, *rest = name.split(".")
    if head in OBJECTS.values():
        found: object = getattr(importlib.import_module("fastmcp"), head)
    else:
        found = importlib.import_module(head)
        path = head
        while rest and inspect.ismodule(found):
            path = f"{path}.{rest[0]}"
            try:
                found = getattr(found, rest[0])
            except AttributeError:
                found = importlib.import_module(path)
            rest.pop(0)
    for part in rest:
        found = getattr(found, part)
    return found


def _prose_names(text: str) -> Iterator[str]:
    """The dotted names in inline code and shell blocks, an instance spelled as its class."""
    for code in [*CODE.findall(BLOCK.sub("", text)), *SHELL.findall(text)]:
        for name in DOTTED.findall(code):
            head, _, rest = name.partition(".")
            module = head == "mcp" and rest.split(".")[0] in ("types", "server", "client", "shared")
            yield name if module else f"{OBJECTS.get(head, head)}.{rest}"


def _bare_names(text: str) -> set[str]:
    """The arguments and fields that inline code names without their owner."""
    return {name for code in CODE.findall(BLOCK.sub("", text)) for name in BARE.findall(code)}


def _known_words() -> set[str]:
    """Every parameter, attribute and field of the things the texts write arguments and fields for."""
    known: set[str] = set()
    for owner in map(_resolve, OWNERS):
        known |= {*dir(owner), *getattr(owner, "model_fields", {})}
        if callable(owner):
            known |= set(inspect.signature(owner).parameters)
    return known


def _parameters(name: str, target: Callable[..., Any]) -> set[str]:
    known = {*inspect.signature(target).parameters, *getattr(target, "model_fields", {})}
    if name in FORWARDS:
        known |= _parameters("", _resolve(FORWARDS[name]))  # type: ignore[arg-type]
    return known


def _imported(tree: ast.Module) -> dict[str, str]:
    """The local name of each thing imported from either package, with its dotted name."""
    return {
        alias.asname or alias.name: f"{node.module}.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in ("fastmcp", "mcp")
        for alias in node.names
    }


def _called(node: ast.Call, imported: dict[str, str]) -> str | None:
    """The dotted name a call reaches, None when it is not one of the two packages'."""
    if isinstance(node.func, ast.Name):
        return imported.get(node.func.id)
    if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
        owner = {**OBJECTS, "server": "FastMCP"}.get(node.func.value.id)
        return owner and f"{owner}.{node.func.attr}"
    return None


def _fault(name: str, keywords: list[str]) -> Iterator[str]:
    try:
        target = _resolve(name)
    except (ImportError, AttributeError) as exc:
        yield f"{name}: {exc}"
        return
    if keywords and callable(target):
        known = _parameters(name, target)
        yield from (f"{name} takes no {word}" for word in keywords if word not in known)


def _call_faults(source: str) -> Iterator[str]:
    """Every import, attribute and keyword of a Python text that the installed packages do not have."""
    tree = ast.parse(source)
    imported = _imported(tree)
    for name in imported.values():
        yield from _fault(name, [])
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (name := _called(node, imported)):
            yield from _fault(name, [word.arg for word in node.keywords if word.arg])


def _gone(text: str) -> list[str]:
    return [name for first, _ in ROW.findall(text) for name in CODE.findall(first)]


@pytest.mark.parametrize("path", TEXTS, ids=lambda path: path.name)
@pytest.mark.feature("fastmcp-text-names-exist")
def test_every_name_in_the_prose_exists(path: Path) -> None:
    text = path.read_text()
    gone = set(_gone(text)) if path == MIGRATION else set()
    faults: list[str] = []
    for name in dict.fromkeys(_prose_names(text)):
        try:
            _resolve(name)
        except (ImportError, AttributeError) as exc:
            if name not in gone:
                faults.append(f"{name}: {exc}")

    assert faults == []


@pytest.mark.parametrize("path", TEXTS, ids=lambda path: path.name)
@pytest.mark.feature("fastmcp-text-names-exist")
def test_every_bare_argument_and_field_in_the_prose_exists(path: Path) -> None:
    text = path.read_text()
    gone = set(_gone(text)) if path == MIGRATION else set()

    assert _bare_names(text) - gone - _known_words() == set()


@pytest.mark.feature("fastmcp-text-names-exist")
def test_a_planted_false_argument_is_found() -> None:
    assert _bare_names("Set `stateless_htp=True` and `list_page_sizes`.") - _known_words() == {
        "stateless_htp",
        "list_page_sizes",
    }


@pytest.mark.parametrize("path", [*TEXTS, SERVER], ids=lambda path: path.name)
@pytest.mark.feature("fastmcp-text-names-exist")
def test_every_import_call_and_keyword_in_the_examples_exists(path: Path) -> None:
    text = path.read_text()
    sources = [text] if path == SERVER else BLOCK.findall(text)

    assert [fault for source in sources for fault in _call_faults(source)] == []


@pytest.mark.feature("fastmcp-text-names-exist")
def test_every_name_the_migration_page_calls_gone_is_gone() -> None:
    from fastmcp import FastMCP

    names = _gone(MIGRATION.read_text())
    dotted = [name for name in names if "." in name]
    keywords = [name for name in names if "." not in name]

    assert len(dotted) >= 9 and len(keywords) >= 11
    for name in dotted:
        with pytest.raises((ImportError, AttributeError)):
            _resolve(name)
    for keyword in keywords:
        old: dict[str, Any] = {keyword: None}
        with pytest.raises(TypeError, match=keyword):
            FastMCP("old", **old)


@pytest.mark.parametrize(
    ("planted", "fault"),
    [
        ("from fastmcp import Gone\n", "fastmcp.Gone"),
        ("from fastmcp import FastMCP\nmcp = FastMCP('x', prot=1)\n", "takes no prot"),
        ("mcp.toool()\n", "FastMCP.toool"),
        ("mcp.run(hots='x')\n", "FastMCP.run takes no hots"),
    ],
)
@pytest.mark.feature("fastmcp-text-names-exist")
def test_a_planted_false_name_is_found(planted: str, fault: str) -> None:
    assert any(fault in found for found in _call_faults(planted))


@pytest.mark.parametrize("path", sorted((SKILL / "references").glob("*.md")), ids=lambda path: path.name)
@pytest.mark.feature("fastmcp-text-names-exist")
def test_every_example_runs(path: Path) -> None:
    for source in BLOCK.findall(path.read_text()):
        exec(compile(source, str(path), "exec"), {"__name__": "example"})


@pytest.mark.parametrize("path", [SERVER, *sorted((SKILL / "references").glob("*.md"))], ids=lambda path: path.name)
@pytest.mark.feature("fastmcp-text-names-exist")
async def test_every_example_tool_carries_annotations_and_describes_its_arguments(path: Path, tmp_path: Path) -> None:
    from fastmcp import FastMCP

    text = path.read_text()
    sources = [text] if path == SERVER else BLOCK.findall(text)
    tools: list[Any] = []
    for source in sources:
        space: dict[str, Any] = {"__name__": "example"}
        exec(compile(source, str(path), "exec"), space)
        server = space["build_server"](tmp_path) if path == SERVER else space.get("mcp")
        for provider in server.providers if isinstance(server, FastMCP) else []:
            tools += await provider.list_tools()

    assert len(tools) == sum(len(re.findall(r"^ *@mcp\.tool\b", source, re.M)) for source in sources)
    assert [tool.name for tool in tools if tool.annotations is None] == []
    properties = [(tool.name, name, row) for tool in tools for name, row in tool.parameters["properties"].items()]
    assert [(tool, name) for tool, name, row in properties if not row.get("description")] == []


@pytest.mark.feature("fastmcp-text-names-exist")
def test_the_migration_page_pins_what_the_package_pins() -> None:
    pins = re.findall(r'^    "((?:fastmcp|mcp)[<>=][^"]*)"', (PACKAGE.parents[1] / "pyproject.toml").read_text(), re.M)

    assert len(pins) == 2
    assert all(f"`{pin}`" in MIGRATION.read_text() for pin in pins)


@pytest.mark.feature("fastmcp-text-names-exist")
async def test_the_server_template_answers_and_refuses(tmp_path: Path) -> None:
    from fastmcp import Client
    from fastmcp.exceptions import ToolError
    from fastmcp.utilities.tests import asgi_client

    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "first.md").write_text("# First\n")
    (folder / "long.md").write_text("x" * 200_000)
    (tmp_path / "outside.md").write_text("secret")
    space: dict[str, Any] = {"__name__": "server"}
    exec(compile(SERVER.read_text(), str(SERVER), "exec"), space)
    server = space["build_server"](folder)

    async with cast(Any, Client(server)) as client:
        tools = await client.list_tools()
        assert sorted(tool.name for tool in tools) == ["list_notes", "read_note", "whoami"]
        assert all(tool.annotations and tool.annotations.read_only_hint for tool in tools)
        assert (await client.call_tool("list_notes")).data == ["first", "long"]
        assert (await client.call_tool("read_note", {"note": "first"})).data == "# First\n"
        assert (await client.read_resource("note://first"))[0].text == "# First\n"
        assert "read_note" in (await client.get_prompt("review_note", {"note": "first"})).messages[0].content.text
        cut = (await client.call_tool("read_note", {"note": "long"}, raise_on_error=False)).content[0].text
        assert len(cut) <= 80_000 and "truncated" in cut
        for note in ("../outside", "gone"):
            with pytest.raises(ToolError, match="list_notes shows the names"):
                await client.call_tool("read_note", {"note": note})
        with pytest.raises(ToolError, match="names no caller"):
            await client.call_tool("whoami")
    async with asgi_client(server, headers={"x-notes-caller": "one"}) as client:
        assert (await client.call_tool("whoami")).data == "one"
