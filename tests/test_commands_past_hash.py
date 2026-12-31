"""Every reader of a shell command reads what stands behind a hash sign, as the shell runs it."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.context import context_recycle, tool_matcher
from scripts import gh_audit
from scripts.feature_checks import glued_hash_commands
from scripts.gates import identity, one_push
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_hook
from scripts.swarm_v2 import worker_health

pytestmark = pytest.mark.unit

ME, OTHER, SLUG = "engineer@1-1", "engineer@1-2", "demo"
SWARM_ENV = {"AGENTIHOOKS_SWARM": SLUG, "AGENTIHOOKS_AGENT_NAME": ME}
AS_OTHER = f"agentihooks ledger --slug {SLUG} --as {OTHER} say hi"


@pytest.fixture(autouse=True)
def no_names_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda *args, **kwargs: None)


@pytest.fixture
def over_the_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str], str | None]:
    monkeypatch.setattr(context_recycle, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", 600)
    monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(context_recycle, "used_tokens", lambda session_id: 700_000)
    monkeypatch.setattr(context_recycle, "codex_context", lambda session_id: None)

    def gate(command: str) -> str | None:
        return context_recycle.gate("Bash", {"command": command}, "s1", {"AGENTIHOOKS_AGENT_NAME": "my-swarm-eng-4"})

    return gate


def pinned(command: str) -> bool:
    from scripts.gates.base import Call, Who

    call = Call(tool="Bash", tool_input={"command": command})
    decision: Any = identity.PinnedIdentity().decide(call, Who.from_env(SWARM_ENV), None)
    return not decision.allowed


@pytest.mark.parametrize("command", ["cat a#b; rm -r build", "cat a#; rm -r build", "cat a # it's; rm -r build"])
@pytest.mark.feature("command-readers-past-hash")
def test_past_the_context_limit_a_command_behind_the_sign_is_refused(
    over_the_limit: Callable[[str], str | None], command: str
) -> None:
    assert "BLOCKED" in (over_the_limit(command) or "")


@pytest.mark.parametrize("command", ["cat a#b", "cat a # it's only a note", "cat 'a # b'"])
@pytest.mark.feature("command-readers-past-hash")
def test_past_the_context_limit_a_read_with_a_sign_stays_allowed(
    over_the_limit: Callable[[str], str | None], command: str
) -> None:
    assert over_the_limit(command) is None


@pytest.mark.parametrize(
    ("command", "heads"),
    [
        ("echo a#b; kubectl delete pod x", {"echo", "kubectl"}),
        ("echo 'a'#b && kubectl delete pod x", {"echo", "kubectl"}),
        ("echo \\ #b; kubectl delete pod x", {"echo", "kubectl"}),
        ("echo a # it's a note\nkubectl delete pod x", {"echo", "kubectl"}),
        ("sleep 1 & kubectl delete pod x # it's gone", {"sleep", "kubectl"}),
        ("true && # note\nkubectl delete pod x", {"true", "kubectl"}),
        ("echo a \\\n# it's a note\nkubectl delete pod x", {"echo", "kubectl"}),
        ("# it's a note\nkubectl get pods", {"kubectl"}),
        ("echo $'\\'' ; kubectl delete pod x # it's a note", {"echo", "kubectl"}),
        ("echo $$'\\' ; kubectl delete pod x # it's a note", {"echo", "kubectl"}),
        ("echo '# kubectl; rm x'", {"echo"}),
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_a_condition_meets_every_program_behind_the_sign(command: str, heads: set[str]) -> None:
    assert tool_matcher.command_heads(command) == heads


@pytest.mark.parametrize(
    "command",
    [
        f"echo a#b; {AS_OTHER}",
        f"echo a # it's a note\n{AS_OTHER}",
        f"echo a # note\n{AS_OTHER}",
        f"bash -c 'echo a#b; {AS_OTHER}'",
        f"{AS_OTHER} # it's mine",
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_the_identity_pin_refuses_another_name_behind_the_sign(command: str) -> None:
    assert pinned(command)


@pytest.mark.parametrize("command", [f"agentihooks msg inbox # it's --as {OTHER}", f"echo 'a # b; {AS_OTHER}'"])
@pytest.mark.feature("command-readers-past-hash")
def test_the_identity_pin_reads_no_command_out_of_a_comment_or_a_quote(command: str) -> None:
    assert not pinned(command)


@pytest.mark.feature("command-readers-past-hash")
def test_the_words_of_a_comment_are_no_option_of_the_command_before_it() -> None:
    assert list(one_push.actions("git push origin HEAD # it's no --dry-run", "/w")) == [
        ("push", Path("/w"), ["origin", "HEAD"])
    ]


@pytest.mark.parametrize(
    ("command", "commands"),
    [
        (
            "cd x && git push; echo 'a; b' \"c | d\" | wc -l\nls",
            [["cd", "x"], ["git", "push"], ["echo", "a; b", "c | d"], ["wc", "-l"], ["ls"]],
        ),
        ('bash -c "git push; ls"', [["git", "push"], ["ls"], ["bash", "-c", "git push; ls"]]),
        ("echo it\\'s; ls", [["echo", "it's"], ["ls"]]),
        ("echo 'unterminated; ls", [["echo", "'unterminated;", "ls"]]),
        ("cat <<EOF\nit's\nEOF\nls; git push", [["cat", "<<EOF", "it's", "EOF", "ls;", "git", "push"]]),
        ("", []),
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_a_command_without_the_sign_reads_as_before(command: str, commands: list[list[str]]) -> None:
    assert identity.simple_commands(command) == commands


@pytest.mark.parametrize(
    "command",
    [
        "echo a#b; gh api repos/a/b/pulls/2",
        "echo a # it's a note\ngh api repos/a/b/pulls/2",
        "gh api repos/a/b/pulls/2 # it's a note",
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_a_github_read_beside_the_sign_is_counted(command: str) -> None:
    found = [path for words in gh_audit.commands(command) for path in gh_audit.endpoints(words)]
    assert found == ["repos/a/b/pulls/2"]


@pytest.mark.parametrize(
    ("command", "expanded"),
    [
        ("A=x#y; B=agentihooks; $B api", "A=x#y; B=agentihooks; agentihooks api"),
        ("B=agentihooks; $B api # it's a note", "B=agentihooks; agentihooks api # it's a note"),
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_an_assignment_beside_the_sign_is_put_in(monkeypatch: pytest.MonkeyPatch, command: str, expanded: str) -> None:
    monkeypatch.delenv("B", raising=False)
    assert ledger_hook.expanded(command) == expanded


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("ls a#b; /absent/program", "hook_uncallable"),
        ("ls a # it's a note", None),
        ("ls a#b", None),
    ],
)
@pytest.mark.feature("command-readers-past-hash")
def test_the_hook_check_names_a_missing_program_behind_the_sign(
    tmp_path: Path, command: str, reason: str | None
) -> None:
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"command": command}]}]}}))
    path = str(Path(shutil.which("ls") or "").parent)
    assert worker_health.hook_failure(tmp_path, "codex", {"PATH": path}) == reason


@pytest.mark.feature("command-readers-past-hash")
def test_the_registered_check_passes_on_the_readers() -> None:
    assert fresh_proof.CHECKS["glued-hash-commands-read"] is glued_hash_commands.read_past_the_sign
    assert glued_hash_commands.read_past_the_sign() is True


@pytest.mark.feature("command-readers-past-hash")
def test_the_check_fails_once_a_reader_stops_at_the_sign(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import shell_text

    lexer = shell_text.lexer

    def stops(command: str, *separators: str) -> Any:
        found = lexer(command, *separators)
        found.commenters = "#"
        return found

    monkeypatch.setattr(shell_text, "lexer", stops)
    assert glued_hash_commands.read_past_the_sign() is False
