"""The note before a tool names a section by the address the document list prints, and the resource reader answers it."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest

from hooks.context import doctrine_triggers, profile_chain
from scripts.profiles import compiled, doctrine
from tests.doctrine import master_world
from tests.mcp_homes import caller, write_home

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

NUMBERED = {
    "CI-MANIFESTO#4.1": "doctrine://ci/4.1",
    "DEVELOPMENT-MANIFESTO#0": "doctrine://development/0",
    "ANTON-CORE-CI-MANIFESTO#2.2": "doctrine://anton-core-ci/2.2",
    "CI-MANIFESTO#preamble": "doctrine://ci/preamble",
    "rule/worktrees": "doctrine://rule/worktrees",
}


def _table(home: Path, identifiers: list[str]) -> None:
    rows = {name: {"id": name, "digest": f"Digest of {name}.", "tools": ["edit"]} for name in identifiers}
    (home / compiled.TRIGGERS).write_text(json.dumps(rows))


def _noted(text: str) -> str:
    return next(line.removeprefix("→ ") for line in text.splitlines() if line.startswith("→ "))


def _notes() -> dict[str, str]:
    """The address each note prints, by the id of its section; the trace keeps the same one."""
    rows = doctrine_triggers.entries()
    assert all(_noted(row["message"]) == row["uri"] for row in rows)
    return {row["id"]: row["uri"] for row in rows}


async def _answers(home: Path, addresses: set[str]) -> dict[str, str]:
    """The text the resource reader gives for each address, once the document list and the resource list hold it."""
    from hooks.mcp import build_server

    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        index = json.loads(getattr((await client.read_resource("doctrine://index"))[0], "text", ""))
        assert addresses <= {row["uri"] for row in index["documents"]}
        assert addresses <= {str(found.uri) for found in await client.list_resources()}
        return {address: getattr((await client.read_resource(address))[0], "text", "") for address in addresses}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = write_home(tmp_path / "home", {name: f"BODY OF {name}\n" for name in NUMBERED})
    _table(root, list(NUMBERED))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    return root


@pytest.mark.feature("doctrine-note-address")
async def test_every_address_a_note_prints_is_listed_and_read_back(home: Path) -> None:
    notes = _notes()
    assert notes == NUMBERED
    texts = await _answers(home, set(notes.values()))
    assert {name: texts[address] for name, address in notes.items()} == {name: f"BODY OF {name}\n" for name in NUMBERED}


@pytest.mark.feature("doctrine-note-address")
async def test_every_section_the_triggers_of_the_master_name_is_listed_and_read_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.doctrine.compile import compile
    from scripts.mcp_serving import lifespan

    layers = master_world.write(tmp_path / "layers")
    built = compile([origin.doctrine for origin in master_world.origins(layers)], master_world.ROLES, "claude")
    root = write_home(tmp_path / "home", {"rule/kept": "KEPT\n"})
    (root / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": {"profiles": "x", "chain": []}}))
    (root / compiled.TRIGGERS).write_text(json.dumps({name: asdict(row) for name, row in built.triggers.items()}))
    monkeypatch.setattr(lifespan, "_layers", lambda home=None: tuple(layers))
    monkeypatch.setattr(lifespan, "_layer_gone", lambda rendered: False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
    notes = _notes()
    assert {"ci.4.1", "dev.0", "fastmcp.0", "rule/worktrees"} <= set(notes) == set(built.triggers)
    texts = await _answers(root, set(notes.values()))
    for address, text in texts.items():
        assert master_world.body(address.removeprefix("doctrine://")) in text, address


@pytest.mark.feature("doctrine-note-address")
async def test_the_documents_template_still_answers_the_old_id_and_the_citation(home: Path) -> None:
    from hooks.mcp import build_server
    from scripts.mcp_serving.content import document_uri

    async with caller(build_server(["doctrine", "disclosure"]), home) as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools.isdisjoint({"doctrine_read", "doctrine_lookup", "doctrine_index", "doctrine_brief"})
        told = getattr((await client.read_resource("doctrine://ci/4.1"))[0], "text", "")
        assert told == "BODY OF CI-MANIFESTO#4.1\n"
        for old in ("CI-MANIFESTO#4.1", "ci.4.1"):
            text = getattr((await client.read_resource(document_uri(old)))[0], "text", "")
            assert text == "BODY OF CI-MANIFESTO#4.1\n", old
        with pytest.raises(Exception):
            await client.read_resource("doctrine://CI-MANIFESTO#4.1")


@pytest.mark.feature("doctrine-note-address")
def test_the_note_keeps_its_etag_its_read_resource_address_and_its_limit(home: Path) -> None:
    (home / compiled.TRIGGERS).write_text(json.dumps({"CI-MANIFESTO#4.1": {"digest": "D" * 3_000, "tools": ["edit"]}}))
    message = doctrine_triggers.entries()[0]["message"]
    assert len(message) <= doctrine_triggers.WHOLE_LIMIT
    etag = sha256(doctrine.read(home, "CI-MANIFESTO#4.1").encode()).hexdigest()
    assert f"\nETag: {etag}\n" in message
    assert "Read it whole: read resource doctrine://ci/4.1" in message
    assert "agentihooks doctrine" not in message
