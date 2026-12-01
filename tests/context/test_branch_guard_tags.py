import pytest

from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.mark.feature("branch-guard-read-only-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git tag --contains HEAD",
        "git tag --contains=HEAD",
        "git tag -l",
        "git tag -l v1.*",
        "git tag --list",
        "git tag --list v1.*",
        "git tag --list --contains HEAD",
        "git tag --contains HEAD --list",
        "git tag --list && git tag --contains HEAD",
        "bash -c 'git tag --contains HEAD'",
    ],
)
def test_read_only_tag_query_allowed(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-queries"})


@pytest.mark.feature("branch-guard-read-only-tags")
@pytest.mark.parametrize(
    "command",
    [
        "git tag",
        'git tag "$(cat VERSION)"',
        'git tag "v$(date +%Y.%m.%d)"',
        'git tag "${PREFIX}$(cat VERSION)"',
        "git tag v1.2.3",
        "git tag -a v1.2.3 -m release",
        "git tag -s v1.2.3 -m release",
        "git tag -d v1.2.3",
        "git tag --annotate v1.2.3 -m release",
        "git tag --sign v1.2.3 -m release",
        "git tag --delete v1.2.3",
        "git tag --list -d v1.2.3",
        "git tag -d v1.2.3 --list",
        "git tag --contains HEAD -a v1.2.3 -m release",
        "git tag --list -ld v1.2.3",
        "git tag --list -mrelease v1.2.3",
        "git tag --list --force v1.2.3",
        "git tag --list --create-reflog v1.2.3",
        "git tag --list && git tag v1.2.3",
        "git tag v1.2.3 && git tag --list",
        "git tag --contains HEAD; git tag -d v1.2.3",
        "git tag --list\ngit tag -s v1.2.3 -m release",
        "git tag --list | git tag -a v1.2.3 -m release",
        "bash -c 'git tag --list && git tag v1.2.3'",
    ],
)
def test_tag_mutation_blocked(command: str) -> None:
    with pytest.raises(BlockAction, match="Git tagging is blocked"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": "tag-queries"})
