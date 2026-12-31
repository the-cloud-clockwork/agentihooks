"""Setting shell comments apart takes time that follows the length of the command."""

import re

import pytest

from scripts import shell_text
from scripts.feature_checks import shell_comments_growth
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("shape", shell_comments_growth.LONG_COMMANDS)
@pytest.mark.feature("shell-comments-read-once")
def test_a_command_four_times_as_long_takes_no_eight_times_the_time(shape: str) -> None:
    assert shell_comments_growth.growth(shape) < shell_comments_growth.LIMIT


@pytest.mark.parametrize(
    ("command", "apart"),
    [
        ("echo a \\\n\\\n# it's a note\nls", "echo a \n# its a note\nls"),
        ("echo a \\\n\\\nb#c; ls", "echo a \\\n\\\nb#c; ls"),
        ("echo a\\\n#b; ls", "echo a\\\n#b; ls"),
        ("\\\n\\\n# note \\\nls", "\n# note \nls"),
        ("echo \\\n'a # b'", "echo \\\n'a # b'"),
    ],
)
@pytest.mark.feature("shell-comments-read-once")
def test_a_run_of_line_breaks_keeps_its_reading(command: str, apart: str) -> None:
    assert shell_text.comments_apart(command) == apart


@pytest.mark.feature("shell-comments-read-once")
def test_the_registered_check_passes_on_the_reader() -> None:
    assert fresh_proof.CHECKS["shell-comments-read-once"] is shell_comments_growth.read_once
    assert shell_comments_growth.read_once() is True


@pytest.mark.feature("shell-comments-read-once")
def test_the_check_fails_once_a_run_is_read_again_from_each_break(monkeypatch: pytest.MonkeyPatch) -> None:
    again = re.compile(r"(?:\\\n)*#")
    monkeypatch.setattr(shell_text, "comments_apart", lambda command: again.sub("", command))
    assert shell_comments_growth.read_once() is False
