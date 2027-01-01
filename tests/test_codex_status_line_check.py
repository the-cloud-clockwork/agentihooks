"""The fresh session check of the Codex status line reads the config of the running session and refuses another list."""

import json
from pathlib import Path

import pytest

from scripts.feature_checks import codex_status_line
from scripts.swarm import fresh_proof
from scripts.swarm.lab_start_check import CannotTell
from tests.codex_status_line import ORDERED, in_codex

pytestmark = pytest.mark.unit
WRONG = [ORDERED[1:], [ORDERED[1], ORDERED[0], *ORDERED[2:]], [*ORDERED, "model"]]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return in_codex(monkeypatch, tmp_path / "codex")


@pytest.mark.feature("codex-status-line-mandatory")
def test_the_registered_check_passes_on_the_ordered_list(config: Path) -> None:
    assert config.is_file()
    assert fresh_proof.CHECKS["codex-shows-his-status-line"]() is True


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize("found", WRONG, ids=["short", "swapped", "longer"])
def test_the_check_fails_on_another_list(config: Path, found: list[str]) -> None:
    config.write_text(f"[tui]\nstatus_line = {json.dumps(found)}\n")
    assert fresh_proof.CHECKS["codex-shows-his-status-line"]() is False


@pytest.mark.feature("codex-status-line-mandatory")
@pytest.mark.parametrize("text", [None, "", "tui = 1\n"])
def test_the_check_fails_with_no_list_at_all(config: Path, text: str | None) -> None:
    config.unlink() if text is None else config.write_text(text)
    assert fresh_proof.CHECKS["codex-shows-his-status-line"]() is False


@pytest.mark.feature("codex-status-line-mandatory")
def test_a_session_of_another_harness_cannot_tell(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    with pytest.raises(CannotTell, match="does not run in Codex"):
        fresh_proof.CHECKS["codex-shows-his-status-line"]()


@pytest.mark.feature("codex-status-line-mandatory")
def test_the_command_names_the_list_of_each_config(
    config: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other, gone = tmp_path / "other.toml", tmp_path / "gone.toml"
    other.write_text('[tui]\nstatus_line = ["model"]\n')
    assert codex_status_line.main([]) == 0
    assert codex_status_line.main([str(config), str(other), str(gone)]) == 1
    right = f"right {config}: {', '.join(ORDERED)}"
    assert capsys.readouterr().out.splitlines() == [
        right,
        right,
        f"WRONG {other}: model",
        f"WRONG {gone}: no such file",
    ]
