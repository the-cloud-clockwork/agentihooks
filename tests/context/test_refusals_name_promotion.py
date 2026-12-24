from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.context.version_guard import check_version_guard
from hooks.hook_manager import BlockAction

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


def _tag(tmp_path: Path) -> None:
    check_branch_guard({"tool_input": {"command": "git tag v1.2.3"}, "session_id": "refusal-text"})


def _version(tmp_path: Path) -> None:
    manifest = tmp_path / "pyproject.toml"
    manifest.write_text('[project]\nversion = "1.2.3"\n')
    edit = {"file_path": str(manifest), "old_string": "1.2.3", "new_string": "1.2.4"}
    check_version_guard({"tool_name": "Edit", "tool_input": edit, "cwd": ""})


@pytest.mark.feature("guard-refusals-name-promotion")
@pytest.mark.parametrize("refused", [_tag, _version])
def test_refusal_names_the_promotion(
    refused: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")
    with pytest.raises(BlockAction) as blocked:
        refused(tmp_path)
    text = str(blocked.value)
    assert "In agentihooks, CI tags and versions the release when it promotes dev to main." in text
    assert "release.yml" not in text
