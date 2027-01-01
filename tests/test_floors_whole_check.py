"""The fresh session check that a role starts with every floor of the bundle word for word."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from hooks.doctrine import budget, index
from scripts.doctrine.compile import MCP_POINTER
from scripts.feature_checks import floors_whole
from scripts.swarm import fresh_proof
from tests.test_bundle_rules_guard import loaded_bundle

SHARED = ".claude/CLAUDE.md"
PROTECTIONS = ".claude/rules/operator-protections.md"
FLOORS = {
    "shared/persona": (SHARED, "## Response Persona Baseline communication style (CRITICAL)", "Lead with the result."),
    "shared/precedence": (SHARED, "## Precedence", "Floors hold over every file."),
    "shared/source": (SHARED, "## Code Is the Source of Truth (HARD FLOOR)", "No live patch on any branch."),
    "shared/security": (SHARED, "## Security", "No secret in plain text."),
    "rule/operator-protections": (PROTECTIONS, "# Operator Protections (HARD RULE)", "Nobody runs at max."),
}


def with_whole_floors(root: Path, **kernel: dict[str, str]) -> None:
    """Add the floors to the bundle's own files and name each in its kernel; *kernel* replaces or adds entries."""
    entries: dict[str, Any] = {}
    for key, (name, heading, words) in FLOORS.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        held = path.read_text() if path.is_file() else ""
        if heading not in held.splitlines():
            path.write_text(f"{held.rstrip()}\n\n{heading}\n\n- {words}\n".lstrip())
        entries[key] = {"path": name, "heading": heading.lstrip("# ")}
    (root / "doctrine.yaml").write_text(yaml.safe_dump({"version": 1, "kernel": entries | kernel}))


def _passes() -> bool:
    return fresh_proof.CHECKS["floors-whole-in-start"]()


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    loaded_bundle(root)
    with_whole_floors(root)
    return root


@pytest.mark.feature("floors-whole-in-start")
def test_the_check_passes_while_every_floor_stands_whole(bundle: Path) -> None:
    assert _passes() is True


@pytest.mark.feature("floors-whole-in-start")
@pytest.mark.parametrize("floor", FLOORS)
def test_the_check_fails_once_one_word_of_a_floor_changes(bundle: Path, floor: str) -> None:
    _, heading, words = FLOORS[floor]
    whole = f"{heading}\n\n- {words}"
    with_whole_floors(bundle, **{floor: {"text": whole}})
    assert _passes() is True
    with_whole_floors(bundle, **{floor: {"text": whole.replace(words.split()[1], "other")}})
    assert _passes() is False


@pytest.mark.feature("floors-whole-in-start")
@pytest.mark.parametrize("entry", [{"text": "long " * 2_500}, {"text": "## Security\n\n- No secret in plain text."}])
def test_the_check_fails_over_the_limit_or_with_a_floor_told_twice(bundle: Path, entry: dict[str, str]) -> None:
    with_whole_floors(bundle, **{"shared/short": {"text": "A short entry."}})
    assert _passes() is True
    with_whole_floors(bundle, **{"shared/short": entry})
    assert _passes() is False


@pytest.mark.feature("floors-whole-in-start")
@pytest.mark.parametrize(
    ("kernel", "named", "passes"),
    [(0, 0, True), (budget.KERNEL, 0, False), (0, index.LIMIT, False)],
)
def test_the_check_holds_both_limits_itself(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, kernel: int, named: int, passes: bool
) -> None:
    start = floors_whole._start(bundle)
    grown = start.replace("## Security\n", f"{'x' * kernel}\n\n## Security\n", 1)
    grown = grown.replace(f"\n\n{MCP_POINTER}", f"{'x' * named}\n\n{MCP_POINTER}", 1)
    monkeypatch.setattr(floors_whole, "_start", lambda bundle: grown)
    assert _passes() is passes


@pytest.mark.feature("floors-whole-in-start")
def test_the_check_fails_once_a_floor_has_no_source(bundle: Path) -> None:
    with_whole_floors(bundle, **{"shared/security": {"text": "## Security\n\n- No secret in plain text."}})
    assert _passes() is True
    shared = bundle / SHARED
    shared.write_text(shared.read_text().replace("## Security\n", "## Secrets\n"))
    assert _passes() is False


@pytest.mark.feature("floors-whole-in-start")
@pytest.mark.parametrize(("switch", "passes"), [("on", True), ("off", False)])
def test_the_check_fails_on_a_role_that_starts_without_the_compiled_layout(
    bundle: Path, switch: str, passes: bool
) -> None:
    profile = bundle / "profiles" / "engineer" / "profile.yml"
    profile.parent.mkdir(parents=True)
    profile.write_text(f"name: engineer\nextends: ['package:engineer']\ndisclosure: {switch}\n")
    assert _passes() is passes


@pytest.mark.feature("floors-whole-in-start")
def test_the_check_fails_without_a_linked_bundle() -> None:
    assert _passes() is False
