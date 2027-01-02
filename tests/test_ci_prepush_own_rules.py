"""The check before a push holds agentihooks alone to its own rules, whatever scripts another repository names."""

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.feature_checks import prepush_own_rules
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

RUFF = ["ruff check", "ruff format"]
OWN = {"FastMCP source contract": "fastmcp_lint", "test memory room": "ci_memory_room"}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    return tmp_path


def _steps(root: Path) -> dict[str, list[str]]:
    return dict(ci_prepush._lint_steps(root))


@pytest.mark.feature("mcp-server-lint")
@pytest.mark.parametrize("script", OWN.values())
@pytest.mark.parametrize(
    "project",
    [
        None,
        '[project]\nname = "antoncore"\n',
        '[tool.agentihooks]\nname = "agentihooks"\n',
        'project = "agentihooks"\n',
        "[project\n",
    ],
    ids=["no-project-file", "another-name", "no-project-table", "project-is-text", "broken-file"],
)
def test_another_repository_with_a_script_of_that_name_keeps_every_step_but_the_rules_of_agentihooks(
    root: Path, project: str | None, script: str
) -> None:
    if project is not None:
        (root / "pyproject.toml").write_text(project)
    before = _steps(root)
    assert list(before) == RUFF
    (root / f"scripts/{script}.py").write_text("print('one catalog file')\n")
    assert _steps(root) == before


@pytest.mark.feature("mcp-server-lint")
@pytest.mark.parametrize(("step", "script"), OWN.items())
def test_a_tree_of_agentihooks_is_held_to_its_own_rule_where_it_holds_the_script(
    root: Path, step: str, script: str
) -> None:
    (root / "pyproject.toml").write_text('[project]\nname = "agentihooks"\n')
    assert list(_steps(root)) == RUFF
    (root / f"scripts/{script}.py").touch()
    steps = _steps(root)
    assert list(steps) == [*RUFF, step]
    assert steps[step][1:] == ["-m", f"scripts.{script}", "--root", str(root)]


@pytest.mark.feature("mcp-server-lint")
def test_the_registered_check_fails_once_every_project_or_none_is_held_to_the_rules() -> None:
    check = fresh_proof.CHECKS["prepush-own-rules"]
    assert check is prepush_own_rules.own_only
    assert check()
    for own in (True, False):
        with patch.object(ci_prepush, "_is_agentihooks", return_value=own):
            assert not check()
