from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

if TYPE_CHECKING:
    import mcp.types as mt

from hooks.mcp import _session, build_server
from hooks.mcp._library import LIBRARY
from scripts.profiles import doctrine
from tests.mcp_homes import caller, skill, write_home

pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    folder = root / ".claude" / "skills" / "dev-cycle"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(skill("dev-cycle", "Follow this bundle's development cycle."))
    (folder / "references").mkdir()
    (folder / "references" / "proof.md").write_text("Collect the red and green proof.\n")
    return root


@pytest.fixture
def home(tmp_path: Path, bundle: Path) -> Path:
    folder = bundle / ".claude" / "skills" / "dev-cycle"
    root = write_home(tmp_path / "home", {"skill/dev-cycle": (folder / "SKILL.md").read_text()})
    target = root / doctrine.DIR / "skills" / "dev-cycle" / "references"
    target.mkdir()
    (target / "proof.md").write_bytes((folder / "references" / "proof.md").read_bytes())
    return root


def tags(resource: Any) -> set[str]:
    return set((resource.meta or {}).get("fastmcp", {}).get("tags", []))


@pytest.mark.feature("mcp-skills-contract")
async def test_dev_cycle_resource_equals_the_bundle_file(home: Path, bundle: Path) -> None:
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        resource = await client.read_resource("skill://dev-cycle/SKILL.md")
        listed = {str(row.uri): row for row in await client.list_resources()}
    assert (
        cast("mt.TextResourceContents", resource[0]).text.encode()
        == (bundle / ".claude/skills/dev-cycle/SKILL.md").read_bytes()
    )
    assert "skill" in tags(listed["skill://dev-cycle/SKILL.md"])


@pytest.mark.feature("mcp-skills-contract")
async def test_manifest_hashes_equal_sha256(home: Path, bundle: Path) -> None:
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        manifest = json.loads(
            cast("mt.TextResourceContents", (await client.read_resource("skill://dev-cycle/_manifest"))[0]).text
        )
        listed = {str(row.uri): row for row in await client.list_resources()}
    folder = bundle / ".claude/skills/dev-cycle"
    assert {row["path"] for row in manifest["files"]} == {"SKILL.md", "references/proof.md"}
    for row in manifest["files"]:
        assert row["hash"] == "sha256:" + hashlib.sha256((folder / row["path"]).read_bytes()).hexdigest()
    assert "skill" in tags(listed["skill://dev-cycle/_manifest"])


@pytest.mark.feature("mcp-skills-contract")
async def test_sync_skills_materializes_dev_cycle(home: Path, bundle: Path, tmp_path: Path) -> None:
    from fastmcp.utilities.skills import sync_skills

    target = tmp_path / "downloaded"
    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        downloaded = await sync_skills(client, target)
        listed = {str(row.uri): row for row in await client.list_resources()}
    assert target / "dev-cycle" in downloaded
    for name in ("SKILL.md", "references/proof.md"):
        assert (target / "dev-cycle" / name).read_bytes() == (bundle / ".claude/skills/dev-cycle" / name).read_bytes()
    assert "skill" in tags(listed["skill://dev-cycle/SKILL.md"])


@pytest.mark.feature("mcp-skills-contract")
async def test_front_door_uses_merged_names_and_roles_without_reloading(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client, FastMCP

    from hooks.doctrine.layers import Layer
    from hooks.mcp.providers import skills
    from scripts.mcp_serving.skills import front_door_resource

    package = tmp_path / "package"
    package.mkdir()
    (package / "doctrine.yaml").write_text(
        "version: 1\nskills:\n  front_door:\n    - name: dev-cycle\n      roles: [engineer]\n    - name: handoff\n"
    )
    declaration = bundle / "doctrine.yaml"
    declaration.write_text(
        "version: 1\nskills:\n  front_door:\n    - name: dev-cycle\n      roles: [qa, planner]\n    - name: worktree\n"
    )
    monkeypatch.setattr(skills, "PACKAGE_FEATURES_DIR", package)
    expected = front_door_resource([Layer("package", package), Layer("bundle", bundle)])
    server: FastMCP[Any] = FastMCP("skills")
    server.add_provider(skills.skills_provider([bundle]))
    declaration.write_text("version: 1\nskills:\n  front_door: [late]\n")
    async with Client(server) as client:
        listed = {str(row.uri): row for row in await client.list_resources()}
        resource = listed["skill://_front_door"]
        body = await client.read_resource("skill://_front_door")
    assert resource.mime_type == "application/json"
    assert "skill" in tags(resource)
    assert (
        json.loads(cast("mt.TextResourceContents", body[0]).text)
        == json.loads(expected.text)
        == {
            "skills": [
                {"name": "dev-cycle", "roles": ["engineer", "qa", "planner"]},
                {"name": "handoff", "roles": []},
                {"name": "worktree", "roles": []},
            ]
        }
    )


@pytest.mark.feature("mcp-skills-contract")
async def test_front_door_resource_uses_only_the_callers_layers(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.doctrine.layers import Layer
    from scripts.profiles import doctrine_check

    other = write_home(tmp_path / "other", {"skill/handoff": skill("handoff")})
    for root, name in ((home, "dev-cycle"), (other, "handoff")):
        (root / "doctrine.yaml").write_text(
            f"version: 1\nskills:\n  front_door:\n    - name: {name}\n      roles: [engineer]\n"
        )
    monkeypatch.setattr(doctrine_check, "home_layers", lambda root: [Layer(root.name, root)])
    server = build_server(["disclosure"])
    for root, name in ((home, "dev-cycle"), (other, "handoff"), (home, "dev-cycle")):
        async with caller(server, root) as client:
            listed = {str(row.uri): row for row in await client.list_resources()}
            assert "skill" in tags(listed["skill://_front_door"])
            result = await client.read_resource("skill://_front_door")
            assert json.loads(cast("mt.TextResourceContents", result[0]).text) == {
                "skills": [{"name": name, "roles": ["engineer"]}]
            }
    async with caller(server, None) as client:
        assert await client.list_resources() == []
        with pytest.raises(Exception, match="[Uu]nknown|[Nn]ot found"):
            await client.read_resource("skill://_front_door")


@pytest.mark.feature("mcp-skills-contract")
async def test_layer_provider_uses_bundle_then_package_and_does_not_reload(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastmcp import Client, FastMCP

    from hooks.mcp.providers import skills

    package = tmp_path / "package"
    folder = package / "skills" / "dev-cycle"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(skill("dev-cycle", "Package fallback."))
    unique = package / "skills" / "package-only"
    unique.mkdir()
    (unique / "SKILL.md").write_text(skill("package-only"))
    monkeypatch.setattr(skills, "PACKAGE_FEATURES_DIR", package)
    provider = skills.skills_provider([bundle])
    server: FastMCP[Any] = FastMCP("skills")
    server.add_provider(provider)
    late = bundle / ".claude/skills/late"
    late.mkdir()
    (late / "SKILL.md").write_text(skill("late"))
    async with Client(server) as client:
        body = await client.read_resource("skill://dev-cycle/SKILL.md")
        listed = {str(row.uri): row for row in await client.list_resources()}
    assert cast("mt.TextResourceContents", body[0]).text == (bundle / ".claude/skills/dev-cycle/SKILL.md").read_text()
    assert "skill://package-only/SKILL.md" in listed
    assert "skill://late/SKILL.md" not in listed
    assert all("skill" in tags(row) for row in listed.values())


@pytest.mark.feature("mcp-skills-contract")
async def test_resource_and_prompt_transforms_expose_the_four_tools(home: Path) -> None:
    server = build_server(["doctrine", "disclosure"])

    @server.prompt
    def skills_contract() -> str:
        return "Read the development cycle skill."

    async with caller(server, home) as client:
        tools = {row.name for row in await client.list_tools()}
        assert {"list_resources", "read_resource", "list_prompts", "get_prompt"} <= tools
        resources = await client.call_tool("list_resources", {})
        assert "skill://dev-cycle/SKILL.md" in str(resources.content)
        body = await client.call_tool("read_resource", {"uri": "skill://dev-cycle/SKILL.md"})
        assert "Follow this bundle's development cycle." in str(body.content)
        prompts = await client.call_tool("list_prompts", {})
        assert "skills_contract" in str(prompts.content)
        prompt = await client.call_tool("get_prompt", {"name": "skills_contract"})
        assert "Read the development cycle skill." in str(prompt.content)
