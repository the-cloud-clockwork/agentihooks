import importlib
import re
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


@pytest.mark.feature("doctrine-local-test-ban-names-its-lift")
def test_the_gates_digest_states_the_local_test_ban_and_its_only_lift(sidecar: dict[str, Any]) -> None:
    entry = sidecar["sections"]["dev.6.1"]
    digest = " ".join(entry["digest"].split())

    assert (entry["document"], entry["title"], entry["level"]) == ("dev", "The gates", "trigger")
    assert entry["triggers"] == {"tools": ["bash.pytest"]}
    assert "No test or mutation runs on this machine" in digest
    assert "Only AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true, set by the user, lifts the ban" in digest
    assert "a wish to save time is not that lift" in digest
    assert len(digest) <= 400


@pytest.mark.feature("doctrine-local-test-ban-names-its-lift")
def test_the_start_renderer_names_a_section_by_the_document_names_the_sidecar_declares(tmp_path: Path) -> None:
    from scripts.profiles import doctrine
    from scripts.profiles import sidecar as sidecars

    found = sidecars.load(PACKAGE, sidecars.registered([PACKAGE]))
    assert found is not None
    aliases = doctrine.with_documents({"development": ["DEVELOPMENT-MANIFESTO"]}, found.documents)
    held = "DEVELOPMENT-MANIFESTO#6.1"

    assert found.documents["dev"] == "DEVELOPMENT-MANIFESTO"
    assert aliases["dev"] == ["DEVELOPMENT-MANIFESTO"] and aliases["development"] == ["DEVELOPMENT-MANIFESTO"]
    assert doctrine.resolve("dev.6.1", {held}, aliases) == held
    with pytest.raises(doctrine.DoctrineError):
        doctrine.resolve("dev.6.1", {held}, {"development": ["DEVELOPMENT-MANIFESTO"]})
    assert doctrine._withheld(PACKAGE, "dev.6.1", set(), found.documents)  # pyright: ignore[reportPrivateUsage]
    assert not doctrine._withheld(PACKAGE, "dev.6.1", {held}, found.documents)  # pyright: ignore[reportPrivateUsage]
    assert not doctrine._withheld(PACKAGE, "dev.6.1", set(), {})  # pyright: ignore[reportPrivateUsage]
    (tmp_path / "doctrine.yaml").write_text("version: 1\ndocuments:\n  loose:\n    title: No file\n")
    loose = sidecars.load(tmp_path, sidecars.registered([tmp_path]))
    assert loose is not None and dict(loose.documents) == {}
