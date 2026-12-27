"""Shared command stripping keeps the rest of a heredoc delimiter line for the guards."""

from collections.abc import Callable

import pytest

from hooks.context import _strip, credential_guard
from hooks.context._strip import strip_non_command_content
from hooks.context.branch_guard import check_branch_guard
from hooks.context.prod_lockdown import check_prod_lockdown
from hooks.hook_manager import BlockAction
from scripts.feature_checks import escaped_backtick_push
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.usefixtures("outside_a_guarded_repository")

OPENERS = ["<<EOF", "<<'EOF'", "<<-EOF"]
TERMINATED = ["\nbody line\nEOF", "\n\tbody line\n\tEOF"]
BODIES = [*TERMINATED, "\nbody line"]


def _payload(command: str) -> dict:
    return {"tool_input": {"command": command}, "session_id": "test-heredoc-delimiter-line"}


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
@pytest.mark.parametrize("body", TERMINATED)
@pytest.mark.parametrize("opener", OPENERS)
def test_stripping_keeps_the_delimiter_line_and_drops_the_body(opener: str, body: str) -> None:
    assert strip_non_command_content(f"cat {opener} > out.txt && git status{body}") == "cat  > out.txt && git status"


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
def test_stripping_blanks_a_shift_inside_arithmetic() -> None:
    assert strip_non_command_content("echo $(( 1 << x ))\nx") == "echo $(( 1    x ))\nx"


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("opener", OPENERS)
def test_branch_guard_refuses_a_push_to_main_after_the_delimiter(opener: str, body: str) -> None:
    with pytest.raises(BlockAction):
        check_branch_guard(_payload(f"cat {opener} > out.txt && git push origin main{body}"))


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("opener", OPENERS)
def test_prod_lockdown_refuses_a_release_run_after_the_delimiter(opener: str, body: str) -> None:
    with pytest.raises(BlockAction):
        check_prod_lockdown(_payload(f"cat {opener} > out.txt && gh workflow run release.yml{body}"))


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
@pytest.mark.parametrize(
    "command",
    [
        "cat <<-EOF > out.txt\n\tbody line\n\tEOF\ngit push origin main",
        "echo $((1 << 2))\ngit push origin main",
        "echo $((1<<git))\ngit push origin main\ngit status",
        "echo $((1 << x))\ngit push origin main\nx",
        "echo $(( 1 << x ))\ngit push origin main\nx",
        "echo $((1 << x; 2))\ngit push origin main\nx",
        "echo $((\n1 << x\n))\ngit push origin main\nx",
        "cat <<EOF > out.txt\ngit push origin main",
    ],
)
def test_branch_guard_refuses_a_push_on_a_line_after_an_opener(command: str) -> None:
    with pytest.raises(BlockAction):
        check_branch_guard(_payload(command))


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
@pytest.mark.parametrize("opener", OPENERS)
@pytest.mark.parametrize(
    ("guard", "operation"),
    [(check_branch_guard, "git push origin main"), (check_prod_lockdown, "gh workflow run release.yml")],
)
def test_a_guarded_command_inside_the_body_stays_data(
    guard: Callable[[dict], None], operation: str, opener: str
) -> None:
    guard(_payload(f"cat {opener} > notes.md\n{operation}\nEOF"))


@pytest.mark.feature("guard-stripping-keeps-heredoc-delimiter-line")
def test_a_body_closed_with_its_command_substitution_stays_data() -> None:
    check_branch_guard(_payload("notes=$(cat <<EOF\ngit push origin main\nEOF)"))


SHIFTS_OUTSIDE_DOUBLE_PARENTHESES = [
    "echo $(( (1 + (2 << 3)) ))\ngit push origin main\n3",
    "(( x = (1 + (y << n)) ))\ngit push origin main\nn",
    "echo $[ 1 << END ]\ngit push origin main\nEND",
    "a[1<<WORD]=x\ngit push origin main\nWORD",
    "echo ${v:1<<N}\ngit push origin main\nN",
]


@pytest.mark.feature("guard-stripping-reads-heredocs-from-the-bash-parse")
@pytest.mark.parametrize("command", SHIFTS_OUTSIDE_DOUBLE_PARENTHESES)
def test_stripping_keeps_the_line_after_any_arithmetic_shift(command: str) -> None:
    assert "\ngit push origin main\n" in strip_non_command_content(command)


@pytest.mark.feature("guard-stripping-reads-heredocs-from-the-bash-parse")
@pytest.mark.parametrize("command", SHIFTS_OUTSIDE_DOUBLE_PARENTHESES)
def test_branch_guard_refuses_a_push_after_any_arithmetic_shift(command: str) -> None:
    with pytest.raises(BlockAction, match="directly to main"):
        check_branch_guard(_payload(command))


@pytest.mark.feature("guard-stripping-reads-heredocs-from-the-bash-parse")
@pytest.mark.parametrize(
    ("command", "stripped"),
    [
        (
            "echo «déjà» && cat <<EOF > notes.md\nnaïve — body\nEOF\ngit status ✓",
            "echo «déjà» && cat  > notes.md\ngit status ✓",
        ),
        ("cat <<EOF > empty.txt\nEOF\ngit status", "cat  > empty.txt\ngit status"),
        (
            "cat <<A > a.txt\nalpha\nA\ngit status\ncat <<'B' > b.txt\nbeta\nB",
            "cat  > a.txt\ngit status\ncat  > b.txt",
        ),
        (
            "cat <<OUTER > notes.md\n$(cat <<INNER\ninner\nINNER\n)\nOUTER\ngit status",
            "cat  > notes.md\ncat \n\ngit status",
        ),
        ("cat <<EOF > notes.md\n\ud800\nEOF\ngit status", "cat  > notes.md\ngit status"),
        ("cat <<EOF > out.txt\n${HOME}/notes\nEOF\ngit status", "cat  > out.txt\ngit status"),
        ("cat <<XEOFX > out.txt\nbody\nXEOFX\ngit status", "cat  > out.txt\ngit status"),
        ("cat <<EOF > notes.md\nbody\nEOF\necho \ud800", "cat  > notes.md\necho \ud800"),
    ],
)
def test_stripping_keeps_exact_text_around_heredocs(command: str, stripped: str) -> None:
    assert strip_non_command_content(command) == stripped


@pytest.mark.feature("guard-stripping-reads-heredocs-from-the-bash-parse")
@pytest.mark.parametrize(
    "command",
    [
        "cat <<EOF > out.txt\n${HOME}/notes\ngit push origin main\n",
        "cat <<EOF > out.txt\n$(date)x\ngit push origin main\n",
        "cat <<A <<B\ngit push origin main\nA\nb\nB",
        'cat <<"EOF" | bash\ngit push origin main\nEOF',
        "\n\tEOF<<'EOF'cat\n\nGUARDED<<X\nEOF<<-EOF<<X]${ ",
        "#]1<<2\né<<-EOF\n$(done#GUARDED\n<<EOF(($(X",
        "\tEOF<<-EOF\tEOF\nGUARDED\n\tEOFX$((<<X<<'EOF'\"1<<2|",
    ],
)
def test_stripping_keeps_a_heredoc_the_parse_cannot_close(command: str) -> None:
    assert strip_non_command_content(command) == command


UNQUOTED_BODY_PUSHES = [
    "cat <<EOF > notes.md\n$(git push origin main)\nEOF",
    "cat <<-EOF > notes.md\n\t$(git push origin main)\n\tEOF",
    "cat <<EOF > notes.md\nsee `git push origin main` here\nEOF",
]


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize(
    ("command", "stripped"),
    [
        *(
            (f"{push}\ngit status", "cat  > notes.md\ngit push origin main\ngit status")
            for push in UNQUOTED_BODY_PUSHES
        ),
        (
            "cat <<EOF > notes.md\n$(date) and $(git push origin main)\nEOF\ngit status",
            "cat  > notes.md\ndate\ngit push origin main\ngit status",
        ),
        (
            "cat <<OUTER > notes.md\n$(cat <<INNER\n$(git push origin main)\nINNER\n)\nOUTER\ngit status",
            "cat  > notes.md\ncat \ngit push origin main\n\ngit status",
        ),
    ],
)
def test_stripping_keeps_the_substitutions_of_an_unquoted_body(command: str, stripped: str) -> None:
    assert strip_non_command_content(command) == stripped


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
def test_stripping_keeps_a_lone_surrogate_inside_an_unquoted_body_substitution() -> None:
    stripped = strip_non_command_content("cat <<EOF > notes.md\n$(echo \ud800)\nEOF\ngit status")
    assert stripped.encode("utf-8", "surrogatepass") == b"cat  > notes.md\necho \xed\xa0\x80\ngit status"


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize(
    "command",
    [
        "cat <<'EOF' > notes.md\n$(git push origin main)\nEOF\ngit status",
        "cat <<EOF > notes.md\nsee \\`git push origin main\\` here\nEOF\ngit status",
        "cat <<EOF > notes.md\nsee \\$(git push origin main) here\nEOF\ngit status",
        "cat <<EOF > notes.md\ndiff <(git push origin main) here\nEOF\ngit status",
    ],
)
def test_stripping_drops_a_quoted_body_and_body_text_bash_never_runs(command: str) -> None:
    assert strip_non_command_content(command) == "cat  > notes.md\ngit status"


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize("command", UNQUOTED_BODY_PUSHES)
def test_branch_guard_refuses_a_push_to_main_in_an_unquoted_body_substitution(command: str) -> None:
    with pytest.raises(BlockAction, match="directly to main"):
        check_branch_guard(_payload(command))


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
def test_branch_guard_lets_a_push_substitution_in_a_quoted_body_pass() -> None:
    check_branch_guard(_payload("cat <<'EOF' > notes.md\n$(git push origin main)\nEOF"))


NESTED_BACKTICK_PUSHES = [
    ("`echo \\`git push origin main\\``", "echo `git push origin main`"),
    ("`echo \\`echo \\\\\\`git push origin main\\\\\\`\\``", "echo `echo \\`git push origin main\\``"),
    ("`echo \\$(git push origin main)`", "echo $(git push origin main)"),
]


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize(("body", "line"), NESTED_BACKTICK_PUSHES, ids=["one-level", "two-levels", "dollar"])
def test_stripping_keeps_a_push_nested_behind_an_escaped_backtick(body: str, line: str) -> None:
    command = f"cat <<EOF > notes.md\nsee {body} here\nEOF\ngit status"
    assert strip_non_command_content(command) == f"cat  > notes.md\n{line}\ngit status"


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize(
    "body", [body for body, _ in NESTED_BACKTICK_PUSHES], ids=["one-level", "two-levels", "dollar"]
)
def test_branch_guard_refuses_a_push_to_main_nested_behind_an_escaped_backtick(body: str) -> None:
    with pytest.raises(BlockAction, match="directly to main"):
        check_branch_guard(_payload(f"cat <<EOF > notes.md\n{body}\nEOF"))


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
@pytest.mark.parametrize(
    "command",
    [
        "cat <<EOF > notes.md\n`echo \\`git status\\``\nEOF",
        "cat <<'EOF' > notes.md\n`echo \\`git push origin main\\``\nEOF",
    ],
    ids=["unguarded", "quoted-body"],
)
def test_branch_guard_lets_an_escaped_backtick_that_runs_no_push_pass(command: str) -> None:
    check_branch_guard(_payload(command))


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
def test_the_registered_escaped_backtick_check_passes_on_the_guard() -> None:
    assert fresh_proof.CHECKS["escaped-backtick-push"] is escaped_backtick_push.read_as_the_shell_does
    assert escaped_backtick_push.read_as_the_shell_does() is True


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
def test_the_escaped_backtick_check_fails_once_the_escape_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credential_guard, "is_escaped", lambda text, index: False)
    assert escaped_backtick_push.read_as_the_shell_does() is False


@pytest.mark.feature("guard-stripping-keeps-unquoted-heredoc-substitutions")
def test_the_escaped_backtick_check_fails_once_body_text_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_strip, "strip_non_command_content", lambda command: command)
    assert escaped_backtick_push.read_as_the_shell_does() is False
