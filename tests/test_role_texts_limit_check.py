"""The fresh session check that the role texts fit their limit and the master's numbered sections can be read."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.context import quarantine
from hooks.doctrine import budget
from scripts.doctrine import cli
from scripts.feature_checks import role_texts_limit
from scripts.instruction_register import operator_rules
from scripts.profiles import compiled
from scripts.profiles.sidecar import DoctrineError
from scripts.swarm import fresh_proof
from tests.test_bundle_rules_guard import loaded_bundle

SECTIONS = "## 1. Duties\n\n- Read the board first.\n\n## 2. Limits\n\n- Keep each cap as it is.\n"
SIDECAR = """version: 1
documents:
  master:
    path: role-sections.md
    roles: [master]
sections:
  master.1:
    document: master
    title: Duties
    level: request
    digest: Before board work, read the duties.
  master.2:
    document: master
    title: Limits
    level: request
    digest: Before a cap moves, read the limits.
"""


def _profile(bundle: Path, name: str, text: str) -> Path:
    folder = bundle / "profiles" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profile.yml").write_text(f"name: {name}\nextends: ['package:{name}']\notel:\n  agent_class: {name}\n")
    (folder / "CLAUDE.md").write_text(text)
    return folder


def with_numbered_master(root: Path) -> None:
    """Give the bundle a master profile that adds two numbered sections to those of the package."""
    master = _profile(root, "master", "# Master\n\n- Read `doctrine://master.1` first.\n")
    (master / "role-sections.md").write_text(SECTIONS)
    (master / "doctrine.yaml").write_text(SIDECAR)


def _passes() -> bool:
    return fresh_proof.CHECKS["role-texts-in-limit"]()


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "bundle"
    loaded_bundle(root)
    with_numbered_master(root)
    return root


@pytest.mark.feature("role-texts-in-limit")
def test_the_check_passes_while_every_role_fits_and_the_sections_answer(bundle: Path) -> None:
    assert _passes() is True


@pytest.mark.feature("role-texts-in-limit")
@pytest.mark.parametrize("role", ["master", "engineer", "cicd", "planner"])
def test_the_check_fails_once_one_role_is_over_the_limit(bundle: Path, role: str) -> None:
    _profile(bundle, role, "A short line.\n")
    assert _passes() is True
    _profile(bundle, role, "x" * budget.ROLE)
    assert _passes() is False


@pytest.mark.feature("role-texts-in-limit")
@pytest.mark.parametrize(("size", "passes"), [(budget.ROLE, True), (budget.ROLE + 1, False), (0, False)])
def test_the_check_holds_the_limit_itself(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, size: int, passes: bool
) -> None:
    monkeypatch.setattr(compiled, "build", lambda found, dirs: Mock(role="x" * size))
    assert _passes() is passes


@pytest.mark.feature("role-texts-in-limit")
def test_the_notice_of_a_held_correction_leaves_a_section_whole(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quarantine, "passages", lambda text: f"{text}\nA correction is held.\n")
    assert _passes() is True


@pytest.mark.feature("role-texts-in-limit")
def test_the_words_of_an_ended_rule_in_a_section_keep_the_check_passing(
    bundle: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended = operator_rules.Lapsed(("ended",), ("Keep each cap as it is.",))
    monkeypatch.setattr(operator_rules, "lapsed", lambda root: ended)
    assert _passes() is True


@pytest.mark.feature("role-texts-in-limit")
@pytest.mark.parametrize("name", ["role.master.1", "master.2"])
@pytest.mark.parametrize("answer", ["refused", "cut"])
def test_the_check_fails_once_a_section_of_the_master_is_refused_or_cut(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, name: str, answer: str
) -> None:
    read = cli._read

    def broken(home: Path, identifier: str, depth: int | None) -> str:
        if identifier == name and answer == "refused":
            raise DoctrineError(f"unknown doctrine id {identifier}")
        text = read(home, identifier, depth)
        return text[:-2] if identifier == name else text

    monkeypatch.setattr(cli, "_read", broken)
    assert _passes() is False


@pytest.mark.feature("role-texts-in-limit")
def test_the_check_fails_for_a_master_without_numbered_sections(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(role_texts_limit, "_numbered", lambda bundle, chain: {})
    assert _passes() is False


@pytest.mark.feature("role-texts-in-limit")
def test_the_check_names_the_sections_of_the_package_and_the_bundle(bundle: Path) -> None:
    from scripts.profiles import render

    found = role_texts_limit._numbered(bundle, render._chain("master"))
    assert {"role.master.1", "role.master.2", "role.master.3", "master.1", "master.2"} <= set(found)
    assert found["master.1"] == "## 1. Duties\n\n- Read the board first.\n\n"


@pytest.mark.feature("role-texts-in-limit")
def test_the_check_fails_without_a_linked_bundle() -> None:
    assert _passes() is False
