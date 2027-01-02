"""What a caller of the shared MCP server reads of its own profile home: documents, templates, skills and prompts."""

import asyncio
import base64
import hashlib
import json
import os
import shutil
import threading
import tracemalloc
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _session
from hooks.mcp._library import LIBRARY, OWN_HOME
from scripts import mcp_client
from tests.mcp_homes import caller, read_text, reply, skill, text_of, typed, write_home
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import TARGETS, _install, _persona, _skills
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import _write
from tests.test_profile_render import world as world

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

HANDOFF = {"skill/handoff": {"templates/handoff.md": "# Handoff template\n"}}
SECTION = "ANTON-CORE-CI-MANIFESTO#2.1"
LAYER = """version: 1
instructions: {who} speaks.
sections:
  {section}:
    digest: {who} digest.
    assets: [templates/change.md]
"""


@pytest.fixture(autouse=True)
def network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    monkeypatch.setattr(LIBRARY, "_homes", OrderedDict())
    monkeypatch.setattr(LIBRARY, "_changed", set())
    monkeypatch.setattr(LIBRARY, "_left", {})
    for name in ("ALLOWED_TOOLS", "MCP_CATEGORIES", "AGENTIHOOKS_DOCTRINE_SAMPLER"):
        monkeypatch.delenv(name, raising=False)


def _server() -> Any:
    from hooks.mcp import build_server

    return build_server(["doctrine", "disclosure"])


@pytest.fixture
def home(tmp_path: Path) -> Path:
    docs = {
        "rule/one": "0123456789" * 3,
        "MANIFESTO#1": "## 1. First\n",
        "MANIFESTO#2": "## 2. Second\n",
        "skill/handoff": skill("handoff", "Six headings."),
    }
    root = write_home(tmp_path / "engineer", docs, role="engineer", instructions="Greeting one.", assets=HANDOFF)
    references = root / "doctrine" / "skills" / "handoff" / "references"
    references.mkdir()
    (references / "deep.md").write_text("DEEP")
    return root


@pytest.fixture
def other(tmp_path: Path) -> Path:
    docs = {"rule/one": "the master's own", "rule/delivery-tiers": "Land on dev.", "skill/boss": skill("boss")}
    return write_home(tmp_path / "master", docs, role="master", instructions="Greeting two.")


async def _read(client: Any, uri: str) -> Any:
    return (await client.read_resource(uri))[0]


async def _prompt(client: Any, name: str, **arguments: str) -> str:
    return (await client.get_prompt(name, arguments)).messages[0].content.text


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_document_is_listed_with_its_etag_and_read_in_parts(home: Path) -> None:
    async with caller(_server(), home) as client:
        listed = {str(found.uri): found.meta or {} for found in await client.list_resources()}
        whole = await _read(client, "doctrine://docs/rule/one")
        part = await _read(client, "doctrine://docs/rule/one?offset=10&limit=5")
        same = await _read(client, f"doctrine://docs/rule/one?etag={whole.meta['agentihooks/etag']}")
        stale = await _read(client, "doctrine://docs/rule/one?etag=sha256:old")
        group = await _read(client, "doctrine://docs/MANIFESTO")
        section = await _read(client, "doctrine://docs/MANIFESTO%232")

    meta = listed["doctrine://docs/rule/one"]
    digest = "sha256:" + hashlib.sha256(whole.text.encode()).hexdigest()
    assert whole.text == "0123456789" * 3
    assert (meta["agentihooks/etag"], meta["agentihooks/size"], meta["agentihooks/place"]) == (digest, 30, "demand")
    assert whole.meta == {"agentihooks/etag": digest, "agentihooks/size": 30}
    assert part.text == "01234\n\n[cut at character 15 of 30: read on with offset=15]"
    assert part.meta["agentihooks/next-offset"] == 15
    assert (same.text, same.meta["agentihooks/not-modified"]) == ("", True)
    assert stale.text == whole.text
    assert group.text == "## 1. First\n## 2. Second\n"
    assert section.text == "## 2. Second\n"
    assert listed["doctrine://docs/skill/handoff"]["agentihooks/digest"] == "digest of skill/handoff"
    assert listed["doctrine://docs/skill/handoff"]["agentihooks/triggers"] == ["edit"]


@pytest.mark.feature("mcp-disclosure-resources")
async def test_document_ids_are_completed_from_the_callers_home(home: Path) -> None:
    from mcp.types import PromptReference, ResourceTemplateReference

    from scripts.mcp_serving.content import TEMPLATE

    ref = ResourceTemplateReference(uri=TEMPLATE)
    sections = ["MANIFESTO", "MANIFESTO#1", "MANIFESTO#2"]
    async with caller(_server(), home) as client:
        assert (await client.complete(ref, {"name": "id", "value": "manif"})).values == sections
        assert (await client.complete(ref, {"name": "id", "value": "o"})).values == [
            *sections,
            "rule/one",
            "skill/handoff",
        ]
        assert (await client.complete(ref, {"name": "id", "value": "R"})).values == ["rule/one"]
        assert (await client.complete(ref, {"name": "offset", "value": "1"})).values == []
        assert (await client.complete(PromptReference(name="handoff"), {"name": "id", "value": ""})).values == []
    async with caller(_server(), None) as client:
        assert (await client.complete(ref, {"name": "id", "value": ""})).values == []


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_skill_is_served_with_its_supporting_files_and_digests(home: Path) -> None:
    async with caller(_server(), home) as client:
        listed = {str(found.uri) for found in await client.list_resources()}
        deep = await _read(client, "skill://handoff/references/deep.md")
        manifest = json.loads((await _read(client, "skill://handoff/_manifest")).text)
        asset = await _read(client, "doctrine://assets/skill/handoff/templates/handoff.md")

    assert {"skill://handoff/SKILL.md", "skill://handoff/references/deep.md"} <= listed
    assert deep.text == "DEEP"
    digests = {row["path"]: row["hash"] for row in manifest["files"]}
    assert digests["references/deep.md"] == "sha256:" + hashlib.sha256(b"DEEP").hexdigest()
    assert asset.text == "# Handoff template\n"


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_skill_the_spec_refuses_is_left_out_and_the_others_stay(home: Path) -> None:
    broken = {"skill/good": skill("good"), "skill/nameless": "no front matter", "skill/alias": skill("another")}
    write_home(home, broken)
    async with caller(_server(), home) as client:
        listed = {str(found.uri) for found in await client.list_resources() if str(found.uri).startswith("skill://")}
    assert listed == {"skill://_front_door", "skill://good/SKILL.md", "skill://good/_manifest"}


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_home_of_seven_hundred_resources_is_listed_in_one_answer(tmp_path: Path) -> None:
    home = write_home(tmp_path / "wide", {f"rule/r{number:03d}": f"text {number}" for number in range(700)})
    async with caller(_server(), home) as client:
        first = await client.list_resources_mcp()
        assert len(first.resources) == 50 and first.next_cursor
        listed = [str(resource.uri) for resource in await client.list_resources()]
    assert len(listed) == len(set(listed)) == 1402
    assert "skill://_front_door" in listed
    assert sum(uri.startswith("doctrine://docs/") for uri in listed) == 700
    assert sum(uri.startswith("doctrine://rule/") for uri in listed) == 700


@pytest.mark.feature("mcp-disclosure-resources")
async def test_the_listing_tool_gives_pages_of_fifty(tmp_path: Path) -> None:
    home = write_home(tmp_path / "wide", {f"rule/r{number:03d}": f"text {number}" for number in range(120)})
    async with caller(_server(), home) as client:
        last = await client.call_tool_mcp("list_resources", {"prefix": "doctrine://docs/rule/", "page": 3})
    listed, note = mcp_client.texts(last)
    rows = json.loads(listed)
    assert (len(rows), note) == (20, "[page 3 of 3, 120 in all]")
    assert (rows[-1]["uri"], rows[-1]["description"]) == ("doctrine://docs/rule/r119", "about rule/r119")


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_bundle_layer_overrides_what_the_package_serves(doctrine_world: dict[str, Path]) -> None:
    from scripts.profiles import render

    for who, layer in (("Package", doctrine_world["package"]), ("Bundle", doctrine_world["bundle"])):
        _write(layer / "doctrine.yaml", LAYER.format(who=who, section=SECTION))
        _write(layer / "templates" / "change.md", f"{who} template\n")
    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None

    async with caller(_server(), home) as client:
        listed = {str(found.uri): found.meta or {} for found in await client.list_resources()}
        asset = await _read(client, "doctrine://assets/ANTON-CORE-CI-MANIFESTO%232.1/templates/change.md")
        rule = await _read(client, "doctrine://docs/rule/pkg-rule")
        greeting = client.instructions

    assert listed["doctrine://docs/ANTON-CORE-CI-MANIFESTO%232.1"]["agentihooks/digest"] == "Bundle digest."
    assert "skill://pkg-skill/scripts/run.sh" in listed
    assert "skill://swarm-engineer/SKILL.md" in listed
    assert asset.text == "Bundle template\n"
    assert "PACKAGE RULE MARKER" in rule.text
    assert greeting == "Bundle speaks."


async def _skills_served(target: str, home: Path) -> set[str]:
    """The skills the server lists to a session of this harness whose own home variable names the home."""
    from fastmcp.utilities.tests import asgi_client

    headers = {_session.header(_session.TARGET): target, _session.header(OWN_HOME[target]): str(home)}
    LIBRARY.refresh()
    async with asgi_client(_server(), headers=headers, cache=False) as client:
        listed = [str(found.uri) for found in await client.list_resources()]
    return {uri.split("/")[2] for uri in listed if uri.startswith("skill://") and uri.endswith("/SKILL.md")}


@pytest.mark.feature("mcp-disclosure-resources")
@pytest.mark.parametrize("target", TARGETS)
async def test_an_installed_home_is_served_the_skills_the_installer_wrote_for_it(
    machine: Any, doctrine_world: dict[str, Path], target: str
) -> None:
    disclose(doctrine_world["profiles"])
    _install(machine, target)
    home = _persona(target).parent
    assert "swarm-engineer" in await _skills_served(target, home)

    shutil.rmtree(_skills(target) / "swarm-engineer")

    assert "swarm-engineer" not in await _skills_served(target, home)


@pytest.mark.feature("mcp-disclosure-resources")
@pytest.mark.parametrize("target", ["codex", "copilot"])
async def test_a_rendered_home_is_never_served_a_skill_of_the_shared_folder(
    doctrine_world: dict[str, Path], target: str
) -> None:
    from scripts.profiles import render

    disclose(doctrine_world["profiles"])
    home = {"codex": render.render_codex, "copilot": render.render_copilot}[target]("engineer")
    assert home is not None
    assert "swarm-engineer" in await _skills_served(target, home)
    _write(_skills(target) / "swarm-engineer" / "SKILL.md", skill("swarm-engineer"))

    (home / "skills" / "swarm-engineer" / "SKILL.md").unlink()

    assert "swarm-engineer" not in await _skills_served(target, home)


@pytest.mark.feature("mcp-disclosure-resources")
async def test_a_copilot_role_reads_its_documents_and_skills_with_its_rendered_headers(
    doctrine_world: dict[str, Path],
) -> None:
    from fastmcp.utilities.tests import asgi_client

    from scripts.profiles import render

    disclose(doctrine_world["profiles"])
    home = render.render_copilot("engineer")
    assert home is not None
    for mode in ("first", "forced", "stale"):
        if mode == "forced":
            home = render.render_copilot("engineer", force=True)
        elif mode == "stale":
            assert home is not None
            path = home / "mcp-config.json"
            config = json.loads(path.read_text())
            config["mcpServers"]["agentihooks"]["headers"].pop(_session.header(OWN_HOME["copilot"]))
            path.write_text(json.dumps(config))
            home = render.render_copilot("engineer")
        assert home is not None
        headers = json.loads((home / "mcp-config.json").read_text())["mcpServers"]["agentihooks"]["headers"]
        assert headers[_session.header(OWN_HOME["copilot"])] == str(home)
        LIBRARY.refresh()
        async with asgi_client(_server(), headers=headers, cache=False) as client:
            document = await _read(client, "doctrine://docs/rule/pkg-rule")
            own_skill = await _read(client, "skill://swarm-engineer/SKILL.md")
        assert "PACKAGE RULE MARKER" in document.text
        assert own_skill.text == (home / "skills" / "swarm-engineer" / "SKILL.md").read_text()
        assert render.render_copilot("engineer") is None


@pytest.mark.feature("mcp-disclosure-prompts")
async def test_a_prompt_carries_its_document_and_the_template_links(home: Path) -> None:
    async with caller(_server(), home) as client:
        prompts = [found.name for found in await client.list_prompts()]
        text = await _prompt(client, "handoff", request="the MCP work")
        by_tool = await reply(client, "get_prompt", name="handoff", arguments={"request": "the MCP work"})
        listed = json.loads(await text_of(client, "list_prompts"))
        unknown = await client.call_tool_mcp("get_prompt", {"name": "release"})

    assert prompts == ["handoff"]
    assert "Asked for: the MCP work" in text and "Six headings." in text
    assert "- doctrine://assets/skill/handoff/templates/handoff.md" in text
    assert by_tool == {"messages": [{"role": "user", "content": text}]}
    assert [row["name"] for row in listed] == ["handoff"]
    assert unknown.is_error and "release" in mcp_client.texts(unknown)[0]


@pytest.mark.feature("mcp-disclosure-prompts")
async def test_the_four_prompts_name_the_related_documents_the_home_holds(tmp_path: Path) -> None:
    docs = {
        "rule/delivery-tiers": "Tiers.",
        "CI-MANIFESTO#3": "Branches.",
        "DEVELOPMENT-MANIFESTO#6.1": "Gates.",
        "skill/handoff": skill("handoff"),
        "skill/swarm-ledger": skill("swarm-ledger"),
    }
    async with caller(_server(), write_home(tmp_path / "all", docs)) as client:
        names = [found.name for found in await client.list_prompts()]
        release = await _prompt(client, "release")
        docs["rule/delivery-tiers"] = "x" * 70_000
        write_home(tmp_path / "all", docs)
        long = await _prompt(client, "release")
    assert "[cut at character 60000 of 70000: read on with offset=60000]" in long
    assert len(long) < 62_000 and "- CI-MANIFESTO#3" in long
    assert names == ["release", "audit", "handoff", "swarm"]
    assert "- CI-MANIFESTO#3: about CI-MANIFESTO#3 (doctrine://docs/CI-MANIFESTO%233)" in release
    assert "Asked for" not in release
    assert "CI-MANIFESTO#12" not in release and "Templates to fill in" not in release


@pytest.mark.feature("mcp-disclosure-prompts")
async def test_the_release_prompt_names_the_release_dance(tmp_path: Path) -> None:
    docs = {"rule/delivery-tiers": "Tiers.", "CI-MANIFESTO#4.1": "The dance."}
    async with caller(_server(), write_home(tmp_path / "all", docs)) as client:
        release = await _prompt(client, "release")
    assert "- CI-MANIFESTO#4.1: about CI-MANIFESTO#4.1 (doctrine://docs/CI-MANIFESTO%234.1)" in release


@pytest.mark.feature("mcp-disclosure-prompts")
def test_every_manifesto_section_a_prompt_names_holds_text_of_its_own_in_the_package() -> None:
    import re
    from itertools import takewhile

    from scripts.mcp_serving.content import COMPOSITIONS

    manifestos = Path(__file__).resolve().parents[1] / "profiles" / "package" / "manifestos"
    named = {key for composition in COMPOSITIONS for key in (composition.main, *composition.related)}
    sections = sorted(key.partition("#") for key in named if "#" in key)
    assert len(sections) > len(COMPOSITIONS)
    for name, _, section in sections:
        lines = (manifestos / f"{name}.md").read_text().splitlines()
        heading = re.compile(rf"#+ {re.escape(section)}[. ]")
        start = next(row for row, line in enumerate(lines) if heading.match(line))
        own = takewhile(lambda line: not line.startswith("#"), lines[start + 1 :])
        assert any(line.strip() for line in own), f"{name}#{section}"


@pytest.mark.feature("mcp-disclosure-prompts")
async def test_the_audit_prompt_holds_the_gates_and_names_what_makes_one(tmp_path: Path) -> None:
    docs = {
        "DEVELOPMENT-MANIFESTO#6": "## 6. Gates",
        "DEVELOPMENT-MANIFESTO#6.1": "Every gate of the tier.",
        "DEVELOPMENT-MANIFESTO#6.2": "What makes a gate.",
    }
    async with caller(_server(), write_home(tmp_path / "all", docs)) as client:
        audit = await _prompt(client, "audit")
    assert "Every gate of the tier." in audit
    assert (
        "- DEVELOPMENT-MANIFESTO#6.2: about DEVELOPMENT-MANIFESTO#6.2 (doctrine://docs/DEVELOPMENT-MANIFESTO%236.2)"
        in audit
    )


@pytest.mark.parametrize("name", ["release", "audit", "handoff", "swarm"])
@pytest.mark.feature("mcp-disclosure-prompts")
async def test_a_prompt_receives_the_whole_typed_request(tmp_path: Path, name: str) -> None:
    docs = {
        "rule/delivery-tiers": "Tiers.",
        "DEVELOPMENT-MANIFESTO#6.1": "Gates.",
        "skill/handoff": skill("handoff"),
        "skill/swarm-ledger": skill("swarm-ledger"),
    }
    home = write_home(tmp_path / "all", docs)
    codex = {_session.header(_session.TARGET): "codex", _session.header("CODEX_HOME"): str(home)}
    async with caller(_server(), home) as client:
        split = await typed(client, name, "check the whole change today")
        one = await _prompt(client, name, request="check the whole change today")
    async with caller(_server(), home, sent=codex) as client:
        listed = {found.name: [row.name for row in found.arguments or []] for found in await client.list_prompts()}
        named = await _prompt(client, name, request="check the whole change today")
    assert "Asked for: check the whole change today\n" in split
    assert split == one == named
    assert listed[name] == ["request"]


@pytest.mark.feature("mcp-disclosure-tools")
async def test_the_index_search_ranks_the_callers_documents(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastmcp.server.context import Context

    heard: list[tuple[float, float | None, str | None]] = []

    async def hear(self: Context, progress: float, total: float | None = None, message: str | None = None) -> None:
        heard.append((progress, total, message))

    monkeypatch.setattr(Context, "report_progress", hear)
    async with caller(_server(), home) as client:
        tools = {tool.name: tool.meta or {} for tool in await client.list_tools()}
        templates = {item.uri_template: item for item in await client.list_resource_templates()}
        answer = json.loads(await read_text(client, "doctrine://index?q=second&limit=1"))
        nothing = json.loads(await read_text(client, "doctrine://index?q=zebra"))

    matches = answer["matches"]
    assert [(row["id"], row["description"]) for row in matches] == [("MANIFESTO#2", "about MANIFESTO#2")]
    assert {"title", "disclosure", "digest", "uri", "score"} <= matches[0].keys()
    assert nothing["matches"] == []
    assert heard == [
        (0, 1, "ranking the documents"),
        (1, 1, "ranked"),
        (0, 1, "ranking the documents"),
        (1, 1, "ranked"),
    ]
    assert set((templates["doctrine://index{?q,limit}"].meta or {})["fastmcp"]["tags"]) == {"doctrine"}
    assert set(tools) == {
        "doctrine_reload",
        "list_resources",
        "read_resource",
        "list_prompts",
        "get_prompt",
    }


@pytest.mark.feature("mcp-disclosure-tools")
async def test_the_read_tool_returns_pieces_and_says_what_it_cannot_return(home: Path) -> None:
    write_home(home, {"rule/long": "x" * 50_000, "skill/pic": skill("pic")})
    (home / "doctrine" / "skills" / "pic" / "a.png").write_bytes(b"\x89PNG\x00")
    async with caller(_server(), home) as client:
        long = {"uri": "doctrine://docs/rule/long"}
        first = mcp_client.texts(await client.call_tool_mcp("read_resource", long))
        rest = mcp_client.texts(await client.call_tool_mcp("read_resource", {**long, "offset": 40_000}))
        picture = await text_of(client, "read_resource", uri="skill://pic/a.png")
        unknown = await client.call_tool_mcp("read_resource", {"uri": "doctrine://docs/rule/lon"})
    assert first == ["x" * 40_000, "[cut at character 40000 of 50000: read on with offset=40000]"]
    assert rest == ["x" * 10_000]
    assert base64.b64decode(picture) == (home / "doctrine" / "skills" / "pic" / "a.png").read_bytes()
    assert unknown.is_error and "nearest: rule/long" in mcp_client.texts(unknown)[0]


@pytest.mark.feature("mcp-disclosure-caller-isolation")
async def test_two_callers_at_once_see_their_own_content_on_every_operation(home: Path, other: Path) -> None:
    server = _server()

    async def everything(root: Path) -> dict[str, Any]:
        async with caller(server, root) as client:
            return {
                "resources": {str(found.uri) for found in await client.list_resources()},
                "read": (await _read(client, "doctrine://docs/rule/one")).text,
                "tool": await text_of(client, "read_resource", uri="doctrine://docs/rule/one"),
                "prompts": [found.name for found in await client.list_prompts()],
                "greeting": client.instructions,
            }

    first, second = await asyncio.gather(everything(home), everything(other))
    assert first["read"] == first["tool"] == "0123456789" * 3
    assert second["read"] == second["tool"] == "the master's own"
    assert (first["prompts"], second["prompts"]) == (["handoff"], ["release"])
    assert (first["greeting"], second["greeting"]) == ("Greeting one.", "Greeting two.")
    assert "skill://handoff/SKILL.md" in first["resources"] - second["resources"]
    assert "skill://boss/SKILL.md" in second["resources"] - first["resources"]
    async with caller(server, other) as client:
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.read_resource("skill://handoff/SKILL.md")
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.get_prompt("handoff")


@pytest.mark.feature("mcp-disclosure-caller-isolation")
def test_the_doctrine_tools_ask_who_calls_at_each_call_and_keep_no_earlier_answerer(
    home: Path, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.mcp import _library, doctrine

    for root in (home, other):
        monkeypatch.setattr(_library, "caller_root", lambda root=root: root)
        assert doctrine.answer("", lambda read: {"read": str(read)}).get("read") == str(root)


@pytest.mark.feature("mcp-disclosure-caller-isolation")
async def test_a_caller_that_names_no_home_sees_no_content(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    async with caller(_server(), None) as client:
        assert await client.list_resources() == []
        assert await client.list_prompts() == []
        with pytest.raises(Exception):
            await client.read_resource("doctrine://index?q=one")
        refused = await client.call_tool_mcp("read_resource", {"uri": "doctrine://docs/rule/one"})
    assert refused.is_error and "names no profile home" in mcp_client.texts(refused)[0]


@pytest.mark.feature("mcp-disclosure-caller-isolation")
@pytest.mark.parametrize(
    "uri",
    [
        "doctrine://docs/..%2F..%2Findex.json",
        "doctrine://docs/%2Fetc%2Fpasswd",
        "doctrine://assets/..%2Findex.json",
        "doctrine://assets/skill/handoff/..%2F..%2Findex.json",
        "skill://handoff/..%2F..%2Findex.json",
    ],
)
async def test_an_address_that_leaves_the_home_is_refused(home: Path, uri: str) -> None:
    async with caller(_server(), home) as client:
        assert (await client.call_tool_mcp("read_resource", {"uri": uri})).is_error
        with pytest.raises(Exception, match="(?i)not found|unknown"):
            await client.read_resource(uri)


@pytest.mark.feature("mcp-disclosure-caller-isolation")
async def test_a_tampered_record_serves_no_file_outside_the_assets(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.mcp import _library, doctrine

    index = home / "doctrine" / "index.json"
    record = json.loads(index.read_text())
    record["sidecar"]["sections"]["skill/handoff"]["assets"]["templates/handoff.md"] = "doctrine/index.json"
    index.write_text(json.dumps(record))
    async with caller(_server(), home) as client:
        assert await client.list_resources() == []
    monkeypatch.setattr(_library, "caller_root", lambda: home)
    refused = doctrine.answer("", lambda root: {})
    assert refused == {"success": False, "error": "invalid doctrine asset for skill/handoff"}


@pytest.mark.feature("mcp-disclosure-reload")
async def test_a_changed_home_is_served_anew_with_a_notice_and_reported_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.mcp_serving.watch import refresh

    server = _server()
    told: list[str] = []
    for kind in ("tools", "prompts", "resources"):

        async def tell(kind: str = kind) -> None:
            told.append(kind)

        monkeypatch.setattr(server, f"notify_{kind}_changed", tell)
    async with caller(server, home) as client:
        before = await _read(client, "doctrine://docs/rule/one")
        unchanged = mcp_client.texts(await client.call_tool_mcp("read_resource", {"uri": "doctrine://docs/rule/one"}))
        assert await refresh(server) is False
        write_home(home, {"rule/one": "new text", "rule/two": "added"}, instructions="Greeting three.")
        listed = [
            str(found.uri) for found in await client.list_resources() if not str(found.uri).startswith("template://")
        ]
        assert await refresh(server) is True
        assert await refresh(server) is False
        after = await _read(client, "doctrine://docs/rule/one")
        index = await _read(client, "doctrine://index")
        changed = mcp_client.texts(await client.call_tool_mcp("read_resource", {"uri": "doctrine://docs/rule/one"}))
    assert "agentihooks/notice" not in (before.meta or {})
    notice = after.meta["agentihooks/notice"]
    assert "changed on disk at" in notice
    assert after.text == "new text"
    assert index.meta["agentihooks/notice"] == notice and "notice" not in json.loads(index.text)
    assert unchanged == ["0123456789" * 3]
    assert changed == ["new text", f"[{notice}]"]
    assert listed == [
        "doctrine://index",
        "doctrine://docs/rule/one",
        "doctrine://docs/rule/two",
        "doctrine://rule/one",
        "doctrine://rule/two",
        "skill://_front_door",
    ]
    assert sorted(told) == ["prompts", "resources", "tools"]


@pytest.mark.feature("mcp-disclosure-reload")
async def test_a_skill_file_changed_since_its_listing_is_refused_once_and_then_served_new(home: Path) -> None:
    file = home / "doctrine" / "skills" / "handoff" / "references" / "deep.md"
    async with caller(_server(), home) as client:
        await client.list_resources()
        file.write_text("DEEPER")
        stale = await client.call_tool_mcp("read_resource", {"uri": "skill://handoff/references/deep.md"})
        fresh = await text_of(client, "read_resource", uri="skill://handoff/references/deep.md")
    assert stale.is_error and "changed on disk while it was read" in mcp_client.texts(stale)[0]
    assert fresh == "DEEPER"


def _watchers() -> int:
    return sum(" _watch " in repr(task.get_coro()) for task in asyncio.all_tasks())


@pytest.mark.feature("mcp-disclosure-reload")
async def test_one_watcher_runs_while_the_server_serves_and_none_when_it_is_only_built(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.mcp_serving import watch

    monkeypatch.setattr(watch, "SECONDS", 0.01)
    server = _server()
    heard = asyncio.Event()

    async def tell() -> None:
        heard.set()

    monkeypatch.setattr(server, "notify_resources_changed", tell)
    assert _watchers() == 0
    async with caller(server, home) as first, caller(server, home):
        assert _watchers() == 1
        await first.list_resources()
        index = home / "doctrine" / "index.json"
        whole = index.read_text()
        index.write_text(whole[:40])
        await asyncio.sleep(0.2)
        assert _watchers() == 1 and not heard.is_set()
        index.write_text(whole)
        (home / "doctrine" / "docs" / "000.md").write_text("changed under the watcher")
        await asyncio.wait_for(heard.wait(), timeout=10)
        assert await read_text(first, "doctrine://docs/rule/one") == "changed under the watcher"
    assert _watchers() == 0


@pytest.mark.feature("mcp-watcher-survives-errors")
@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        ("wait", ["wait", "pause 15.0", "refresh", "wait", "refresh", "wait"]),
        ("refresh", ["wait", "refresh", "wait", "refresh", "wait"]),
    ],
)
async def test_a_failed_round_is_logged_and_the_next_round_still_reloads(
    failing: str, expected: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from scripts.mcp_serving import watch

    steps: list[str] = []

    def step(name: str) -> None:
        steps.append(name)
        if name == failing and steps.count(name) == 1:
            raise ModuleNotFoundError(f"late import in {name}")

    async def wait(_delay: float) -> None:
        step("wait")
        if steps.count("wait") > 2:
            raise asyncio.CancelledError

    async def refresh(_mcp: object) -> bool:
        step("refresh")
        return False

    async def pause(delay: float) -> None:
        steps.append(f"pause {delay}")

    monkeypatch.setattr(watch, "scheduled_wait", wait)
    monkeypatch.setattr(watch, "refresh", refresh)
    monkeypatch.setattr(asyncio, "sleep", pause)
    with pytest.raises(asyncio.CancelledError):
        await watch._watch(_server())
    assert steps == expected
    assert f"ModuleNotFoundError: late import in {failing}" in caplog.text


@pytest.mark.feature("mcp-disclosure-reload")
def test_the_library_keeps_the_homes_last_asked_for_and_drops_a_removed_one(tmp_path: Path) -> None:
    from hooks.mcp._library import Library

    roots = [write_home(tmp_path / name, {"rule/one": name}) for name in ("a", "b", "c")]
    library = Library(kept=2)
    first = library.home(roots[0])
    assert library.home(roots[0]) is first
    kept = library.home(roots[1])
    library.home(roots[2])
    assert library.home(roots[1]) is kept
    assert library.home(roots[0]) is not first
    index = roots[0] / "doctrine" / "index.json"
    whole = index.read_text()
    index.write_text("{")
    assert library.refresh() == frozenset()
    index.write_text(whole.replace("about rule/one", "changed"))
    assert library.refresh() == {roots[0]}
    assert library.home(roots[0]).reloaded
    os.replace(index, tmp_path / "gone.json")
    assert library.refresh() == {roots[0]}
    assert library.refresh() == frozenset()
    assert library.home(roots[1]) is kept


@pytest.mark.feature("mcp-server-memory")
def test_a_home_with_a_large_skill_file_is_read_without_holding_the_file(home: Path) -> None:
    from hooks.mcp import _library

    large = b"0123456789abcdef" * 2**16 * 12
    (home / "doctrine" / "skills" / "handoff" / "large.bin").write_bytes(large)
    _library._load(home, "")
    tracemalloc.start()
    try:
        held = _library._load(home, "")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    found = held.skills["handoff"].manifest.files["large.bin"]
    assert (found.digest, found.size) == ("sha256:" + hashlib.sha256(large).hexdigest(), len(large))
    assert peak < len(large) / 4


@pytest.mark.feature("mcp-server-memory")
def test_installed_node_packages_of_a_skill_are_neither_listed_nor_watched(home: Path) -> None:
    from hooks.mcp._library import Library

    folder = home / "doctrine" / "skills" / "handoff"
    package = folder / "scripts" / "node_modules" / "left-pad" / "index.js"
    package.parent.mkdir(parents=True)
    package.write_text("module.exports = 1")
    (folder / "scripts" / "run.js").write_text("run")
    library = Library()

    files = set(library.home(home).skills["handoff"].manifest.files)
    assert files == {"SKILL.md", "references/deep.md", "scripts/run.js"}
    package.write_text("module.exports = 22")
    assert library.refresh() == frozenset()
    (folder / "scripts" / "run.js").write_text("run it")
    assert library.refresh() == {home}


@pytest.mark.feature("mcp-server-memory")
def test_one_thread_reads_every_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.mcp import _library

    readers: list[int] = []
    whole = _library._load

    def noted(root: Path, reloaded: str) -> Any:
        readers.append(threading.get_ident())
        return whole(root, reloaded)

    monkeypatch.setattr(_library, "_load", noted)
    roots = [write_home(tmp_path / name, {"rule/one": name}) for name in ("a", "b", "c", "d")]
    library, together = _library.Library(), threading.Barrier(len(roots))

    def ask(root: Path) -> Path:
        together.wait(10)
        return library.home(root).root

    with ThreadPoolExecutor(len(roots)) as pool:
        assert list(pool.map(ask, roots)) == roots
    write_home(roots[0], {"rule/one": "changed", "rule/two": "new"})
    assert library.refresh() == {roots[0]}
    assert len(readers) == len(roots) + 1
    assert len(set(readers)) == 1


@pytest.mark.feature("mcp-disclosure-resources")
def test_a_skill_that_holds_a_link_is_left_out(home: Path) -> None:
    from hooks.mcp._library import Library

    (home / "doctrine" / "skills" / "handoff" / "references" / "out.md").symlink_to(home / "doctrine" / "index.json")
    assert Library().home(home).skills == {}


@pytest.mark.feature("mcp-server-instructions")
@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_the_greeting_is_the_callers_own_else_the_packages_on_either_protocol(home: Path, mode: str) -> None:
    from hooks.mcp import build_server
    from scripts.profiles import doctrine_check

    async with caller(_server(), home, mode=mode) as client:
        assert client.instructions == "Greeting one."
    async with caller(_server(), None, mode=mode) as client:
        greeting = client.instructions or ""
    assert "doctrine://index" in greeting.split("\n\n")[0]
    assert len(greeting.split("\n\n")[0]) <= doctrine_check.BUDGETS["opening"] == 512
    assert len(greeting) <= 2_000
    write_home(home, {"rule/one": "x"}, instructions="y" * 3_000)
    async with caller(_server(), home, mode=mode) as client:
        assert client.instructions == "y" * 2_000
    async with caller(build_server(["channels"]), None, mode=mode) as client:
        assert not client.instructions
