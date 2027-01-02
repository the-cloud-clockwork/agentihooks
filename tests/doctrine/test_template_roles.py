from pathlib import Path

import pytest

from tests.mcp_homes import caller, write_home
from tests.test_mcp_doctrine import isolated as isolated
from tests.test_mcp_doctrine import resource_text, server

pytestmark = [pytest.mark.asyncio, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-served-content-tags")
@pytest.mark.parametrize("role", ["master", "engineer", ""])
async def test_section_template_preserves_documents_held_by_every_role(tmp_path: Path, role: str) -> None:
    text = "## 1. First\nA document the home holds.\n"
    home = write_home(
        tmp_path / "home",
        {"MANIFESTO#1": text},
        role=role,
        roles={"MANIFESTO#1": ["master"]},
    )
    async with caller(server(), home) as client:
        listed = {str(item.uri): item for item in await client.list_resources()}
        section = listed["doctrine://manifesto/1"]
        tags = set((section.meta or {})["fastmcp"]["tags"])
        assert tags == {"doctrine", *({"role:master"} if role == "master" else set())}
        for uri in (
            "doctrine://docs/MANIFESTO%231",
            "doctrine://manifesto/1",
            "doctrine://MANIFESTO/1?format=md&depth=0",
        ):
            assert (await resource_text(client, uri)).text == text
        with pytest.raises(Exception, match=r"unknown id; read resource doctrine://index\?q="):
            await client.read_resource("doctrine://MANIFESTO/999?format=md&depth=0")
