from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from mcp.types import BlobResourceContents, ResourceTemplateReference, TextResourceContents

pytestmark = pytest.mark.asyncio

TEMPLATE = "template://{kind}/{name}{?format}"
PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"


def _text(contents: Sequence[TextResourceContents | BlobResourceContents]) -> str:
    content = contents[0]
    assert isinstance(content, TextResourceContents)
    return content.text


def _write(root: Path, name: str, text: str) -> None:
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)


@pytest.fixture
def layers(tmp_path: Path) -> tuple[Path, Path]:
    package, bundle = tmp_path / "package", tmp_path / "bundle"
    _write(package, "templates/ci/delivery.yaml", "name: package\n")
    _write(package, "templates/ledger/content.json", '{"title": "Plan"}\n')
    _write(bundle, "templates/handoff/brief.md", "# Brief\n")
    return package, bundle


def _server(layers: tuple[Path, ...]) -> FastMCP[Any]:
    from hooks.mcp.providers.templates import TemplatesProvider

    provider = TemplatesProvider(layers)
    server: FastMCP[Any] = FastMCP("templates")
    server.add_provider(provider)
    server.completion(provider.complete)
    return server


@pytest.mark.feature("mcp-templates-provider")
async def test_index_lists_both_layers(layers: tuple[Path, Path]) -> None:
    async with Client(_server(layers)) as client:
        result = await client.read_resource("template://index")
        entries = json.loads(_text(result))
    assert {entry["id"] for entry in entries} == {"ci/delivery", "ledger/content", "handoff/brief"}
    assert all(entry["uri"] == f"template://{entry['id']}" for entry in entries)


@pytest.mark.feature("mcp-templates-provider")
async def test_bundle_template_with_same_id_wins(layers: tuple[Path, Path]) -> None:
    _write(layers[1], "templates/ci/delivery.yaml", "name: bundle\n")
    async with Client(_server(layers)) as client:
        result = await client.read_resource("template://ci/delivery")
        index = json.loads(_text(await client.read_resource("template://index")))
    assert _text(result) == "name: bundle\n"
    assert sum(entry["id"] == "ci/delivery" for entry in index) == 1


@pytest.mark.feature("mcp-templates-provider")
async def test_json_format_on_json_template_parses(layers: tuple[Path, Path]) -> None:
    async with Client(_server(layers)) as client:
        result = await client.read_resource("template://ledger/content?format=json")
    assert json.loads(_text(result)) == {"title": "Plan"}
    assert result[0].mime_type == "application/json"


@pytest.mark.feature("mcp-templates-provider")
async def test_sidecar_templates_override_and_add_entries(layers: tuple[Path, Path]) -> None:
    _write(layers[1], "forms/release.md", "# Release\n")
    _write(layers[1], "forms/delivery.yaml", "name: sidecar\n")
    _write(
        layers[1],
        "doctrine.yaml",
        "version: 1\ntemplates:\n  pr/release: forms/release.md\n  ci/delivery: forms/delivery.yaml\n",
    )
    async with Client(_server(layers)) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
        release = await client.read_resource("template://pr/release")
        delivery = await client.read_resource("template://ci/delivery")
    assert "pr/release" in {entry["id"] for entry in index}
    assert _text(release) == "# Release\n"
    assert _text(delivery) == "name: sidecar\n"


@pytest.mark.feature("mcp-templates-provider")
async def test_extension_mime_formats_and_template_tags(layers: tuple[Path, Path]) -> None:
    async with Client(_server(layers)) as client:
        resources = await client.list_resources()
        templates = await client.list_resource_templates()
        markdown = await client.read_resource("template://handoff/brief")
        yaml = await client.read_resource("template://ci/delivery")
        text = await client.read_resource("template://handoff/brief?format=text")
        md = await client.read_resource("template://ci/delivery?format=md")
        structured = await client.read_resource("template://handoff/brief?format=json")
    assert {str(resource.uri) for resource in resources} >= {"template://index", "template://ci/delivery"}
    assert all("template" in resource.meta["fastmcp"]["tags"] for resource in [*resources, *templates])
    assert TEMPLATE in {template.uri_template for template in templates}
    assert markdown[0].mime_type == "text/markdown"
    assert yaml[0].mime_type == "application/yaml"
    assert text[0].mime_type == "text/plain" and _text(text) == "# Brief\n"
    assert md[0].mime_type == "text/markdown" and "name: package" in _text(md)
    assert json.loads(_text(structured))["content"] == "# Brief\n"


@pytest.mark.feature("mcp-templates-provider")
async def test_names_complete_from_the_selected_kind(layers: tuple[Path, Path]) -> None:
    _write(layers[0], "templates/handoff/delivery.md", "# Handoff\n")
    async with Client(_server(layers)) as client:
        result = await client.complete(
            ResourceTemplateReference(uri=TEMPLATE),
            {"name": "name", "value": "del"},
            context_arguments={"kind": "ci"},
        )
    assert result.values == ["delivery"]


@pytest.mark.parametrize(
    "uri",
    [
        "template://ci/unknown",
        "template://ci/%2e%2e",
        "template://ci/%2Fetc%2Fpasswd",
        "template://ci/delivery?format=html",
    ],
)
@pytest.mark.feature("mcp-templates-provider")
async def test_unindexed_or_unsafe_requests_are_refused(layers: tuple[Path, Path], uri: str) -> None:
    async with Client(_server(layers)) as client:
        with pytest.raises(Exception):
            await client.read_resource(uri)


@pytest.mark.feature("mcp-templates-provider")
async def test_discovery_refuses_sidecar_escape_and_symlinks(layers: tuple[Path, Path], tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n")
    (layers[0] / "templates" / "ci" / "link.md").symlink_to(outside)
    async with Client(_server(layers)) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
    assert "ci/link" not in {entry["id"] for entry in index}
    _write(layers[1], "doctrine.yaml", "version: 1\ntemplates:\n  ci/escape: ../outside.md\n")
    with pytest.raises(ValueError):
        _server(layers)


@pytest.mark.feature("mcp-templates-provider")
async def test_requested_package_templates_are_served() -> None:
    expected = {
        "ci/delivery": "ci/delivery.yaml",
        "handoff/handoff-v2": "handoff-v2.md",
        "ledger/ledger-content": "ledger-content.json",
        "pr/pr-body": "pr-body.md",
        "changelog/changelog-fragment": "changelog-fragment.md",
        "fastmcp/fastmcp-server": "fastmcp-server.py",
    }
    async with Client(_server((PACKAGE,))) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
        assert expected.keys() <= {entry["id"] for entry in index}
        for key, file in expected.items():
            result = await client.read_resource(f"template://{key}")
            assert _text(result) == (PACKAGE / "templates" / file).read_text()
