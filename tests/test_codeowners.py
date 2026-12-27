import re
from pathlib import Path

import pytest

from tests.count_floor import code_owners, owner_rules, owners_of

ROOT = Path(__file__).resolve().parents[1]
GATE_ROOTS = [".github", "scripts/gates", "scripts/ci_mutation", "mutation-clearances"]
GATE_FILES = [
    "mutation-cleared.txt",
    "tests/test_codeowners.py",
    "tests/test_rulesets.py",
    "tests/test_ci_gate_workflow.py",
    "tests/test_count_floor.py",
    "tests/test_shard_check.py",
    "deploy/helm/agentihooks-swarm/charts/nats-2.15.4.tgz",
    "deploy/helm/agentihooks-swarm-deps.sha256",
]
SCRIPTS_THAT_DECIDE_OR_PUBLISH_A_RELEASE = ["scripts/ci_release.sh"]
PLANNED_GATE_FILES = [
    "delivery.yaml",
    ".semgrep/agentihooks-rules.yml",
    "scripts/gate_size.py",
    "scripts/check_wiring.py",
    "tests/registry/MODULES.json",
    "tests/LOCKED_MANIFEST.json",
    "tests/COVERAGE_BASELINE.json",
    "tests/SIZE_ALLOWLIST.json",
]
OWNER = re.compile(r"@[\w-]+(/[\w.-]+)?")


def _rules():
    rules = []
    for line in (ROOT / ".github" / "CODEOWNERS").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            pattern, *owners = line.split()
            rules.append((pattern, owners))
    return rules


def _owners(path: str) -> list[str]:
    return code_owners(ROOT, path)


def _workflow_modules() -> list[str]:
    modules: set[str] = set()
    for workflow in (ROOT / ".github").rglob("*.yml"):
        modules |= set(re.findall(r"(?<!\S)-m\s+((?:scripts|tests)(?:\.\w+)+)", workflow.read_text()))
    paths = []
    for module in sorted(modules):
        base = ROOT.joinpath(*module.split("."))
        files = [base / "__init__.py", base / "__main__.py"] if base.is_dir() else [base.with_suffix(".py")]
        for path in files:
            assert path.is_file(), module
            paths.append(path.relative_to(ROOT).as_posix())
    return paths


def test_workflows_run_gate_modules() -> None:
    assert {
        "scripts/ci_wiring.py",
        "tests/leaks.py",
        "scripts/ci_lab/__init__.py",
        "scripts/ci_lab/__main__.py",
        "scripts/ci_test_plan.py",
        "scripts/ci_mutation/regrade.py",
        "scripts/ci_lab_smoke.py",
        "tests/tick_scale/gate.py",
        "tests/chaos/gate.py",
    } <= set(_workflow_modules())


def test_every_rule_is_anchored_and_names_a_user_or_team():
    for pattern, owners in _rules():
        assert pattern.startswith("/"), pattern
        assert "**" not in pattern and "?" not in pattern, pattern
        assert pattern.endswith("/") or not (ROOT / pattern.lstrip("/")).is_dir(), pattern
        assert owners and all(OWNER.fullmatch(owner) for owner in owners), (pattern, owners)


@pytest.mark.parametrize("root", GATE_ROOTS)
def test_every_file_under_a_gate_root_has_a_code_owner(root: str) -> None:
    files = [p.relative_to(ROOT).as_posix() for p in (ROOT / root).rglob("*") if p.is_file()]
    assert files
    rules = owner_rules(ROOT)
    assert [path for path in files if not owners_of(rules, path)] == []


@pytest.mark.parametrize("path", GATE_FILES + SCRIPTS_THAT_DECIDE_OR_PUBLISH_A_RELEASE + _workflow_modules())
def test_gate_path_has_a_code_owner(path):
    assert (ROOT / path).is_file(), path
    assert _owners(path), f"{path} has no code owner in .github/CODEOWNERS"


@pytest.mark.parametrize("path", PLANNED_GATE_FILES)
def test_planned_gate_path_has_a_code_owner(path):
    assert _owners(path), f"{path} has no code owner in .github/CODEOWNERS"


@pytest.mark.parametrize("path", ["hooks/hook_manager.py", "scripts/gatesx.py", "tests/registry.py"])
def test_unlisted_path_has_no_owner(path):
    assert _owners(path) == []
