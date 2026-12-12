import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction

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
