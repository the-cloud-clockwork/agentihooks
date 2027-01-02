from pathlib import Path

import pytest

from hooks.context.credential_guard import decide

pytestmark = pytest.mark.unit

REFUSED = (
    'folder=/srv/project; for entry in "$folder"/*; do head -c 1 "$entry"; tail -c 1 "$entry"; done',
    'head -c 1 "$folder"/*',
    "cat /proc/self/environ",
)
LITERAL = "head -c 1 /srv/project/output.log; tail -c 1 /srv/project/output.log"
GUIDANCE = "For ordinary file reads, spell out a literal path, for example: head -c 1 /srv/project/output.log"


def asked(command: str, cwd: Path) -> str | None:
    return decide({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)})


@pytest.mark.parametrize("command", REFUSED)
@pytest.mark.feature("credential-guard-literal-path")
def test_unknown_paths_and_process_environment_reads_stay_refused(command: str, tmp_path: Path) -> None:
    reason = asked(command, tmp_path)
    assert reason is not None
    assert reason.splitlines()[0] == "BLOCKED: reading a process environment file under /proc."


@pytest.mark.feature("credential-guard-literal-path")
def test_ordinary_literal_paths_pass(tmp_path: Path) -> None:
    assert asked(LITERAL, tmp_path) is None


@pytest.mark.feature("credential-guard-literal-path")
def test_the_command_is_classified_without_looking_up_the_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    command = 'head -c 1 "$folder"/*'
    monkeypatch.setenv("folder", str(tmp_path))
    first = asked(command, tmp_path)
    monkeypatch.setenv("folder", "/proc/self")
    assert first is not None
    assert asked(command, tmp_path) == first
    assert str(tmp_path) not in first
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("command", REFUSED)
@pytest.mark.feature("credential-guard-literal-path")
def test_refusal_names_a_literal_spelling_that_passes(command: str, tmp_path: Path) -> None:
    reason = asked(command, tmp_path)
    assert reason is not None
    assert GUIDANCE in reason.splitlines()
    assert asked(GUIDANCE.split(": ", 1)[1], tmp_path) is None
