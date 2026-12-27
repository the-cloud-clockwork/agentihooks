import pytest

from hooks.context import branch_guard
from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction
from scripts.feature_checks import branch_tag_config_values
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD",
        "git",
        "git -c",
        "git -C",
        "git -C /repo",
        "git config",
        "git config --global",
        "git config --type",
        "git config --type bool",
        "git config push.followTags",
        "git config --get push.followTags",
        "git config --get push.followTags true",
        "git config --get-all remote.origin.mirror true",
        "git config --get-regexp push.followTags true",
        "git config --get-urlmatch remote.origin.mirror true",
        "git config --list",
        "git config --unset push.followTags true",
        "git config --unset-all remote.origin.mirror true",
        "git config get push.followTags true",
        "git config unset remote.origin.mirror true",
        "git config push.followTags false",
        "git config --global push.followTags no",
        "git config remote.origin.mirror off",
        "git config remote.origin.mirror 0",
        'git config push.followTags ""',
        "git config pull.rebase true",
        "git config remote.origin.prune true",
        "git config alias.mirror true",
        "git -c push.followTags=false push origin HEAD",
        "git -C 'my repo' -c push.followTags=false push origin HEAD",
        "git config --file 'my config' --get push.followTags true",
        "git -c remote.origin.mirror=0 push origin HEAD",
        "git -c push.followTags= push origin HEAD",
        "git -c pull.rebase=true push origin HEAD",
        "git -c push.followTags=true status",
        "git -c remote.origin.mirror=true fetch origin",
        "git -c push.followTags=true status && git push origin HEAD",
        "git push origin HEAD; git -c remote.origin.mirror=true status",
        'echo "git config push.followTags true"',
        'gh issue comment 5 --body "git -c push.followTags=true push origin HEAD"',
    ],
)
def test_safe_config_commands_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git config push.followTags true",
        "git config PUSH.FOLLOWTAGS TRUE",
        "git config --global push.followTags yes",
        "git config --local remote.origin.mirror on",
        "git config --add push.followTags 1",
        "git config --replace-all remote.origin.mirror true",
        "git config --type=bool push.followTags true",
        "git config --bool remote.origin.mirror true",
        "git config remote.origin.mirror true",
        "git config REMOTE.Origin.MIRROR True",
        "git config remote.backup.origin.mirror true",
        "git config set push.followTags true",
        "git config set --append remote.origin.mirror true",
        "git -C /repo config --local push.followTags true",
        "git config --file 'my config' push.followTags true",
        "git config --global --file 'my config' push.followTags true",
        "git config set --type bool push.followTags true",
        "git -C 'my repo' config remote.origin.mirror true",
        'git config "push.followTags" "true"',
        "git status && git config push.followTags true",
        "bash -c 'git config remote.origin.mirror true'",
    ],
)
def test_tag_enabling_config_writes_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked") as refusal:
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})
    assert str(refusal.value) == "BLOCKED: Pushing tags is blocked; release tags are issued by CI only."


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git -c push.followTags=true push origin HEAD",
        "git -cpush.followTags=true push origin HEAD",
        "git -c PUSH.FOLLOWTAGS=TRUE push origin HEAD",
        "git -c remote.origin.mirror=true push origin HEAD",
        "git -c REMOTE.Origin.MIRROR=True push origin HEAD",
        "git -c remote.backup.origin.mirror=on push origin HEAD",
        "git -c push.followTags=yes push origin HEAD",
        "git -c push.followTags=1 push origin HEAD",
        "git -c push.followTags push origin HEAD",
        "git -c remote.origin.mirror push origin HEAD",
        "git -c pull.rebase=true -c push.followTags=true push origin HEAD",
        "git -C /repo --no-pager -c push.followTags=true push origin HEAD",
        "git -c push.followTags=true -C /repo push origin HEAD",
        "git -C 'my repo' -cpush.followTags=true push origin HEAD",
        "git -c remote.origin.mirror=true -C 'my repo' push origin HEAD",
        "git -c push.followTags=true --git-dir /repo/.git push origin HEAD",
        "git status; git -c remote.origin.mirror=true push origin HEAD",
        "bash -c 'git -c push.followTags=true push origin HEAD'",
    ],
)
def test_tag_enabling_push_overrides_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git config push.followTags true",
        "git -c remote.origin.mirror=true push origin HEAD",
    ],
)
def test_tag_enabling_config_blocked_under_bypass(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.controls_toggle.is_controls_disabled", lambda session_id=None: True)
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "value", ["1", "-1", "+1", "010", "0x1", "0X1F", "-0x1", "1k", "1K", "2m", "1g", "0x1k", "' 1'"]
)
@pytest.mark.parametrize(
    "command",
    [
        "git config push.followTags {}",
        "git config remote.origin.mirror {}",
        "git -c push.followTags={} push origin HEAD",
        "git -c remote.origin.mirror={} push origin HEAD",
    ],
)
def test_nonzero_number_values_blocked(command: str, value: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command.format(value)}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize("value", ["0", "-0", "00", "0x0", "0k", "0x0m"])
@pytest.mark.parametrize(
    "command", ["git config push.followTags {}", "git -c remote.origin.mirror={} push origin HEAD"]
)
def test_zero_number_values_allowed(command: str, value: str) -> None:
    check_branch_guard({"tool_input": {"command": command.format(value)}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "printf '%s\\n' git config push.followTags true",
        "echo git config push.followTags true",
        "echo git -c push.followTags=true push origin HEAD",
        "/bin/echo git config remote.origin.mirror true",
        "grep -r git config push.followTags true",
        "rg git config push.followTags true",
        "bash -c 'echo git config push.followTags true'",
    ],
)
def test_literal_git_arguments_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "/usr/bin/git config push.followTags true",
        "sudo -u root git config push.followTags true",
        "env LANG=C git config push.followTags true",
        "LANG=C git config push.followTags true",
        "timeout 5 git config push.followTags true",
        "xargs git config push.followTags true",
        "eval git config push.followTags true",
        "find . -maxdepth 0 -exec git config push.followTags true ';'",
        "git submodule foreach git config push.followTags true",
        "agentihooks run-in-terminal -- git config push.followTags true",
        "echo ready && git config push.followTags true",
        "echo $(git config push.followTags true)",
        "echo git config push.followTags true | sh",
        "echo git config push.followTags true | ksh",
        "ksh -c 'git config push.followTags true'",
        "echo git config push.followTags true | sudo bash -s",
    ],
)
def test_executed_git_commands_stay_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "printed",
    [
        "git config push.followTags true",
        "git -c remote.origin.mirror=true push origin HEAD",
        "git -C /repo push origin main",
    ],
)
@pytest.mark.parametrize(
    "command",
    [
        "$(echo PRINTED)",
        "eval $(printf '%s ' PRINTED)",
        "echo PRINTED > step; . step",
        "echo PRINTED > step; source ./step",
        "echo PRINTED > step && chmod +x step && ./step",
        ". <(echo PRINTED)",
        "echo PRINTED | . /dev/stdin",
        "printf -v line '%s ' PRINTED; $line",
        'echo() { "$@"; }; echo PRINTED',
        "./echo PRINTED",
        "sudo -u root echo PRINTED",
    ],
)
def test_printed_git_words_that_can_run_stay_blocked(command: str, printed: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked|Pushing directly to main/master"):
        check_branch_guard({"tool_input": {"command": command.replace("PRINTED", printed)}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
@pytest.mark.parametrize(
    "command",
    [
        "echo git config push.followTags true; bash build.sh",
        "echo git -C /repo push origin main && ls",
        "grep -r git -C 3 tag | head",
        "rg git config push.followTags true > found.txt",
    ],
)
def test_words_that_cannot_run_pass(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-config"})


@pytest.mark.feature("branch-guard-push-config-tags")
def test_the_registered_check_passes_on_the_guard() -> None:
    assert fresh_proof.CHECKS["branch-tag-config-values"] is branch_tag_config_values.read_as_git_does
    assert branch_tag_config_values.read_as_git_does() is True


@pytest.mark.feature("branch-guard-push-config-tags")
def test_the_check_fails_once_the_guard_misses_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_check_tag_config", lambda text, commands: None)
    assert branch_tag_config_values.read_as_git_does() is False


@pytest.mark.feature("branch-guard-push-config-tags")
def test_the_check_fails_once_literal_words_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_prints_words", lambda words, text: False)
    assert branch_tag_config_values.read_as_git_does() is False
