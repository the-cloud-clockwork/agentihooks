"""The check before a push holds agentihooks alone to its FastMCP rules, whatever scripts another repository names."""

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.feature_checks import prepush_own_fastmcp
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

STEP = "FastMCP source contract"
OWN = '[project]\nname = "agentihooks"\n'


def _steps(root: Path, project: str | None) -> dict[str, list[str]]:
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts/ci_memory_room.py").touch()
    if project is not None:
        (root / "pyproject.toml").write_text(project)
    return dict(ci_prepush._lint_steps(root))


@pytest.mark.feature("mcp-server-lint")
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
def test_another_repository_with_a_script_of_that_name_keeps_every_step_but_the_fastmcp_rules(
    tmp_path: Path, project: str | None
) -> None:
    before = _steps(tmp_path, project)
    (tmp_path / "scripts/fastmcp_lint.py").write_text("print('one catalog file')\n")
    assert _steps(tmp_path, project) == before
    assert list(before) == ["ruff check", "ruff format", "test memory room"]


@pytest.mark.feature("mcp-server-lint")
def test_a_tree_of_agentihooks_is_held_to_its_fastmcp_rules_where_it_holds_them(tmp_path: Path) -> None:
    assert STEP not in _steps(tmp_path, OWN)
    (tmp_path / "scripts/fastmcp_lint.py").touch()
    steps = _steps(tmp_path, OWN)
    assert list(steps) == ["ruff check", "ruff format", STEP, "test memory room"]
    assert steps[STEP][1:] == ["-m", "scripts.fastmcp_lint", "--root", str(tmp_path)]


@pytest.mark.feature("mcp-server-lint")
def test_the_registered_check_fails_once_every_project_or_none_is_held_to_the_rules() -> None:
    check = fresh_proof.CHECKS["prepush-own-fastmcp"]
    assert check is prepush_own_fastmcp.own_only
    assert check()
    for own in (True, False):
        with patch.object(ci_prepush, "_is_agentihooks", return_value=own):
            assert not check()
