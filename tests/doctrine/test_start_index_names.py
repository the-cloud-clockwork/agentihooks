"""The start index names what a home keeps to read, never a text its start already prints whole."""

from pathlib import Path

import pytest

from hooks.doctrine import layers, loader
from hooks.doctrine.schema import Doctrine, parse
from scripts.doctrine.compile import compile

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"


def _doctrine(root: Path) -> Doctrine:
    (root / "whole.md").write_text("---\ndescription: whole\n---\n\n# Whole\n\nEvery word of it.\n")
    (root / "part.md").write_text("# Part\n\nTold.\n\n# Rest\n\nNot told.\n")
    (root / "digest.md").write_text("# Digest\n\nThe long text behind the digest.\n")
    rules = {
        name: {"path": f"{name}.md", "level": "always", "digest": f"The digest of {name}."}
        for name in ("whole", "part", "digest")
    }
    kernel = {
        "rule/whole": {"path": "whole.md", "heading": "Whole"},
        "rule/part": {"path": "part.md", "heading": "Part"},
        "rule/digest": {"text": "The digest of digest."},
    }
    entries = {f"rule.{name}": rule for name, rule in rules.items()}
    return parse({"version": 1, "rules": entries, "kernel": kernel}, root)


@pytest.mark.feature("start-index-names-no-text-printed-whole")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_text_printed_whole_leaves_the_start_index_and_a_digest_stays(tmp_path: Path, harness: str) -> None:
    compiled = compile(_doctrine(tmp_path), [("engineer", "Role")], harness)
    assert "Every word of it." in compiled.kernel
    assert "The long text behind the digest." not in compiled.kernel
    assert compiled.index == "rule — Rules — told above: digest part → doctrine://rule/…"


@pytest.mark.feature("start-index-names-no-text-printed-whole")
def test_the_shared_rule_of_the_package_is_told_and_not_named() -> None:
    doctrine = loader.load([layers.Layer("package", PACKAGE)])
    compiled = compile(doctrine, [("engineer", "Role")], "claude")
    row = next(line for line in compiled.index.splitlines() if line.startswith("rule — "))
    assert "FastMCP — Four Components" in compiled.kernel
    assert "agentihooks-toolbelt" not in row.split()
    assert {"toolbelt.use-agentihooks", "toolbelt.cause"} <= set(row.split())
