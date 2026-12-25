"""The hidden command reader adds what a command hides to what the shared parser finds, and adds nothing it cannot
read."""

import time

import pytest

from hooks.context.hidden_commands import revealed
from hooks.context.shell_commands import located

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("command", ["ls -l", 'eval "echo \'"', "ls | xargs", "cat run.sh | bash"])
@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_command_that_hides_nothing_readable_keeps_its_plain_reading(command: str) -> None:
    assert revealed(command) == located(command)


@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_command_the_parser_cannot_read_still_raises() -> None:
    with pytest.raises(ValueError, match="No closing quotation"):
        revealed('echo "')


@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_hidden_command_keeps_the_folder_it_runs_in() -> None:
    assert (["pytest", "-q"], ["/w"]) in revealed("cd /w && eval pytest -q")


@pytest.mark.parametrize(
    ("command", "hidden"),
    [
        ("printf '%s;' pytest ruff | sh", [["pytest"], ["ruff"]]),
        ("printf 'pytest -q' ignored | sh", [["pytest", "-q"]]),
        ("printf '%s %s' ruff | sh", [["ruff"]]),
        ("echo ruff | bash -o pipefail", [["ruff"]]),
        ("echo ruff | bash -s one", [["ruff"]]),
        ("echo ruff | tee notes.txt | cat | bash", [["ruff"]]),
        ("coverage run --source hooks -m app x", [["python", "-m", "app", "x"]]),
        ("coverage run app.py -m x", [["python", "app.py", "-m", "x"]]),
        ('V=/w; R=$V/ruff; "$R" check', [["/w/ruff", "check"]]),
        ("ruff \\\n  check", [["ruff", "check"]]),
    ],
)
@pytest.mark.feature("local-test-guard-hidden-forms")
def test_the_hidden_commands_are_read(command: str, hidden: list[list[str]]) -> None:
    found = [tokens for tokens, _ in revealed(command)]
    assert [tokens for tokens in hidden if tokens not in found] == []


@pytest.mark.wall_clock
@pytest.mark.feature("local-test-guard-hidden-forms")
@pytest.mark.wall_clock
def test_a_long_run_of_digits_before_a_redirect_reads_fast() -> None:
    command = f"echo {'1' * 20000} 2>&1 | eval pytest -q"
    start = time.perf_counter()
    found = [tokens for tokens, _ in revealed(command)]
    assert time.perf_counter() - start < 1
    assert ["pytest", "-q"] in found


@pytest.mark.parametrize(
    "command",
    [
        "echo pytest | bash run.sh",
        "echo pytest; bash",
        "echo pytest | cat notes.txt | bash",
        "echo 'R=pytest;'; $R --version",
        "# R=pytest\n$R --version",
        'C="echo \'a; pytest\'"; bash -c "$C"',
        "R=pytest; R=$(which ruff); $R check",
        "R=pytest ruff check; $R -q",
        "# R=ruff \\\necho pytest",
    ],
)
@pytest.mark.feature("local-test-guard-hidden-forms")
def test_a_text_that_is_not_run_reveals_no_command(command: str) -> None:
    assert [tokens for tokens, _ in revealed(command) if tokens[0] == "pytest"] == []
