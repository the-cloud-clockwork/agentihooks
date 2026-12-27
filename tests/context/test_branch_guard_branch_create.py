import pytest

from hooks.context import branch_guard
from hooks.context.branch_guard import check_branch_guard
from hooks.hook_manager import BlockAction
from scripts.feature_checks import branch_create_flags
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]

SESSION = "branch-create"


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.mark.feature("branch-guard-create-flag-any-order")
@pytest.mark.parametrize(
    "command",
    [
        "git switch dev",
        "git switch -",
        "git switch -q dev",
        "git switch --quiet --no-guess dev",
        "git switch --detach origin/dev",
        "git switch -qd origin/dev",
        "git switch --conflict=merge dev",
        "git switch --discard-changes dev",
        "git switch --force dev",
        "git switch fix-c",
        "git checkout dev",
        "git checkout -q dev",
        "git checkout -f --overlay dev -- src/a-b.py",
        "git checkout -- -b",
        "git checkout dev -- --orphan",
        "git checkout-index -b x",
        "git switch -q dev && grep -c x notes.txt",
        "git checkout -q dev | tee -b",
        "git switch -q dev\ngrep -c x notes.txt",
        "git branch --list",
        "wt.sh new my-task",
        "agentihooks swarm my-swarm land",
        'git commit -m "Refuse git switch -q -c x in the guard"',
        "git switch -q dev; grep -c 'unclosed",
    ],
)
def test_a_command_that_makes_no_branch_passes(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": SESSION})


CREATING = [
    "git switch -c x",
    "git switch -C x",
    "git switch -q -c x",
    "git switch -qc x",
    "git switch -qfC x",
    "git switch -cx",
    'git switch "-c" x',
    "git switch --quiet --create x",
    "git switch --create=x",
    "git switch --cre x",
    "git switch --force-create x",
    "git switch -q --orphan x",
    "git switch --no-track -c x origin/dev",
    "git switch origin/dev -c x",
    "git checkout -b x",
    "git checkout -q -b x",
    "git checkout -qb x",
    "git checkout -bx",
    "git checkout -fqB x origin/dev",
    "git checkout --quiet --orphan x",
    "git checkout origin/dev -b x",
    "git switch dev && git switch -q -c x",
    "git switch dev -- && git switch -q -c x",
    "git fetch origin\ngit checkout -q -b x",
    "bash -c 'git switch -q -c x'",
    "git switch -q -c x; echo 'unclosed",
    "git branch x",
]


@pytest.mark.feature("branch-guard-create-flag-any-order")
@pytest.mark.parametrize("command", CREATING)
def test_a_create_flag_is_refused_wherever_it_stands(command: str) -> None:
    with pytest.raises(BlockAction, match="agent branch creation is disabled"):
        check_branch_guard({"tool_input": {"command": command}, "session_id": SESSION})


@pytest.mark.feature("branch-guard-create-flag-any-order")
def test_the_branch_signal_still_opens_every_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_has_branch_signal", lambda session_id: True)
    for command in CREATING:
        check_branch_guard({"tool_input": {"command": command}, "session_id": SESSION})


@pytest.mark.feature("branch-guard-create-flag-any-order")
def test_the_registered_check_passes_also_under_a_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_has_branch_signal", lambda session_id: True)
    assert fresh_proof.CHECKS["branch-create-any-flag"] is branch_create_flags.found_in_any_order
    assert branch_create_flags.found_in_any_order() is True


@pytest.mark.feature("branch-guard-create-flag-any-order")
def test_the_check_fails_once_a_create_flag_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "check_branch_guard", lambda payload: None)
    assert branch_create_flags.found_in_any_order() is False


@pytest.mark.feature("branch-guard-create-flag-any-order")
def test_the_check_fails_once_only_another_guard_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(payload: dict[str, object]) -> None:
        if payload["tool_input"] in [{"command": command} for command in branch_create_flags.REFUSED]:
            raise BlockAction("another guard")

    monkeypatch.setattr(branch_guard, "check_branch_guard", refuse)
    assert branch_create_flags.found_in_any_order() is False


@pytest.mark.feature("branch-guard-create-flag-any-order")
def test_the_check_fails_once_every_switch_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(payload: dict[str, object]) -> None:
        raise BlockAction("agent branch creation is disabled")

    monkeypatch.setattr(branch_guard, "check_branch_guard", refuse)
    assert branch_create_flags.found_in_any_order() is False
