import importlib
import re
from importlib.metadata import distribution
from pathlib import Path
from typing import Any

import pytest
import yaml

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
NUMBERS = (0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15)
pytestmark = pytest.mark.feature("package-fastmcp-doctrine")


@pytest.fixture
def sidecar() -> dict[str, Any]:
    return yaml.safe_load((PACKAGE / "doctrine.yaml").read_text())


class TestPackageContent:
    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_document_is_available_to_every_role(self, sidecar: dict[str, Any]) -> None:
        document = sidecar["documents"]["fastmcp"]
        assert document["path"] == "manifestos/FASTMCP-MANIFESTO.md"
        assert not document.get("roles")
        text = (PACKAGE / document["path"]).read_text()
        assert not text.startswith("---\nroles:")
        assert "Copilot" not in text

    @pytest.mark.parametrize(
        "name, filename",
        [("ci", "CI-MANIFESTO.md"), ("dev", "DEVELOPMENT-MANIFESTO.md"), ("fastmcp", "FASTMCP-MANIFESTO.md")],
    )
    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_package_owned_documents_resolve(self, name: str, filename: str) -> None:
        layers = importlib.import_module("hooks.doctrine.layers")
        loader = importlib.import_module("hooks.doctrine.loader")
        doctrine = loader.load([layers.Layer("package", PACKAGE)])
        document = doctrine.documents[name]
        assert document.path == PACKAGE / "manifestos" / filename
        assert document.path is not None and document.path.is_file()
        source = document.path.read_text()
        metadata = yaml.safe_load(source.split("---", 2)[1]) if source.startswith("---\n") else {}
        assert document.roles == tuple(metadata.get("roles", ()))

    @pytest.mark.parametrize("number", NUMBERS)
    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_each_number_has_an_independent_slice(self, sidecar: dict[str, Any], number: int) -> None:
        text = (PACKAGE / "manifestos" / "FASTMCP-MANIFESTO.md").read_text()
        headings = list(re.finditer(r"^## (\d+)\. (.+)$", text, re.M))
        assert tuple(int(item[1]) for item in headings) == NUMBERS
        index = NUMBERS.index(number)
        heading = headings[index]
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sliced = importlib.import_module("hooks.doctrine.slicer").slice(text, str(number))
        assert sliced == text[heading.start() : end]
        entry = sidecar["sections"][f"fastmcp.{number}"]
        assert entry["document"] == "fastmcp"
        assert entry["title"] == heading[2]
        assert entry["level"] == ("trigger" if number == 0 else "request")
        assert not entry.get("roles")
        assert sliced.splitlines()[1:] and len(sliced.strip()) > len(heading[0])
        assert sliced.count("\n## ") == 0

    @pytest.mark.feature("connector-documentation")
    def test_connectors_section_cites_the_runtime_contract(self, sidecar: dict[str, Any]) -> None:
        entry = sidecar["sections"]["fastmcp.13"]
        document = sidecar["documents"][entry["document"]]
        text = (PACKAGE / document["path"]).read_text()
        section = importlib.import_module("hooks.doctrine.slicer").slice(text, "13")
        body = section.partition("\n")[2].strip()
        assert body
        assert "hooks.connectors.contract" in body

    @pytest.mark.parametrize("number", ("3", "13"))
    @pytest.mark.feature("fastmcp-second-reference")
    def test_the_second_reference_server_resolves(self, number: str) -> None:
        text = (PACKAGE / "manifestos" / "FASTMCP-MANIFESTO.md").read_text()
        body = importlib.import_module("hooks.doctrine.slicer").slice(text, number).partition("\n")[2]
        brain = distribution("agentibrain")
        home = dict(row.split(", ", 1) for row in brain.metadata.get_all("Project-URL") or [])["Repository"]
        repository = home.rsplit("/", 1)[1]
        assert re.search(rf"\b{re.escape(repository)}\b", body)
        if number == "3":
            first, second = re.search(r"References: (\S+), (\S+ `[^`]+`)\.", body).groups()  # type: ignore[union-attr]
            assert first == "agentihooks"
            folder = second.removeprefix(f"{repository} ").strip("`")
            page = (PACKAGE.parents[1] / "docs" / "reference" / "connectors.md").read_text()
            told = page[page.index(f"[{repository}]({home}/") :]
            assert f"`{folder}/app/server.py` is the second server" in told
        else:
            group = importlib.import_module("hooks.connectors.discovery").GROUP
            assert f"`{group}`" in body
            (entry,) = brain.entry_points.select(group=group, name="brain")
            assert callable(entry.load())

    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_scope_digest_and_exact_triggers(self, sidecar: dict[str, Any]) -> None:
        entry = sidecar["sections"]["fastmcp.0"]
        assert 0 < len(entry["digest"]) <= 400
        assert entry["triggers"] == {
            "paths": ["**/hooks/mcp/**", "**/mcp/**/*.py"],
            "tools": ["bash.fastmcp"],
            "content": ["^(from|import) fastmcp", r"^from mcp\.server"],
        }
        patterns = [re.compile(pattern, re.M) for pattern in entry["triggers"]["content"]]
        assert patterns[0].search("from fastmcp import FastMCP")
        assert patterns[0].search("import fastmcp")
        assert patterns[1].search("from mcp.server import Server")
        assert not patterns[1].search("from mcpXserver import Server")

    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_rules_and_front_door(self, sidecar: dict[str, Any]) -> None:
        rules = sidecar["rules"]
        for name, tool in (("worktrees", "bash.git"), ("code-intelligence", "mcp__serena")):
            entry = rules[f"rule.{name}"]
            assert entry["level"] == "trigger"
            assert entry["triggers"] == {"tools": [tool]}
            assert (PACKAGE / entry["path"]).is_file()
            assert 0 < len(entry["digest"]) <= 400
        delivery = sidecar["sections"]["rule/delivery-tiers"]
        assert delivery["assets"] == ["templates/changelog.md", "templates/pull-request.md"]
        assert delivery["enforcements"] == ["branch_guard", "prod_lockdown"]
        assert 0 < len(delivery["digest"]) <= 400
        assert "rule/delivery-tiers" not in rules
        assert "rule.delivery-tiers" not in rules
        assert sidecar["front_door"] == ["worktree", "handoff"]
        assert all((PACKAGE / "skills" / name / "SKILL.md").is_file() for name in sidecar["front_door"])

    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_toolbelt_is_split_at_every_heading(self, sidecar: dict[str, Any]) -> None:
        text = (PACKAGE / "rules" / "agentihooks-toolbelt.md").read_text()
        headings = re.findall(r"^## (.+)$", text, re.M)
        entries = {key: value for key, value in sidecar["rules"].items() if key.startswith("rule.toolbelt.")}
        assert headings and {entry["heading"] for entry in entries.values()} == set(headings)
        always = {"Respect injected context", "Use agentihooks"}
        for entry in entries.values():
            assert entry["path"] == "rules/agentihooks-toolbelt.md"
            assert entry["level"] == ("always" if entry["heading"] in always else "request")
            if entry["level"] == "always":
                assert 0 < len(entry["digest"]) <= 400
        assert {entry["heading"] for entry in entries.values() if entry["level"] == "always"} == always

    @pytest.mark.parametrize("name", ("read-docs", "swarm-maker"))
    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_skill_descriptions_replace_routing_rules(self, name: str) -> None:
        assert not (PACKAGE / "rules" / f"{name}.md").exists()
        _, front, _ = (PACKAGE / "skills" / name / "SKILL.md").read_text().split("---", 2)
        description = yaml.safe_load(front)["description"]
        expected = (
            ("gate", "ledger", "setting", "swarm", "docs")
            if name == "read-docs"
            else (
                "custom profiles",
                "purpose",
                "swarm",
                "overlay",
            )
        )
        assert all(term in description for term in expected)

    @pytest.mark.feature("package-fastmcp-doctrine")
    def test_enforcement_mapping_covers_every_lint_section(self) -> None:
        text = (PACKAGE / "manifestos" / "FASTMCP-MANIFESTO.md").read_text()
        mapping = text.split("## 15. Enforcement mapping", 1)[1]
        rows = re.findall(r"^\| `([^`]+)` \| ([\d, ]+) \|", mapping, re.M)
        assert rows
        assert {int(number) for _, numbers in rows for number in numbers.split(",")} >= {1, 2, 4, 5, 7, 8, 9, 10, 12}
        assert all(rule.startswith("fastmcp-") for rule, _ in rows)


@pytest.mark.feature("package-fastmcp-doctrine")
def test_package_layer_alone_passes_the_doctrine_gate() -> None:
    layers = importlib.import_module("hooks.doctrine.layers")
    loader = importlib.import_module("hooks.doctrine.loader")
    gate = importlib.import_module("hooks.doctrine.gate")
    selected = [layers.Layer("package", PACKAGE)]
    doctrine = loader.load(selected)
    assert gate.check(doctrine, selected) == []
    assert all(not doctrine.sections[f"fastmcp.{number}"].roles for number in NUMBERS)
