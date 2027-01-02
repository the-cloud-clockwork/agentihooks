"""The reference pages of the MCP server and of doctrine name what the code has, and no link into them is dead."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hooks.connectors.contract import Connector
from hooks.doctrine import budget, schema
from hooks.mcp import _session, _tags
from hooks.mcp.tools import CATEGORY_MODULES
from scripts.mcp_serving import limits

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
SERVER = "docs/reference/mcp-server.md"
DOCTRINE = "docs/reference/doctrine.md"
CONNECTORS = "docs/reference/connectors.md"
CONTEXT = "docs/pillars/context.md"
TRANSPORT = "docs/hooks/mcp-transport.md"
PAGES = (SERVER, DOCTRINE, CONNECTORS, CONTEXT, TRANSPORT)
FENCE = re.compile(r"^(```|~~~).*?^\1", re.S | re.M)
LINK = re.compile(r"\]\((?P<path>[^)#\s:]*)(?:#(?P<anchor>[^)\s]+))?\)")
TAGS = (
    _tags.ROLE,
    _tags.CONNECTOR,
    _tags.SWARM,
    _tags.MASTER,
    _tags.CI,
    _tags.DOCTOR,
    _tags.QUOTA,
    _tags.OPERATOR,
    _tags.DOCTRINE,
    _tags.SKILL,
    _tags.TEMPLATE,
    _tags.SAMPLING,
    _tags.DEPRECATED,
)


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(page: str) -> set[str]:
    return {slug(line) for line in re.findall(r"^#+ (.+)$", FENCE.sub("", page), re.M)}


def section(page: str, heading: str) -> str:
    """The text below a second level heading, its deeper headings included."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", page, re.S | re.M)
    assert found, f"no section {heading}"
    return found[1]


def dead_links(path: Path) -> list[str]:
    faults: list[str] = []
    for link in LINK.finditer(FENCE.sub("", path.read_text(encoding="utf-8"))):
        target = (path.parent / link["path"]).resolve() if link["path"] else path
        if not target.exists():
            faults.append(link[0])
        elif link["anchor"] and target.suffix == ".md" and link["anchor"] not in anchors(target.read_text()):
            faults.append(link[0])
    return faults


def missing(page: str, names: list[str]) -> list[str]:
    return [name for name in names if f"`{name}" not in page]


@pytest.mark.feature("mcp-server-reference")
def test_the_server_page_replaces_the_tools_pages() -> None:
    assert not (ROOT / "docs/mcp-tools").exists()
    assert [page.name for page in (ROOT / "docs").rglob("*.md") if "mcp-tools/" in page.read_text("utf-8")] == []
    assert "mcp-tools/" not in text("index.md")


@pytest.mark.feature("mcp-server-reference")
def test_the_server_page_names_every_category_and_folder() -> None:
    page = text(SERVER)
    assert missing(section(page, "Categories"), list(CATEGORY_MODULES)) == []
    assert missing(section(page, "Filtering categories"), list(CATEGORY_MODULES)) == []
    folders = [f"{path.name}/" for path in (ROOT / "hooks/mcp").iterdir() if (path / "__init__.py").is_file()]
    assert missing(section(page, "Layout"), folders) == []


@pytest.mark.feature("mcp-server-reference")
def test_the_server_page_names_every_caller_header() -> None:
    headers = [_session.header(name) for name in (*_session.CALLER_VARIABLES, _session.TARGET)]
    assert missing(section(text(SERVER), "Identity"), headers) == []


@pytest.mark.feature("mcp-server-reference")
def test_the_server_page_names_every_tag() -> None:
    assert missing(section(text(SERVER), "Tags"), list(TAGS)) == []


@pytest.mark.feature("mcp-server-reference")
def test_the_server_page_states_versions_topology_and_limits() -> None:
    page = text(SERVER)
    versions = section(page, "Versions")
    assert missing(versions, ["installed_version", "version=", "brain_status", "brain_refresh"]) == []
    assert all(f"| A {kind} " in versions for kind in ("tool", "resource", "prompt"))
    topology = section(page, "Topology rule")
    assert missing(topology, ["stdio", "MCP_HOST"]) == []
    assert "**One server for each machine, over HTTP, on loopback.**" in topology
    bounds = section(page, "Limits and visibility")
    assert f"cut at {limits.RESPONSE_LIMIT:,} characters" in bounds
    assert f"pages of {limits.PAGE}," in bounds
    assert f"{limits.REQUESTS_PER_SECOND:.0f} requests a second, with a burst of {limits.BURST}" in bounds


@pytest.mark.feature("mcp-server-reference")
def test_the_doctrine_page_names_schema_layers_budgets_addresses_and_commands() -> None:
    page = text(DOCTRINE)
    described = section(page, "Schema")
    assert missing(described, [*schema.FIELDS, *schema.SECTION_FIELDS, *schema.LEVELS]) == []
    assert missing(section(page, "Layers"), ["doctrine.yaml"]) == []
    rows = dict(re.findall(r"^\| `(\w+)` \| ([\d,]+) \|", section(page, "Budgets"), re.M))
    assert {"kernel", "role", "section", "digest", "instructions"} <= rows.keys()
    assert rows == {kind: f"{budget.LIMITS[kind]:,}" for kind in rows}
    addresses = ["doctrine://index", "doctrine://manifesto/", "doctrine://rule/", "doctrine://docs/"]
    assert missing(section(page, "Addresses"), [*addresses, "doctrine://assets/"]) == []
    commands = re.findall(r'add_parser\(\s*"(\w+)"', text("scripts/doctrine/cli.py"))
    assert commands
    assert [name for name in commands if f"agentihooks doctrine {name}" not in section(page, "Commands")] == []


@pytest.mark.feature("mcp-server-reference")
def test_the_connector_page_names_every_method_of_the_protocol() -> None:
    methods = [name for name in vars(Connector) if not name.startswith("_") and callable(getattr(Connector, name))]
    assert methods
    assert missing(section(text(CONNECTORS), "The protocol"), methods) == []


@pytest.mark.feature("mcp-server-reference")
def test_the_context_and_transport_pages_follow_the_code() -> None:
    context = text(CONTEXT)
    assert "no budget to rank them against" not in context
    assert "doctrine.md" in context
    assert "connectors.md" in context
    assert "mcp-server.md" in text(TRANSPORT)


@pytest.mark.feature("mcp-server-reference")
def test_the_project_instructions_name_connectors_and_the_server_layout() -> None:
    page = text("CLAUDE.md")
    pillar = next(line for line in page.splitlines() if line.startswith("| **Context Intelligence**"))
    assert "`hooks/connectors/`" in pillar
    assert missing(pillar, ["hooks/mcp/", "tools/", "providers/", "prompts/", "middleware/"]) == []
    assert SERVER in pillar


@pytest.mark.feature("mcp-server-reference")
def test_one_fragment_holds_the_breaking_entry() -> None:
    fragment = text("changelog.d/engineer-323133-32484.md")
    breaking = next(line for line in fragment.splitlines() if line.startswith("- Breaking:"))
    for name in ("mcp 2.x", "FastMCP 4"):
        assert name in breaking
    assert missing(fragment, ["brain_status", "brain_refresh", "agentihooks refresh-rules"]) == []
    assert "`agentihooks doctrine reload`" in fragment


@pytest.mark.feature("mcp-server-reference")
def test_no_link_of_the_docs_into_these_pages_is_dead() -> None:
    targets = tuple(Path(page).name for page in PAGES)
    faults = [
        f"{page.relative_to(ROOT)} {link}"
        for page in (ROOT / "docs").rglob("*.md")
        for link in dead_links(page)
        if page.relative_to(ROOT).as_posix() in PAGES or any(name in link for name in targets)
    ]
    assert faults == []


@pytest.mark.feature("mcp-server-reference")
def test_a_dead_link_or_anchor_is_found(tmp_path: Path) -> None:
    page = tmp_path / "page.md"
    page.write_text("## Kept part\n[a](#kept-part) [b](#gone) [c](lost.md) [d](https://example.com)\n")
    assert dead_links(page) == ["](#gone)", "](lost.md)"]
