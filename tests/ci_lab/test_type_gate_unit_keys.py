"""The lab keys its type gate unit on the files the type gate reads, declared in the real input key registry.

Two pull request heads on one base share the unit key, and with it the stored verdict, unless one changes a declared
file. The checker's own baseline file and its stubs folder are declared though the tree holds neither: a head that adds
one changes what the checker counts.
"""

import json
from pathlib import Path

import pytest

from scripts import ci_wiring
from scripts.ci_lab import scheduler, static_gates
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_scheduler import ACTOR, LOCK, _commit, _git, _no_tests, _unknown

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REGISTRY = ".github/input-keys.json"
GATE = "type-gate/hold-the-strict-type-checker-s-errors-per-file-to-the-base-baseline"
CHECKED = (
    "hooks/a.py",
    "scripts/a.py",
    "profiles/a.py",
    "tests/test_a.py",
    "tests/TYPE_BASELINE.json",
    "tests/type-baseline/scripts/a.py.json",
    "pyproject.toml",
    LOCK,
    ".basedpyright/baseline.json",
    "typings/yaml.pyi",
)


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "origin"
    _git(tmp_path, "init", "-q", "-b", "dev", str(repo))
    workflows = {f".github/workflows/{path.name}": path.read_text() for path in WORKFLOWS.iterdir() if path.is_file()}
    files = {name: "old\n" for name in CHECKED if not name.startswith((".basedpyright", "typings"))}
    registry = {REGISTRY: (ROOT / REGISTRY).read_text()}
    return repo, _commit(repo, {**workflows, **registry, **files, "docs/a.md": "old\n"})


def _expander(tmp_path: Path) -> scheduler.MirrorExpander:
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    return scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, _no_tests, _unknown)


def _head(repo: Path, base: str, changed: str) -> str:
    _git(repo, "checkout", "-q", "--detach", base)
    return _commit(repo, {changed: "new\n"})


def _type_gate_key(expander: scheduler.MirrorExpander, repo: Path, base: str, head: str) -> str:
    plan = expander.expand(GradeRequest(f"file://{repo}", head, base, Priority.PULL_REQUEST, ACTOR, False))
    [key] = [unit.key for unit in plan.gates["type-gate"] if unit.members == (GATE,)]
    return key


@pytest.mark.feature("lab-type-gate-input-keys")
def test_heads_on_one_base_share_the_type_gate_key_until_a_checked_file_changes(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    origin, base = repo
    expander = _expander(tmp_path)
    keys = {
        name: _type_gate_key(expander, origin, base, _head(origin, base, name))
        for name in ("docs/a.md", "docs/b.md", *CHECKED)
    }
    assert keys["docs/a.md"] == keys["docs/b.md"]
    assert len({keys[name] for name in CHECKED} | {keys["docs/a.md"]}) == len(CHECKED) + 1


@pytest.mark.feature("lab-type-gate-input-keys")
def test_the_registry_entry_names_the_type_gate_step_of_the_real_workflow() -> None:
    registry = json.loads((ROOT / REGISTRY).read_text())
    gates = static_gates.discover((WORKFLOWS / "test.yml").read_text(), registry, ci_wiring.load(ROOT))
    [gate] = [found for found in gates if found.name == GATE]
    assert gate.paths == tuple(registry[GATE]["paths"])
    assert gate.base_paths == ("hooks", "scripts", "tests")
