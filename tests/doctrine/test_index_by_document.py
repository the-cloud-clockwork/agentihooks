"""The doctrine index names every section in one row for each document and gives only addresses that answer."""

from __future__ import annotations

import json
from collections import OrderedDict
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from hooks.doctrine import budget, gate, loader
from hooks.doctrine.layers import Layer
from hooks.doctrine.schema import DoctrineError, parse
from scripts.doctrine.compile import Compiled, compile
from scripts.profiles import compiled, doctrine
from tests.doctrine import master_world
from tests.doctrine.master_world import EXPECTED, body, named

ADDRESSES = {address: label for label, addresses in EXPECTED.items() for address in addresses}
EXCLUDED = ["delivery-requirements-manifesto", "anton-platform-setup"]
BEFORE, REQUEST, BELOW, ABOVE = "before its tool or file", "on request", "told below", "told above"


@pytest.fixture(scope="module")
def layers(tmp_path_factory: pytest.TempPathFactory) -> list[Layer]:
    return master_world.write(tmp_path_factory.mktemp("master"))


def _built(layers: list[Layer], excluded: list[str] | None = None) -> Compiled:
    origins = master_world.origins(layers, excluded or [])
    return compile([origin.doctrine for origin in origins], master_world.ROLES, "claude")


@pytest.fixture
def served(layers: list[Layer], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home whose documents the server reads from the master's layers."""
    from hooks.context import profile_chain
    from hooks.mcp import _session
    from hooks.mcp._library import LIBRARY
    from scripts.mcp_serving import lifespan, limits
    from tests.mcp_homes import write_home

    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", False)
    for name, empty in (("_homes", OrderedDict[Path, Any]()), ("_changed", set[Path]()), ("_left", dict[Path, Any]())):
        monkeypatch.setattr(LIBRARY, name, empty)
    monkeypatch.setattr(lifespan, "_layers", lambda home=None: tuple(layers))
    monkeypatch.setattr(lifespan, "_layer_gone", lambda rendered: False)
    monkeypatch.setattr(limits, "HttpRateLimit", partial(limits.HttpRateLimit, burst=10_000))
    home = write_home(tmp_path / "home", {"rule/kept": "KEPT\n"})
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": {"profiles": "x", "chain": []}}))
    return home


def _server() -> Any:
    from hooks.mcp import build_server

    return build_server(["doctrine", "disclosure"])


@pytest.mark.feature("doctrine-index-by-document")
def test_one_parser_finds_every_id_of_the_master_within_the_limits(layers: list[Layer]) -> None:
    built = _built(layers)
    assert len(ADDRESSES) == 146
    assert named(built.index) == ADDRESSES
    assert budget.measure("kernel", built.kernel) is None
    assert len(built.index) <= 2_500
    documents = [row.partition(" — ")[0] for row in built.index.splitlines()]
    assert len(documents) == len(set(documents)) == 12
    assert built.index in built.kernel
    assert "BODY OF" not in built.kernel
    assert built == _built(layers)


@pytest.mark.feature("doctrine-index-by-document")
def test_a_row_gives_id_title_moments_and_address(layers: list[Layer]) -> None:
    rows = _built(layers).index.splitlines()
    assert (
        f"ci — CI Manifesto — {BEFORE}: 2 3.1 4.1; {REQUEST}: 2.1 7.5 8 12 12.1; {BELOW}: 3 4 5 → doctrine://ci/…"
        in rows
    )
    assert (
        f"anton-core-ci — Anton Core CI Manifesto — {REQUEST}: preamble 2.1 2.2 3 4 8 12 → doctrine://anton-core-ci/…"
        in rows
    )


@pytest.mark.feature("doctrine-index-by-document")
def test_a_document_that_stands_alone_keeps_its_own_address(tmp_path: Path) -> None:
    found = parse({"version": 1, "sections": {"python": {"title": "Python style"}}}, tmp_path)
    assert compile(found, [("engineer", "R")], "claude").index == (
        "python — Python style — on request → doctrine://python"
    )


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_every_address_of_the_index_reads_back_through_the_client(layers: list[Layer], served: Path) -> None:
    from tests.mcp_homes import caller

    async with caller(_server(), served) as client:
        for address in named(_built(layers).index):
            name = address.removeprefix("doctrine://")
            marker = name.replace("anton-core-ci/", "ANTON-CORE-CI-MANIFESTO#")
            marker = marker.replace("anton-development-addendum/", "ANTON-DEVELOPMENT-ADDENDUM#")
            marker = marker.replace("anton-platform-setup/", "ANTON-PLATFORM-SETUP#")
            resource = (await client.read_resource(address))[0]
            assert body(marker) in getattr(resource, "text", ""), address


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_short_section_names_keep_one_exact_answer_through_command_and_resource(
    served: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.doctrine import cli
    from tests.mcp_homes import caller

    cases = {
        "ci.2.1": "ci/2.1",
        "dev.4.1": "dev/4.1",
        "fastmcp.3": "fastmcp/3",
        "anton-core-ci.2.2": "ANTON-CORE-CI-MANIFESTO#2.2",
    }
    async with caller(_server(), served) as client:
        index = json.loads(getattr((await client.read_resource("doctrine://index"))[0], "text", ""))["documents"]
        addresses = {row["id"]: row["uri"] for row in index}
        for name, marker in cases.items():
            assert cli.main(["read", name, "--home", str(served)]) == 0
            text = capsys.readouterr().out
            assert text.count(body(marker)) == 1
            assert text.count("BODY OF ") == 1
            resource = (await client.read_resource(addresses[name]))[0]
            assert resource.text == text


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
@pytest.mark.parametrize("interface", ["command", "resource"])
async def test_every_indexed_manifesto_reads_by_its_written_citation(
    layers: list[Layer], served: Path, capsys: pytest.CaptureFixture[str], interface: str
) -> None:
    from urllib.parse import quote

    from scripts.doctrine import cli
    from tests.mcp_homes import caller

    built = _built(layers)
    owners = set(built.manifestos) | {
        doctrine.citation_alias(path.stem) for layer in layers for path in (layer.root / "manifestos").glob("*.md")
    }
    failures = []
    visited = set()
    async with caller(_server(), served) as client:
        rows = [row.partition(" — ") for row in built.index.splitlines()]
        for owner, _, rest in [row for row in rows if row[0] in owners]:
            title = rest.partition(" — ")[0]
            address = next(
                address
                for address in named(built.index)
                if address.startswith(f"doctrine://{owner}/") and address.rpartition("/")[2][0].isdigit()
            )
            number = address.rpartition("/")[2]
            citation = f"{title} §{number}"
            assert cli.main(["read", address, "--home", str(served), "--depth", "0"]) == 0
            expected = capsys.readouterr().out
            assert expected.count("BODY OF ") == 1
            visited.add(owner)
            if interface == "command":
                status = cli.main(["read", citation, "--home", str(served), "--depth", "0"])
                captured = capsys.readouterr()
                actual = captured.out if status == 0 else captured.err
                if actual != expected:
                    failures.append((citation, actual))
            else:
                baseline = (await client.read_resource(f"doctrine://docs/{quote(f'{owner}.{number}', safe='')}"))[
                    0
                ].text
                actual = (await client.read_resource(f"doctrine://docs/{quote(citation, safe='')}"))[0].text
                if actual != baseline:
                    failures.append((citation, actual))
    assert set(built.manifestos) <= visited
    assert len(visited) == 7
    assert failures == []


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
@pytest.mark.parametrize("citation, prefix", [("CI Manifesto §2.99", "ci"), ("FastMCP Manifesto §3.99", "fastmcp")])
async def test_an_unknown_section_suggests_only_its_own_manifesto(
    served: Path, capsys: pytest.CaptureFixture[str], citation: str, prefix: str
) -> None:
    from urllib.parse import quote

    from mcp.shared.exceptions import MCPError

    from scripts.doctrine import cli
    from tests.mcp_homes import caller

    assert cli.main(["read", citation, "--home", str(served)]) == 1
    error = capsys.readouterr().err
    suggestions = error.split("nearest: ", 1)[1].split(";", 1)[0].split(", ")
    assert suggestions != ["none"]
    assert all(name.startswith((f"{prefix}.", f"{prefix}#")) for name in suggestions)
    async with caller(_server(), served) as client:
        with pytest.raises(MCPError) as failure:
            await client.read_resource(f"doctrine://docs/{quote(citation, safe='')}")
        assert "nearest: " + ", ".join(suggestions) in str(failure.value)


@pytest.mark.feature("doctrine-command-addresses")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_a_shared_manifesto_title_refuses_to_choose_a_section(
    served: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from urllib.parse import quote

    from mcp.shared.exceptions import MCPError

    from scripts.doctrine import cli
    from scripts.mcp_serving import lifespan
    from tests.mcp_homes import caller

    root = tmp_path / "ambiguous"
    (root / "manifestos").mkdir(parents=True)
    for name in ("FIRST", "SECOND"):
        (root / "manifestos" / f"{name}.md").write_text(f"# {name}\n\n## 1. Part\n\n{name} ONLY\n")
    (root / "doctrine.yaml").write_text(
        "version: 1\ndocuments:\n"
        "  first: {path: manifestos/FIRST.md, title: Shared Manifesto}\n"
        "  second: {path: manifestos/SECOND.md, title: Shared Manifesto}\n"
    )
    monkeypatch.setattr(lifespan, "_layers", lambda home=None: (Layer("bundle", root),))
    assert cli.main(["read", "Shared Manifesto §1", "--home", str(served)]) == 1
    assert "ambiguous citation" in capsys.readouterr().err
    async with caller(_server(), served) as client:
        with pytest.raises(MCPError, match="ambiguous citation"):
            await client.read_resource(f"doctrine://docs/{quote('Shared Manifesto §1', safe='')}")


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_each_title_and_exact_address_stays_in_the_resource_the_search_and_the_trigger_table(
    layers: list[Layer], served: Path
) -> None:
    from urllib.parse import quote

    from hooks.doctrine import index
    from tests.mcp_homes import caller

    origins = master_world.origins(layers)
    documents = {key: item for origin in origins for key, item in origin.doctrine.documents.items()}
    entries = [
        entry
        for origin in origins
        for entry in (*origin.doctrine.sections.values(), *origin.doctrine.rules.values())
        if not entry.roles or {name for name, _ in master_world.ROLES}.intersection(entry.roles)
    ]
    built = _built(layers)
    async with caller(_server(), served) as client:
        listed = json.loads(getattr((await client.read_resource("doctrine://index"))[0], "text", ""))["documents"]
        rows = {row["uri"]: row for row in listed}
        for entry in entries:
            document, name = index.split(entry, documents)
            row = rows[f"doctrine://{document}/{name}"]
            title = entry.title or entry.heading
            assert title in row["title"]
            words = quote(f"{name} {title}", safe="")
            found = json.loads(getattr((await client.read_resource(f"doctrine://index?q={words}"))[0], "text", ""))[
                "matches"
            ]
            tokens = [*entry.triggers, *entry.paths, *entry.content]
            assert all(token in row["when"] for token in tokens), entry.id
            first = found[0]
            assert first["uri"].endswith(name) and title in first["title"], entry.id
            assert all(token in first["when"] for token in tokens), entry.id
            if ADDRESSES[row["uri"]] == BEFORE and entry.level == "trigger":
                trigger = built.triggers[index.canonical(entry.id)]
                assert set(tokens) <= {*trigger.tools, *trigger.paths, *trigger.content}
    assert {address for address, label in ADDRESSES.items() if label == BEFORE} <= {
        "doctrine://" + "/".join(index.split(entry, documents))
        for entry in entries
        if index.canonical(entry.id) in built.triggers
    }


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_every_id_the_server_lists_and_both_rule_spellings_stay_readable(served: Path) -> None:
    from urllib.parse import quote

    from tests.mcp_homes import caller

    def _docs(name: str) -> str:
        return name if name.startswith("doctrine://") else f"doctrine://docs/{quote(name, safe='')}"

    pairs = [("rule/worktrees", "rule.worktrees"), ("rule/toolbelt.cause", "rule.toolbelt.cause")]
    async with caller(_server(), served) as client:
        listed = json.loads(getattr((await client.read_resource("doctrine://index"))[0], "text", ""))["documents"]
        assert {"rule.worktrees", "rule/worktrees", "rule.toolbelt.cause"} <= {row["id"] for row in listed}
        for row in listed:
            resource = (await client.read_resource(row["uri"]))[0]
            assert getattr(resource, "text", None), row["id"]
        for slash, dotted in pairs:
            texts = [(await client.read_resource(_docs(name)))[0].text for name in (slash, dotted)]
            assert texts[0] == texts[1] and body(slash) in texts[0]
        fastmcp_text = (await client.read_resource(_docs("FASTMCP-MANIFESTO#0")))[0].text
        assert body("fastmcp/0") in fastmcp_text
        for name in ("dev.4.2", "dev/4.2", "doctrine://dev/4.2", "DEVELOPMENT-MANIFESTO#4.2", "development.4.2"):
            text = (await client.read_resource(_docs(name)))[0].text
            assert body("dev/4.2") in text, name


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("uri", "listed"),
    [
        ("doctrine://dev/4.2", True),
        ("doctrine://development/4.2", True),
        ("doctrine://DEVELOPMENT-MANIFESTO/4.2", False),
    ],
)
async def test_a_document_declared_under_another_name_than_its_file_is_read_by_that_name(
    served: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uri: str, listed: bool
) -> None:
    from urllib.parse import quote

    from scripts.mcp_serving import lifespan
    from tests.mcp_homes import caller

    root = tmp_path / "bundle"
    (root / "manifestos").mkdir(parents=True)
    (root / "manifestos" / "DEVELOPMENT-MANIFESTO.md").write_text("# Development\n\n## 4.2 Changes\n\nCHANGES\n")
    (root / "doctrine.yaml").write_text(
        "version: 1\ndocuments:\n  dev: {path: manifestos/DEVELOPMENT-MANIFESTO.md, title: Development}\n"
    )
    monkeypatch.setattr(lifespan, "_layers", lambda home=None: (Layer("bundle", root),))
    async with caller(_server(), served) as client:
        for name in ("dev.4.2", "doctrine://dev/4.2", "development.4.2"):
            address = name if name.startswith("doctrine://") else f"doctrine://docs/{quote(name, safe='')}"
            text = (await client.read_resource(address))[0].text
            assert "CHANGES" in text, name
        assert (uri in {str(resource.uri) for resource in await client.list_resources()}) is listed
        assert "CHANGES" in getattr((await client.read_resource(uri))[0], "text", "")


@pytest.mark.feature("doctrine-index-by-document")
@pytest.mark.xdist_group("mcp-sdk")
@pytest.mark.asyncio
async def test_an_unknown_resource_section_names_the_index_search(served: Path) -> None:
    from mcp.shared.exceptions import MCPError

    from tests.mcp_homes import caller

    async with caller(_server(), served) as client:
        with pytest.raises(MCPError, match=r"unknown id; read resource doctrine://index\?q="):
            await client.read_resource("doctrine://development/999")


@pytest.mark.feature("doctrine-index-by-document")
def test_the_record_of_a_compiled_home_knows_the_declared_document_names(layers: list[Layer]) -> None:
    plan = doctrine.Plan([], [], {}, {"ci": ["OTHER"]}, {})
    aliases = compiled.record(plan, _built(layers)).aliases
    assert aliases["dev"] == ["DEVELOPMENT-MANIFESTO"]
    assert aliases["ci"] == ["OTHER"]
    assert "shared" not in aliases and "role.master" not in aliases


RULE_FILE = '---\npaths:\n  - "**/*.sh"\n---\n\n# Shell\n\nSHELL BODY\n'
TWICE = """version: 1
sections:
  rule/shell: {level: request, digest: SECTION DIGEST, triggers: {tools: [bash.old]}}
  rule/plain: {level: request, digest: PLAIN DIGEST}
rules:
  rule.shell:
    {path: .claude/rules/shell.md, level: trigger, roles: ROLES, digest: ENTRY DIGEST,
     triggers: {tools: [bash.sh], paths: ["**/*.bash"]}}
"""


def _twice(root: Path, roles: str) -> tuple[list[Layer], dict[str, Path]]:
    file = root / ".claude" / "rules" / "shell.md"
    file.parent.mkdir(parents=True)
    file.write_text(RULE_FILE)
    (root / "doctrine.yaml").write_text(TWICE.replace("ROLES", roles))
    return [Layer("bundle", root)], {file.name: file}


@pytest.mark.feature("doctrine-index-by-document")
def test_a_rule_declared_twice_gives_one_name_one_rule_file_and_one_trigger_row(tmp_path: Path) -> None:
    found = compiled.origins(*_twice(tmp_path / "bundle", "[engineer]"))
    built = compiled.build(found, [("engineer", tmp_path)])
    assert named(built.index) == {"doctrine://rule/shell": BEFORE, "doctrine://rule/plain": REQUEST}
    assert built.index.count("shell") == 1
    row = built.triggers["rule/shell"]
    assert set(built.triggers) == {"rule/shell"}
    assert (row.tools, row.paths) == (("bash.sh",), ("**/*.bash",))
    home = tmp_path / "home"
    home.mkdir()
    compiled.write(home, built, str)
    assert [path.name for path in (home / "rules").iterdir()] == ["shell.md"]
    assert "SHELL BODY" in (home / "rules" / "shell.md").read_text()


@pytest.mark.feature("doctrine-index-by-document")
def test_a_rule_entry_of_another_role_leaves_the_section_named_on_request(tmp_path: Path) -> None:
    found = compiled.origins(*_twice(tmp_path / "bundle", "[master]"))
    built = compiled.build(found, [("engineer", tmp_path)])
    assert named(built.index)["doctrine://rule/shell"] == REQUEST
    assert not built.triggers and not built.path_rules


@pytest.mark.feature("doctrine-index-by-document")
def test_a_request_rule_whose_file_names_paths_keeps_them(layers: list[Layer]) -> None:
    built = _built(layers)
    assert ADDRESSES["doctrine://rule/agent-class"] == REQUEST
    assert built.triggers["rule/agent-class"].paths == ("**/profile.yml", "**/command.yml")
    assert set(built.path_rules) == {
        f"rule/{name}" for name in ("agent-class", "git-workflow", "operator-rules", "python-files", "shell-scripts")
    }


@pytest.mark.feature("doctrine-index-by-document")
def test_an_excluded_manifesto_is_not_named(layers: list[Layer]) -> None:
    left = named(_built(layers, EXCLUDED).index)
    gone = ("doctrine://delivery/", "doctrine://anton-platform-setup/")
    assert left == {address: label for address, label in ADDRESSES.items() if not address.startswith(gone)}
    assert len(ADDRESSES) - len(left) == 31


@pytest.mark.feature("doctrine-index-by-document")
def test_fallback_excluded_manifestos_remain_available_to_the_disclosed_compiler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import manifestos, render

    monkeypatch.delenv("CI_MANIFESTO_PATH", raising=False)
    monkeypatch.delenv("MANIFESTOS_DIR", raising=False)
    profile = tmp_path / "engineer"
    profile.mkdir()
    (profile / "profile.yml").write_text(
        "name: engineer\nmanifestos: {exclude: [LAW-MANIFESTO.md], include: [CI.md]}\n"
    )
    documents = tmp_path / "manifestos"
    documents.mkdir()
    excluded = documents / "LAW-MANIFESTO.md"
    excluded.write_text("# Law\n\nExcluded whole text marker.\n")
    (documents / "CI.md").write_text("# CI\n\nIncluded whole text marker.\n")
    dirs = [("engineer", profile)]
    fallback = render.build_persona(dirs, ["engineer"], tmp_path, [], ("begin", "end"))
    assert "Excluded whole text marker." not in fallback
    assert "Included whole text marker." in fallback
    assert excluded in manifestos.paths(tmp_path, dirs, disclosed=True)
    handed: list[object] = []
    monkeypatch.setattr(compiled, "origins", lambda _layers, _rules, excluded: handed.append(excluded) or [])
    render._origins(tmp_path, dirs)  # pyright: ignore[reportPrivateUsage]
    assert handed == [[]]


FLOORS = """---
priority: 1
---

# Floors

## Security

- Never print a secret.

```
## not a heading
```

### Deeper

- Name it.

## 5. Other

OTHER
"""
SECURITY = "## Security\n\n- Never print a secret.\n\n```\n## not a heading\n```\n\n### Deeper\n\n- Name it."


def _floor(root: Path, entry: str) -> list[Layer]:
    root.mkdir(exist_ok=True)
    (root / "floors.md").write_text(FLOORS)
    (root / "doctrine.yaml").write_text(
        f"version: 1\nkernel:\n  shared/security: {entry}\nsections:\n"
        "  shared/security: {level: always, digest: SECURITY DIGEST}\n"
        "  shared/other: {level: always, digest: OTHER DIGEST}\n"
    )
    return [Layer("bundle", root)]


def _kernel(layers: list[Layer]) -> str:
    return compile(loader.load(layers), [("engineer", "R")], "claude").kernel


@pytest.mark.feature("doctrine-index-by-document")
def test_a_floor_taken_by_heading_stands_word_for_word_and_once(tmp_path: Path) -> None:
    layers = _floor(tmp_path / "bundle", "{path: floors.md, heading: Security}")
    kernel = _kernel(layers)
    assert f"\n\n{SECURITY}\n\n" in kernel
    assert kernel.count("Never print a secret.") == 1
    assert "SECURITY DIGEST" not in kernel and "OTHER DIGEST" in kernel
    assert "OTHER\n" not in kernel
    found = loader.load(layers)
    checked = gate._compile(found, gate.catalogue(layers), gate._floors(found)[0])  # pyright: ignore[reportPrivateUsage]
    assert checked.outputs["kernel"] == f"{SECURITY}\n\nOTHER DIGEST"
    row = next(row for row in compiled.rows(compiled.origins(layers, {})) if row.text == SECURITY)
    assert row.file.name == "floors.md"


@pytest.mark.feature("doctrine-index-by-document")
def test_a_floor_is_found_by_its_title_without_the_number_and_whole_without_a_heading(tmp_path: Path) -> None:
    assert "## 5. Other\n\nOTHER" in _kernel(_floor(tmp_path / "one", "{path: floors.md, heading: Other}"))
    whole = _kernel(_floor(tmp_path / "two", "{path: floors.md}"))
    assert FLOORS.partition("---\n\n")[2].strip() in whole
    assert "priority: 1" not in whole


@pytest.mark.feature("doctrine-index-by-document")
def test_a_floor_whose_heading_is_gone_is_refused_by_name(tmp_path: Path) -> None:
    layers = _floor(tmp_path / "bundle", "{path: floors.md, heading: Gone}")
    with pytest.raises(DoctrineError, match="shared/security names no heading of floors.md: Gone"):
        _kernel(layers)
    found = [item.message for item in gate.check(loader.load(layers), layers) if item.where == "shared/security"]
    assert "kernel entry shared/security names no heading of floors.md: Gone" in found


@pytest.mark.feature("doctrine-index-by-document")
def test_a_kernel_entry_never_takes_the_text_of_a_manifesto(tmp_path: Path) -> None:
    layers = _floor(tmp_path / "bundle", "{path: manifestos/LAW-MANIFESTO.md, heading: Law}")
    (tmp_path / "bundle" / "manifestos").mkdir()
    (tmp_path / "bundle" / "manifestos" / "LAW-MANIFESTO.md").write_text("# Law\n\nLAW\n")
    with pytest.raises(DoctrineError, match="stays on demand"):
        _kernel(layers)
