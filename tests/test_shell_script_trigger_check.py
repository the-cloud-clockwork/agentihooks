"""The fresh session check of a script behind a shell answers no once the matcher reads only the shell."""

from pathlib import Path

import pytest

from hooks.context import tool_matcher
from scripts.feature_checks import shell_script_trigger
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shell_script_trigger.write_home(tmp_path / "home")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))


@pytest.mark.feature("tool-matcher-script-behind-shell")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["shell-script-trigger"] is shell_script_trigger.named
    assert shell_script_trigger.named() is True


@pytest.mark.feature("tool-matcher-script-behind-shell")
@pytest.mark.usefixtures("home")
def test_the_check_fails_once_the_matcher_reads_only_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    assert shell_script_trigger.played() is True
    monkeypatch.setattr(tool_matcher, "_SCRIPT_SHELLS", frozenset())
    assert shell_script_trigger.played() is False


@pytest.mark.feature("tool-matcher-script-behind-shell")
@pytest.mark.usefixtures("home")
def test_the_check_fails_once_every_script_names_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_matcher, "command_heads", lambda command: frozenset({"argocd_app.sh"}))
    assert shell_script_trigger.played() is False
