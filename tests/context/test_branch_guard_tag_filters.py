import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.mark.feature("branch-guard-tag-query-filters")
@pytest.mark.parametrize(
    "command",
    [
        "git tag --list --sort=-version:refname",
        "git tag --list --sort version:refname",
        "git tag --list --sort -version:refname",
        "git tag --sort version:refname --list",
        "git tag --sort=-version:refname -l v*",
        "git tag --list --exclude=v1.*",
        "git tag -l --exclude v1.*",
        "git tag --exclude v1.* --list",
        "git tag --points-at HEAD",
        "git tag --points-at=HEAD",
        "git tag --merged",
        "git tag --merged HEAD",
        "git tag --merged=HEAD",
        "git tag --no-merged",
        "git tag --no-merged HEAD",
        "git tag --no-merged=HEAD",
        "git tag --contains HEAD --sort=-version:refname --exclude=v1.*",
        "git tag --sort=-version:refname --points-at HEAD",
        "bash -c 'git tag --list --sort=-version:refname'",
        "git tag --merged HEAD && git tag --no-merged HEAD",
    ],
)
def test_read_only_tag_filters_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-query-filters"})


@pytest.mark.feature("branch-guard-tag-query-filters")
@pytest.mark.parametrize(
    "command",
    [
        "git tag v1.2.3",
        "git tag --list --sort=-version:refname --delete v1.2.3",
        "git tag --points-at HEAD -a v1.2.3 -m release",
        "git tag --merged HEAD --force v1.2.3",
        "git tag --no-merged=HEAD --sign v1.2.3",
        "git tag --list --exclude=v1.* --create-reflog v1.2.3",
        "git tag --sort=version:refname v1.2.3",
        "git tag --exclude=v1.* v2.0.0",
        'git tag --sort=version:refname "$(cat VERSION)"',
        'git tag --exclude=v1.* "$(cat VERSION)"',
        "git tag --list --sort=version:refname && git tag -d v1.2.3",
        "git tag --list --sort=version:refname\ngit tag --delete v1.2.3",
    ],
)
def test_tag_filter_mutation_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Git tagging is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-query-filters"})
