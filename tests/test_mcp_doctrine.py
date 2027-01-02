from __future__ import annotations

import json
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from hooks.mcp import _session, build_server
from hooks.mcp._library import LIBRARY
from scripts.mcp_serving.doctrine import TEMPLATE, entries, render
from scripts.profiles import doctrine
from scripts.profiles.sidecar import DoctrineError
from tests.mcp_homes import caller, write_home

if TYPE_CHECKING:
    from mcp.types import TextResourceContents

pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("mcp-sdk"), pytest.mark.feature("mcp-doctrine-contract")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return write_home(
        tmp_path / "engineer",
        {
            "CI-MANIFESTO#3.1": "## 3.1 Branches\nROOT\n### 3.1.1 Children\nCHILD\n### 3.1.1.1 Deep\nDEEP\n",
            "CI-MANIFESTO#3.2": "## 3.2 Landing\nLAND\n",
            "rule/one": "# One rule\nRULE\n",
        },
        role="engineer",
        roles={"CI-MANIFESTO#3.1": ["engineer"], "rule/one": ["engineer"]},
    )


def server() -> Any:
    return build_server(["doctrine", "disclosure"])


async def resource_text(client: Any, uri: str) -> TextResourceContents:
    from mcp.types import TextResourceContents

    result = (await client.read_resource(uri))[0]
    assert isinstance(result, TextResourceContents)
    return result


@pytest.mark.feature("mcp-doctrine-contract")
async def test_index_lists_canonical_resources_and_role_tags(home: Path) -> None:
    async with caller(server(), home) as client:
        index = json.loads((await resource_text(client, "doctrine://index")).text)
        resources = {str(item.uri): item for item in await client.list_resources()}
        templates = await client.list_resource_templates()
    assert {row["id"] for row in index["documents"]} >= {"ci.3.1", "ci.3.1.1", "ci.3.2", "rule/one"}
    tags = {uri: set((resource.meta or {})["fastmcp"]["tags"]) for uri, resource in resources.items()}
    assert tags["doctrine://index"] == tags["doctrine://ci/3.2"] == {"doctrine"}
    for uri in ("doctrine://manifesto/ci", "doctrine://rule/one", "doctrine://ci/3.1", "doctrine://ci/3.1.1"):
        assert tags[uri] == {"doctrine", "role:engineer"}
    assert "doctrine://{doc}/{section}{?format,depth}" in {item.uri_template for item in templates}


@pytest.mark.parametrize("format", ["md", "json", "digest"])
@pytest.mark.feature("mcp-doctrine-contract")
async def test_resource_formats_obey_depth(home: Path, format: str) -> None:
    async with caller(server(), home) as client:
        resource = await resource_text(client, f"doctrine://ci/3.1?format={format}&depth=0")
        deeper = await resource_text(client, "doctrine://ci/3.1?depth=1")
    assert "CHILD" not in resource.text and "DEEP" not in resource.text
    assert "CHILD" in deeper.text and "DEEP" not in deeper.text
    assert {"doctrine/etag", "doctrine/disclosure", "doctrine/version"} <= (resource.meta or {}).keys()
    if format == "json":
        assert resource.mime_type == "application/json"
        assert json.loads(resource.text)["text"] == "## 3.1 Branches\nROOT\n"
    elif format == "md":
        assert resource.mime_type == "text/markdown"
        assert resource.text == "## 3.1 Branches\nROOT\n"
    else:
        assert resource.text.strip()
        assert len(resource.text) < len(deeper.text)


@pytest.mark.feature("mcp-doctrine-contract")
async def test_index_search_returns_ranked_metadata(home: Path) -> None:
    async with caller(server(), home) as client:
        found = json.loads((await resource_text(client, "doctrine://index?q=Branches")).text)["matches"]
        templates = {item.uri_template for item in await client.list_resource_templates()}
    assert 0 < len(found) <= 5
    for row in found:
        assert {"id", "title", "disclosure", "digest", "uri", "score"} <= row.keys()
        assert row["uri"].startswith("doctrine://")
        assert isinstance(row["score"], (int, float)) and row["score"] > 0
    assert "doctrine://index{?q,limit}" in templates


@pytest.mark.feature("mcp-doctrine-contract")
async def test_index_search_limit_bounds_the_rows_returned(home: Path) -> None:
    async with caller(server(), home) as client:
        found = json.loads((await resource_text(client, "doctrine://index?q=Branches&limit=2")).text)["matches"]
    assert len(found) <= 2


@pytest.mark.feature("mcp-doctrine-contract")
async def test_an_unknown_index_query_parameter_is_refused(home: Path) -> None:
    async with caller(server(), home) as client:
        with pytest.raises(Exception, match="unknown or repeated doctrine query parameter"):
            await client.read_resource("doctrine://index?q=Branches&bogus=1")


@pytest.mark.feature("mcp-doctrine-contract")
async def test_equal_matches_score_the_same(tmp_path: Path) -> None:
    twins = write_home(tmp_path / "twins", {"rule/a": "zebra crossing\n", "rule/b": "zebra crossing\n"})
    async with caller(server(), twins) as client:
        found = json.loads((await resource_text(client, "doctrine://index?q=zebra")).text)["matches"]
    assert [row["id"] for row in found] == ["rule/a", "rule/b"]
    assert found[0]["score"] == found[1]["score"] > 0


@pytest.mark.feature("mcp-doctrine-contract")
async def test_only_the_reading_tools_are_always_loaded(home: Path) -> None:
    async with caller(build_server(), home) as client:
        marks = {item.name: item.meta or {} for item in await client.list_tools()}
    assert {name for name, meta in marks.items() if meta.get("anthropic/alwaysLoad")} == {
        "list_resources",
        "read_resource",
    }
    assert set(marks).isdisjoint({"doctrine_read", "doctrine_lookup", "doctrine_index", "doctrine_brief"})


@pytest.mark.feature("mcp-doctrine-contract")
async def test_no_removed_doctrine_tool_is_served(home: Path) -> None:
    async with caller(build_server(), home) as client:
        names = {item.name for item in await client.list_tools()}
    assert names.isdisjoint({"doctrine_read", "doctrine_lookup", "doctrine_index", "doctrine_brief"})


@pytest.mark.feature("mcp-doctrine-contract")
async def test_completion_uses_index_for_tool_and_template(home: Path) -> None:
    from mcp.types import PromptReference, ResourceTemplateReference

    async with caller(server(), home) as client:
        ids = await client.complete(PromptReference(name="doctrine"), {"name": "id", "value": "ci.3"})
        sections = await client.complete(
            ResourceTemplateReference(uri=TEMPLATE),
            {"name": "section", "value": "3.1"},
            context_arguments={"doc": "ci"},
        )
    assert {"ci.3.1", "ci.3.1.1", "ci.3.2"} <= set(ids.values)
    assert all(value.startswith("ci.3") for value in ids.values)
    assert {"3.1", "3.1.1"} <= set(sections.values)


@pytest.mark.feature("mcp-doctrine-contract")
async def test_unknown_resource_id_names_the_index_search(home: Path) -> None:
    from mcp.shared.exceptions import MCPError

    async with caller(server(), home) as client:
        with pytest.raises(MCPError, match=r"unknown id; read resource doctrine://index\?q="):
            await client.read_resource("doctrine://ci/9.9")


@pytest.mark.feature("mcp-doctrine-contract")
async def test_a_group_without_numbers_is_read_whole(tmp_path: Path) -> None:
    root = write_home(tmp_path / "grouped", {"shared#one": "ONE\n", "shared#two": "TWO\n"})
    record = root / doctrine.DIR / doctrine.INDEX
    kept = json.loads(record.read_text())
    for row in kept["docs"]:
        row["id"] = row["id"].replace("#", "/")
    record.write_text(json.dumps(kept))
    async with caller(server(), root) as client:
        whole = await resource_text(client, "doctrine://docs/shared")
    assert whole.text == "ONE\nTWO\n"


@pytest.mark.feature("mcp-doctrine-contract")
async def test_a_section_gone_from_its_document_is_refused_by_name(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = LIBRARY.home(home)
    entries(kept)
    monkeypatch.setattr(doctrine, "read", lambda *_: "## 9 Other\n")
    with pytest.raises(DoctrineError, match="ci.3.1"):
        render(kept, "ci.3.1")


@pytest.mark.parametrize("id", ["..", "../one", "/etc/passwd", "%2e%2e", "%2fetc%2fpasswd"])
@pytest.mark.feature("mcp-doctrine-contract")
async def test_unsafe_document_identifiers_are_rejected(home: Path, id: str) -> None:
    async with caller(server(), home) as client:
        with pytest.raises(Exception):
            await client.read_resource(f"doctrine://docs/{id}")


@pytest.mark.parametrize("uri", ["doctrine://ci/..", "doctrine://ci/%2e%2e", "doctrine://ci/%2fetc%2fpasswd"])
@pytest.mark.feature("mcp-doctrine-contract")
async def test_default_resource_security_rejects_paths(home: Path, uri: str) -> None:
    async with caller(server(), home) as client:
        with pytest.raises(Exception):
            await client.read_resource(uri)


@pytest.mark.feature("mcp-doctrine-contract")
async def test_provider_invalidation_refreshes_index(home: Path) -> None:
    from scripts.mcp_serving.content import DoctrineProvider

    provider = DoctrineProvider()
    instance = server()
    async with caller(instance, home) as client:
        await client.read_resource("doctrine://index")
        write_home(home, {"rule/new": "NEW\n"}, role="engineer")
        provider.invalidate()
        index = json.loads((await resource_text(client, "doctrine://index")).text)
    assert {row["id"] for row in index["documents"]} == {"rule/new"}
