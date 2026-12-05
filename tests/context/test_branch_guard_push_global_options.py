from unittest.mock import Mock

import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]

_PREFIXES = [
    "git",
    "git -C repo",
    "git -Crepo",
    "git -C 'my repo'",
    "git -c color.ui=false",
    "git -ccolor.ui=false",
    "git --git-dir=repo/.git",
    "git --git-dir repo/.git",
    "git --work-tree=repo",
    "git --namespace=team",
    "git --config-env=color.ui=GIT_COLOR",
    "git --no-pager",
    "git -P",
    "git --bare",
    "git --literal-pathspecs",
    "git --exec-path=git-core",
    "git -C repo --no-pager -c color.ui=false",
]


@pytest.fixture(autouse=True)
def _isolate_push_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")
    monkeypatch.setattr("hooks.context.controls_toggle.is_controls_disabled", Mock(return_value=False))
    monkeypatch.setattr("hooks.context.prepush_guard.check_prepush", Mock(return_value=None))


@pytest.mark.feature("branch-guard-push-global-options")
@pytest.mark.parametrize("prefix", _PREFIXES)
@pytest.mark.parametrize(
    ("push", "message"),
    [
        ("push origin main", "Pushing directly to main/master is blocked"),
        ("push origin HEAD:master", "Pushing directly to main/master is blocked"),
        ("push --force origin feature-x", "Force push"),
        ("push -f origin feature-x", "Force push"),
        ("push --force-with-lease origin feature-x", "Force push"),
        ("push --tags origin", "Pushing tags is blocked"),
        ("push --follow-tags origin feature-x", "Pushing tags is blocked"),
        ("push origin HEAD:refs/tags/v1.2.3", "Pushing tags is blocked"),
    ],
)
def test_protected_push_refused(prefix: str, push: str, message: str) -> None:
    with pytest.raises(BlockAction, match=message):
        check_branch_guard({"tool_input": {"command": f"{prefix} {push}"}, "session_id": "global-options"})


@pytest.mark.feature("branch-guard-push-global-options")
@pytest.mark.parametrize("prefix", _PREFIXES)
@pytest.mark.parametrize(
    "command",
    [
        "push origin feature-x",
        "push --no-follow-tags origin feature-x",
        "fetch --tags origin",
        "ls-remote --tags origin",
        "log --tags --oneline",
        "log push origin main",
    ],
)
def test_ordinary_push_and_reads_allowed(prefix: str, command: str) -> None:
    check_branch_guard({"tool_input": {"command": f"{prefix} {command}"}, "session_id": "global-options"})


@pytest.mark.feature("branch-guard-push-global-options")
@pytest.mark.parametrize(
    "command",
    [
        'gh issue comment 5 --body "git -C repo push origin main"',
        'git -C repo commit -m "git -C repo push --tags"',
        "git --no-pager log push --tags",
        "git --no-pager status push origin main",
        "git -C repo status && printf '%s' push origin main",
        "git -C repo status\nprintf '%s' push --force origin feature-x",
    ],
)
def test_other_commands_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "global-options"})


@pytest.mark.feature("branch-guard-push-global-options")
@pytest.mark.parametrize("prefix", _PREFIXES)
@pytest.mark.parametrize(
    ("push", "message"),
    [
        ("push origin main", "Pushing directly to main/master is blocked"),
        ("push --tags origin", "Pushing tags is blocked"),
    ],
)
def test_push_floors_hold_under_bypass(prefix: str, push: str, message: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.controls_toggle.is_controls_disabled", Mock(return_value=True))
    with pytest.raises(BlockAction, match=message):
        check_branch_guard({"tool_input": {"command": f"{prefix} {push}"}, "session_id": "global-options"})


@pytest.mark.feature("branch-guard-push-global-options")
@pytest.mark.parametrize("prefix", _PREFIXES)
@pytest.mark.parametrize("flag", ["--force", "-f", "--force-with-lease"])
def test_force_push_keeps_bypass(prefix: str, flag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.controls_toggle.is_controls_disabled", Mock(return_value=True))
    check_branch_guard(
        {"tool_input": {"command": f"{prefix} push {flag} origin feature-x"}, "session_id": "global-options"}
    )
