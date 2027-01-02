from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from fastmcp import Client, FastMCP
    from mcp.types import BlobResourceContents, ResourceTemplateReference, TextResourceContents

pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("mcp-sdk")]

TEMPLATE = "template://{kind}/{name}{?format}"
PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"


def _text(contents: Sequence[TextResourceContents | BlobResourceContents]) -> str:
    from mcp.types import TextResourceContents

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
    from fastmcp import FastMCP

    from scripts.mcp_serving.templates import TemplatesProvider

    provider = TemplatesProvider(layers)
    server: FastMCP[Any] = FastMCP("templates")
    server.add_provider(provider)
    server.completion(provider.complete)
    return server


def _client(layers: tuple[Path, ...]) -> Client[Any]:
    from fastmcp import Client

    return Client(_server(layers))


def _reference(uri: str = TEMPLATE) -> ResourceTemplateReference:
    from mcp.types import ResourceTemplateReference

    return ResourceTemplateReference(uri=uri)


@pytest.mark.feature("mcp-templates-provider")
async def test_index_lists_both_layers(layers: tuple[Path, Path]) -> None:
    async with _client(layers) as client:
        result = await client.read_resource("template://index")
        entries = json.loads(_text(result))
    assert {entry["id"] for entry in entries} == {"ci/delivery", "ledger/content", "handoff/brief"}
    assert all(entry["uri"] == f"template://{entry['id']}" for entry in entries)


@pytest.mark.feature("mcp-templates-provider")
async def test_bundle_template_with_same_id_wins(layers: tuple[Path, Path]) -> None:
    _write(layers[1], "templates/ci/delivery.yaml", "name: bundle\n")
    async with _client(layers) as client:
        result = await client.read_resource("template://ci/delivery")
        index = json.loads(_text(await client.read_resource("template://index")))
    assert _text(result) == "name: bundle\n"
    assert sum(entry["id"] == "ci/delivery" for entry in index) == 1


@pytest.mark.feature("mcp-templates-provider")
async def test_json_format_on_json_template_parses(layers: tuple[Path, Path]) -> None:
    async with _client(layers) as client:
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
    async with _client(layers) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
        release = await client.read_resource("template://pr/release")
        delivery = await client.read_resource("template://ci/delivery")
    assert "pr/release" in {entry["id"] for entry in index}
    assert _text(release) == "# Release\n"
    assert _text(delivery) == "name: sidecar\n"


@pytest.mark.feature("mcp-templates-provider")
async def test_sidecar_schema_entries_supply_paths_and_kinds(layers: tuple[Path, Path]) -> None:
    _write(layers[1], "forms/release.md", "# Structured release\n")
    _write(layers[1], "forms/delivery.yaml", "name: structured\n")
    _write(
        layers[1],
        "doctrine.yaml",
        "version: 1\ntemplates:\n  release:\n    path: forms/release.md\n    kind: pr\n"
        "  ci/delivery:\n    file: forms/delivery.yaml\n    kind: ci\n",
    )
    async with _client(layers) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
        release = await client.read_resource("template://pr/release")
        delivery = await client.read_resource("template://ci/delivery")
    assert {"pr/release", "ci/delivery"} <= {row["id"] for row in index}
    assert _text(release) == "# Structured release\n"
    assert _text(delivery) == "name: structured\n"


@pytest.mark.feature("mcp-templates-provider")
async def test_extension_mime_formats_and_template_tags(layers: tuple[Path, Path]) -> None:
    async with _client(layers) as client:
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
    async with _client(layers) as client:
        result = await client.complete(
            _reference(),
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
    async with _client(layers) as client:
        with pytest.raises(Exception):
            await client.read_resource(uri)


@pytest.mark.feature("mcp-templates-provider")
async def test_discovery_refuses_sidecar_escape_and_symlinks(layers: tuple[Path, Path], tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n")
    (layers[0] / "templates" / "ci" / "link.md").symlink_to(outside)
    async with _client(layers) as client:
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
    async with _client((PACKAGE,)) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
        assert expected.keys() <= {entry["id"] for entry in index}
        for key, file in expected.items():
            result = await client.read_resource(f"template://{key}")
            assert _text(result) == (PACKAGE / "templates" / file).read_text()


@pytest.mark.feature("mcp-templates-provider")
async def test_a_compiled_file_beside_a_template_hides_nothing(layers: tuple[Path, Path]) -> None:
    _write(layers[0], "templates/__pycache__/server.cpython-312.pyc", "compiled")
    _write(layers[0], "templates/ci/__pycache__/server.cpython-312.pyc", "compiled")
    async with _client(layers) as client:
        index = json.loads(_text(await client.read_resource("template://index")))
    assert {entry["id"] for entry in index} == {"ci/delivery", "ledger/content", "handoff/brief"}


@pytest.fixture
def callers(layers: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    from hooks.context import profile_chain
    from hooks.doctrine import layers as doctrine_layers
    from hooks.mcp import _session
    from hooks.mcp._library import LIBRARY
    from tests.mcp_homes import write_home

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    monkeypatch.setattr(profile_chain, "read_state", lambda: {"bundle": {"path": str(layers[1])}})
    monkeypatch.setattr(doctrine_layers, "PACKAGE_FEATURES_DIR", layers[0])
    for key in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(key, raising=False)
    homes: list[Path] = []
    for name in ("template-first", "template-second"):
        home = write_home(tmp_path / name, {"rule/one": "# One rule\n"})
        _write(home, profile_chain.RENDER_STAMP, json.dumps({"chain": [name]}))
        profile = layers[1] / "profiles" / name
        _write(profile, "templates/ci/delivery.yaml", f"name: {name}\n")
        _write(profile, f"templates/ci/{name}.md", name)
        _write(profile, "forms/alias.json", json.dumps({"caller": name}))
        _write(profile, "doctrine.yaml", "version: 1\ntemplates:\n  ledger/alias: forms/alias.json\n")
        homes.append(home)
    return homes[0], homes[1]


def _production() -> FastMCP[Any]:
    from hooks.mcp import build_server

    return build_server(["doctrine", "disclosure"])


@pytest.mark.feature("mcp-templates-provider")
async def test_production_provider_resolves_each_callers_layers(callers: tuple[Path, Path]) -> None:
    from tests.mcp_homes import caller

    server = _production()

    async def inspect(home: Path, other: Path) -> None:
        async with caller(server, home) as client:
            index = json.loads(_text(await client.read_resource("template://index")))
            resources = await client.list_resources()
            templates = await client.list_resource_templates()
            own = await client.read_resource("template://ci/delivery")
            sidecar = await client.read_resource("template://ledger/alias?format=json")
            completed = await client.complete(
                _reference(),
                {"name": "name", "value": ""},
                context_arguments={"kind": "ci"},
            )
            doctrine = await client.complete(
                _reference("doctrine://docs/{id*}{?offset,limit,etag}"),
                {"name": "id", "value": "rule/"},
            )
            with pytest.raises(Exception):
                await client.read_resource(f"template://ci/{other.name}")
        ids = {row["id"] for row in index}
        assert {"ci/delivery", "ledger/content", "handoff/brief", "ledger/alias", f"ci/{home.name}"} <= ids
        assert f"ci/{other.name}" not in ids
        assert _text(own) == f"name: {home.name}\n"
        assert json.loads(_text(sidecar)) == {"caller": home.name}
        assert completed.values == ["delivery", home.name]
        assert "rule/one" in doctrine.values
        assert "template://index" in {str(row.uri) for row in resources}
        assert TEMPLATE in {row.uri_template for row in templates}
        assert all(
            "template" in (row.meta or {})["fastmcp"]["tags"]
            for row in resources
            if str(row.uri).startswith("template://")
        )

    await asyncio.gather(inspect(callers[0], callers[1]), inspect(callers[1], callers[0]))


@pytest.mark.feature("mcp-templates-provider")
async def test_production_templates_require_a_known_caller(callers: tuple[Path, Path]) -> None:
    from tests.mcp_homes import caller

    async with caller(_production(), None) as client:
        assert not any(str(row.uri).startswith("template://") for row in await client.list_resources())
        assert not any(row.uri_template == TEMPLATE for row in await client.list_resource_templates())
        completed = await client.complete(_reference(), {"name": "name", "value": ""})
        assert completed.values == []
        with pytest.raises(Exception):
            await client.read_resource("template://index")


@pytest.mark.feature("mcp-templates-provider")
async def test_production_templates_observe_current_layer_contents(
    callers: tuple[Path, Path], layers: tuple[Path, Path]
) -> None:
    from tests.mcp_homes import caller

    async with caller(_production(), callers[0]) as client:
        assert _text(await client.read_resource("template://ci/delivery")) == f"name: {callers[0].name}\n"
        profile = layers[1] / "profiles" / callers[0].name
        _write(profile, "templates/ci/delivery.yaml", "name: updated\n")
        _write(profile, "templates/ci/added.md", "added\n")
        assert _text(await client.read_resource("template://ci/delivery")) == "name: updated\n"
        index = json.loads(_text(await client.read_resource("template://index")))
        completed = await client.complete(
            _reference(), {"name": "name", "value": "add"}, context_arguments={"kind": "ci"}
        )
        assert "ci/added" in {row["id"] for row in index}
        assert completed.values == ["added"]


@pytest.mark.feature("mcp-templates-provider")
async def test_an_installed_home_lists_the_templates_of_its_recorded_chain_and_none_of_a_role(
    callers: tuple[Path, Path], layers: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import profile_chain
    from tests.mcp_homes import caller, write_home

    _write(layers[1], "profiles/engineer/templates/ci/engineer-only.md", "for the role\n")
    role = write_home(tmp_path / "role", {"rule/one": "# One rule\n"}, role="engineer")
    _write(role, profile_chain.RENDER_STAMP, json.dumps({"chain": ["package:engineer", "engineer"]}))
    installed = write_home(tmp_path / "installed", {"rule/one": "# One rule\n"})
    unknown = write_home(tmp_path / "unknown", {"rule/one": "# One rule\n"})
    record = {"path": str(installed), "profile": f"{callers[0].name}, {callers[1].name}"}
    rendered = {"path": str(role), "profile": callers[0].name}
    state = {"bundle": {"path": str(layers[1])}, "targets": {"global": {"claude": record, "codex": rendered}}}
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    server = _production()

    async with caller(server, installed) as client:
        index = {row["id"] for row in json.loads(_text(await client.read_resource("template://index")))}
        listed = {str(row.uri) for row in await client.list_resources()}
        patterns = {row.uri_template for row in await client.list_resource_templates()}
        own = _text(await client.read_resource(f"template://ci/{callers[0].name}"))
        with pytest.raises(Exception):
            await client.read_resource("template://ci/engineer-only")
    assert {"ci/delivery", "ledger/content", f"ci/{callers[0].name}", f"ci/{callers[1].name}"} <= index
    assert "ci/engineer-only" not in index
    assert {"template://index", *(f"template://{key}" for key in index)} <= listed
    assert TEMPLATE in patterns and own == callers[0].name

    async with caller(server, role) as client:
        assert _text(await client.read_resource("template://ci/engineer-only")) == "for the role\n"
        with pytest.raises(Exception):
            await client.read_resource(f"template://ci/{callers[0].name}")

    async with caller(server, unknown) as client:
        assert not any(str(row.uri).startswith("template://") for row in await client.list_resources())
        assert TEMPLATE not in {row.uri_template for row in await client.list_resource_templates()}
