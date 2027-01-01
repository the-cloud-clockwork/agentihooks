import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from scripts.targets import homes


@pytest.mark.parametrize(
    ("variable", "resolve", "folder"),
    [("CODEX_HOME", homes.codex_home, ".codex"), ("COPILOT_HOME", homes.copilot_home, ".copilot")],
)
def test_a_target_home_is_the_first_entry_of_its_variable_or_the_folder_below_the_home(
    monkeypatch: pytest.MonkeyPatch, variable: str, resolve: Callable[[], Path], folder: str
) -> None:
    assert resolve() == Path.home() / folder
    monkeypatch.setenv(variable, " /first , /second")
    assert resolve() == Path("/first")


def test_the_shared_skills_folder_and_the_copilot_settings_follow_the_home_and_the_running_installer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    installer = ModuleType("install")
    setattr(installer, "AGENTIHOOKS_STATE_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "install", installer)
    assert homes.agents_skills_home() == Path.home() / ".agents" / "skills"
    assert homes.install_module() is installer
    assert homes.copilot_env_file() == tmp_path / "copilot.env"
