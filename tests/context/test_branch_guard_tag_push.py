import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.mark.feature("branch-guard-refuses-tag-pushes")
@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin HEAD",
        "git push origin feature-x",
        "git push origin --delete feature-x",
        "git push --no-follow-tags origin HEAD",
        "git push --no-fol origin HEAD",
        "git push --thin origin HEAD",
        "git push origin feature-tags-cleanup",
        "git push origin my--tags",
        "git push origin refs/heads/tags-x",
        "git push origin HEAD:refs/heads/feature/tags-cleanup",
        "git push origin tag-cleanup",
        "git push origin feature-tag",
        "git fetch --tags origin",
        "git ls-remote --tags origin",
        "git describe --tags --abbrev=0",
        "git log --tags --oneline -5",
        "git push origin feature-x && git fetch --tags",
        'git commit -m "Refuse git push --tags in the guard"',
        'gh issue comment 5 --body "git push --tags is refused"',
    ],
)
def test_ordinary_push_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-pushes"})


@pytest.mark.feature("branch-guard-refuses-tag-pushes")
@pytest.mark.parametrize(
    "command",
    [
        "git push --tags",
        "git push origin --tags",
        "git push --tags origin",
        "git push --follow-tags",
        "git push --follow-tags origin feature-x",
        "git push -u origin feature-x --follow-tags",
        "git push --tag origin",
        "git push --fol origin HEAD",
        "git push --follow origin HEAD",
        "git push --mirror origin",
        "git push --mir origin",
        "git push origin tag v1.2.3",
        "git push origin --delete tag v1.2.3",
        "git push origin refs/tags/v1.2.3",
        "git push origin +refs/tags/v1.2.3",
        "git push origin HEAD:refs/tags/v9.9.9",
        "git push origin v1.2.3:refs/tags/v1.2.3",
        "git push origin :refs/tags/v1.2.3",
        "git push --delete origin refs/tags/v1.2.3",
        'git push origin "refs/tags/v1.2.3"',
        "git push origin 'refs/tags/*:refs/tags/*'",
        "git fetch origin && git push origin --tags",
        "bash -c 'git push --tags'",
    ],
)
def test_tag_push_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-pushes"})


@pytest.mark.feature("branch-guard-refuses-tag-pushes")
@pytest.mark.parametrize(
    "command",
    [
        "git push --tags",
        "git push --follow-tags origin HEAD",
        "git push origin HEAD:refs/tags/v9.9.9",
    ],
)
def test_tag_push_blocked_under_bypass(command: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.context.controls_toggle.is_controls_disabled", lambda session_id=None: True)
    with pytest.raises(BlockAction, match="Pushing tags is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-pushes"})
