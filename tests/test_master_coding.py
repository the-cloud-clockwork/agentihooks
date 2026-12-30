import json
import runpy
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, hook_manager
from hooks.context import master_coding, operator_mode

ROOT = Path(__file__).resolve().parents[1]
GUARD = runpy.run_path(str(ROOT / "profiles" / "package" / "roles" / "_guards" / "no_code_edits.py"))
SID = "master-session"


@pytest.fixture(autouse=True)
def scheduler_storage(monkeypatch):
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: redis)
    monkeypatch.setattr("scripts.scheduler.service.ensure_running", lambda: True)


@pytest.fixture
def master(tmp_path, monkeypatch):
    for key, value in {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_TASK": "master"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    return tmp_path


@pytest.fixture
def unseated(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM_TASK", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "ah"))
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "ledgers"))
    return tmp_path


def test_a_seat_record_opens_the_window_without_the_swarm_env(unseated):
    assert master_coding.observe(SID, "allow-master-coding", typed=True) == ""
    master_coding.record_seat(SID, "rig", "master@rig-1")
    assert master_coding.observe(SID, "allow-master-coding", typed=True, now=1000) == "open"
    assert master_coding.is_open(SID)
    assert master_coding.observe(SID, "disallow-master-coding", typed=True) == "closed"
    assert not master_coding.is_open(SID)


def test_a_hand_launched_session_without_env_opens_edits_once_seated(unseated):
    tree = unseated / "dev" / "worktrees" / "agentihooks" / "master-1"
    master_coding.record_seat(SID, "rig", "master@rig-1")
    assert "cannot edit outside" in guard(unseated, tree / "hooks" / "x.py")
    master_coding.observe(SID, "allow-master-coding", typed=True)
    assert guard(unseated, tree / "hooks" / "x.py") == ""
    assert "stay closed" in guard(unseated, tree / ".env")
    assert guard(unseated, tree / ".claude" / "conditions" / "pre-bash-x.py") == ""
    assert "cannot edit outside" in guard(unseated, unseated / "dev" / "tcc-ecosystem" / "x.py")


def test_an_unseated_session_stays_refused_even_with_an_open_window(unseated):
    tree = unseated / "dev" / "worktrees" / "agentihooks" / "master-1"
    record = master_coding.path(SID)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"at": master_coding.time.time()}))
    assert "cannot edit outside" in guard(unseated, tree / "hooks" / "x.py")
    assert not master_coding.is_open(SID)


def test_the_typed_phrases_match_in_any_case(master):
    assert master_coding.observe(SID, "Allow-Master-Coding", typed=True, now=1000) == "open"
    assert master_coding.is_open(SID)
    assert master_coding.observe(SID, "DENY-master-coding", typed=True) == "closed"
    assert not master_coding.is_open(SID)


def test_only_the_typed_phrase_in_the_master_pane_opens_the_window(master):
    assert master_coding.observe(SID, "allow-master-coding", typed=False) == ""
    assert not master_coding.is_open(SID)
    assert master_coding.observe(SID, "please allow-master-coding now", typed=True, now=1000) == "open"
    assert master_coding.is_open(SID)
    assert master_coding.observe(SID, None, typed=True) == ""
    assert master_coding.observe(None, "allow-master-coding", typed=True) == ""


def test_disallow_closes_the_window_and_never_opens_it(master):
    master_coding.observe(SID, "allow-master-coding", typed=True)
    assert master_coding.observe(SID, "disallow-master-coding", typed=True) == "closed"
    assert not master_coding.is_open(SID)
    assert master_coding.observe(SID, "disallow-master-coding", typed=True) == "closed"
    assert not master_coding.is_open(SID)


def test_other_seats_never_open_a_window(master, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t12")
    assert master_coding.observe(SID, "allow-master-coding", typed=True) == ""
    assert not master_coding.path(SID).exists()
    assert not master_coding.is_open(SID)


def test_the_window_record_lives_under_the_agentihooks_home_by_a_safe_session_name(master, monkeypatch):
    assert master_coding.path("Ab/c d") == master / "ah" / "master_coding" / "Ab_c_d.json"
    assert master_coding.seat_path("Ab/c d.@-") == master / "ah" / "master_seats" / "Ab_c_d.@-.json"
    monkeypatch.delenv("AGENTIHOOKS_HOME")
    monkeypatch.setattr(Path, "home", lambda: master)
    assert master_coding.path("s") == master / ".agentihooks" / "master_coding" / "s.json"
    assert master_coding.seat_path("s") == master / ".agentihooks" / "master_seats" / "s.json"


def guard(home, file_path):
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(file_path)}, "session_id": SID, "cwd": "/"}
    return GUARD["deny_reason"](payload, "master", home)


def test_the_operator_can_renew_an_already_open_window(master):
    assert master_coding.observe(SID, "allow-master-coding", typed=True, now=1000) == "open"
    assert master_coding.observe(SID, "allow-master-coding", typed=True, now=1001) == "open"
    assert master_coding.is_open(SID)


def test_a_taken_master_keeps_protection_checks_without_env(unseated, monkeypatch):
    master_coding.record_seat(SID, "rig", "master@rig-1")
    payload = {"session_id": SID, "tool_input": {"command": "gh ruleset list"}}
    assert master_coding.protection_refusal(payload) == master_coding.PROTECTION_REFUSAL
    payload["session_id"] = "unseated"
    assert master_coding.protection_refusal(payload) == ""


@pytest.mark.parametrize(
    ("tool", "key"),
    [("Edit", "file_path"), ("Write", "file_path"), ("mcp__serena__replace_symbol_body", "relative_path")],
)
@pytest.mark.parametrize("seat", ["master", "master-2"])
def test_a_master_subagent_edits_only_inside_a_worktree_without_a_window(master, monkeypatch, tool, key, seat):
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", seat)
    tree = master / "dev" / "worktrees" / "agentihooks" / "child"
    payload = {
        "tool_name": tool,
        "tool_input": {key: str(tree / "hooks" / "x.py")},
        "session_id": SID,
        "agent_id": "child-a",
        "cwd": "/",
    }
    assert GUARD["deny_reason"](payload, "master", master) == ""
    payload["tool_input"] = {key: str(tree / ".claude" / "conditions" / "pre-bash-x.py")}
    assert GUARD["deny_reason"](payload, "master", master) == ""
    for target in [
        master / "dev" / "tcc-ecosystem" / "agentihooks" / "x.py",
        tree / ".env",
        tree / ".npmrc",
    ]:
        payload["tool_input"] = {key: str(target)}
        assert GUARD["deny_reason"](payload, "master", master)


def test_a_hand_launched_masters_subagent_uses_the_recorded_seat(unseated):
    tree = unseated / "dev" / "worktrees" / "agentihooks" / "child"
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(tree / "x.py")},
        "session_id": SID,
        "agent_id": "child-a",
        "cwd": "/",
    }
    assert GUARD["deny_reason"](payload, "master", unseated)
    master_coding.record_seat(SID, "rig", "master@rig-1")
    assert GUARD["deny_reason"](payload, "master", unseated) == ""
    assert GUARD["deny_reason"](payload, "planner", unseated)
    payload.pop("agent_id")
    assert GUARD["deny_reason"](payload, "master", unseated)


def test_a_master_subagent_cannot_follow_a_worktree_symlink_outside(master):
    tree = master / "dev" / "worktrees" / "agentihooks" / "child"
    tree.mkdir(parents=True)
    (tree / "outside").symlink_to(master / "dev" / "tcc-ecosystem")
    payload = {
        "tool_name": "Edit",
        "tool_input": {"file_path": str(tree / "outside" / "x.py")},
        "session_id": SID,
        "agent_id": "child-a",
        "cwd": "/",
    }
    assert GUARD["deny_reason"](payload, "master", master)


def test_the_window_opens_worktree_and_condition_edits_but_keeps_credentials_closed(master):
    tree = master / "dev" / "worktrees" / "agentihooks" / "master-1"
    assert "cannot edit outside" in guard(master, tree / "hooks" / "x.py")
    master_coding.observe(SID, "allow-master-coding", typed=True)
    assert guard(master, tree / "hooks" / "x.py") == ""
    assert guard(master, tree / ".claude" / "conditions" / "pre-bash-x.py") == ""
    assert "stay closed" in guard(master, tree / ".env")
    assert guard(master, tree / ".env.example") == ""
    assert "cannot edit outside" in guard(master, master / "dev" / "tcc-ecosystem" / "agentihooks" / "x.py")


def test_the_window_opens_serena_edits_by_project_relative_path(master):
    payload = {
        "tool_name": "mcp__serena__replace_content",
        "tool_input": {"relative_path": "scripts/swarm/master_launch.py"},
        "session_id": SID,
        "cwd": str(master / "dev" / "tcc-ecosystem" / "agentihooks"),
    }
    assert "cannot edit outside" in GUARD["deny_reason"](payload, "master", master)
    master_coding.observe(SID, "allow-master-coding", typed=True)
    assert GUARD["deny_reason"](payload, "master", master) == ""
    payload["tool_input"] = {"relative_path": ".claude/conditions/pre-bash-x.py"}
    assert GUARD["deny_reason"](payload, "master", master) == ""
    payload["tool_input"] = {"relative_path": ""}
    assert "cannot edit outside" in GUARD["deny_reason"](payload, "master", master)
    payload["tool_name"] = "mcp__serena__rename_symbol"
    payload["tool_input"] = {"relative_path": "scripts/swarm/master_launch.py"}
    assert "cannot edit outside" in GUARD["deny_reason"](payload, "master", master)


def test_an_old_window_record_opens_edits_until_explicitly_closed(master):
    record = master_coding.path(SID)
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"at": 0}))
    target = master / "dev" / "worktrees" / "a" / "b" / "x.py"
    assert guard(master, target) == ""
    master_coding.close(SID)
    assert "cannot edit outside" in guard(master, target)


def test_the_typed_prompt_opens_the_window_and_tells_the_master(master, monkeypatch):
    shown = Mock()
    monkeypatch.setattr("hooks.common.inject_context", shown)
    hook_manager._master_coding({"session_id": SID, "prompt": "allow-master-coding"}, True)
    shown.assert_called_once_with(
        "Master hotfix window open until deny-master-coding or a session restart: the master may create a worktree with wt.sh new, edit "
        "inside it, commit, push its branch and, in agentihooks and agentihooks-bundle, push it straight to dev on green, "
        "no pull request. Main, rulesets, branch protection, credential files and secrets stay closed. deny-master-coding ends it.",
        also_log=False,
        skip_compression=True,
        kind="alert",
    )
    assert master_coding.is_open(SID)


def test_a_failing_window_update_is_logged_with_its_error(master, monkeypatch):
    logged = Mock()
    monkeypatch.setattr(hook_manager, "log", logged)
    monkeypatch.setattr(master_coding, "observe", Mock(side_effect=RuntimeError("boom")))
    hook_manager._master_coding({"session_id": SID, "prompt": "allow-master-coding"}, True)
    logged.assert_called_once_with("master coding window failed", {"error": "boom"})


def test_every_typed_prompt_reaches_the_window(monkeypatch):
    monkeypatch.setattr(config, "SECRETS_MODE", "off")
    for flag in (
        "QUOTA_POLICY_ENABLED",
        "QUOTA_USAGE_INJECTION_ENABLED",
        "CI_MANIFESTO_ENABLED",
        "VOICE_ENABLED",
        "CONTROLS_BYPASS_ENABLED",
    ):
        monkeypatch.setattr(config, flag, False)
    for name in (
        "_confirm_inbox",
        "_swarm_heartbeat",
        "_operator_mode",
        "_request_trace_flush",
        "_inject_refocus",
    ):
        monkeypatch.setattr(hook_manager, name, Mock())
    monkeypatch.setattr(hook_manager, "_operator_words", Mock(return_value=True))
    window = Mock()
    monkeypatch.setattr(hook_manager, "_master_coding", window)
    monkeypatch.setattr("hooks.context.rules_refresh.maybe_inject", Mock())
    monkeypatch.setattr("hooks.context.enforcement.get_user_prompt_enforcements", Mock(return_value=""))
    payload = {"session_id": "session", "prompt": "", "cwd": ""}
    hook_manager.on_user_prompt_submit(payload)
    window.assert_called_once_with(payload, True)


def test_any_seat_asks_the_operator_only_after_he_typed_operator_on(master, monkeypatch):
    heard = Mock(return_value=True)
    monkeypatch.setattr(operator_mode, "_heard", heard)
    assert master_coding.asks_operator("AskUserQuestion", SID)
    heard.assert_called_with(SID)
    assert master_coding.asks_operator("ExitPlanMode", SID)
    assert not master_coding.asks_operator("Bash", SID)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t12")
    assert master_coding.asks_operator("AskUserQuestion", SID)
    heard.return_value = False
    assert not master_coding.asks_operator("AskUserQuestion", SID)
    assert not master_coding.asks_operator("ExitPlanMode", SID)


def _permission(capsys, tool_name, session_id):
    hook_manager.on_permission_request({"tool_name": tool_name, "session_id": session_id})
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"]["decision"] if out else None


PROMPT_REFUSAL = (
    "Denied {tool}: the operator is not present in this pane. Only his typed operator on opens this prompt, or in a "
    "master pane a prompt he typed. Keep working without it."
)


@pytest.mark.parametrize(("task", "name"), [("master", "master@a1-1"), ("t12", "engineer@a1-2")])
def test_the_question_and_plan_prompts_open_on_operator_on_and_for_a_master_on_any_prompt_he_typed(
    master, monkeypatch, capsys, task, name
):
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", task)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    for tool in ("AskUserQuestion", "ExitPlanMode"):
        assert _permission(capsys, tool, SID) == {"behavior": "deny", "message": PROMPT_REFUSAL.format(tool=tool)}
    monkeypatch.setattr(operator_mode.time, "time", lambda: 101)
    operator_mode.observe(SID, "rebase it", True, now=100)
    for tool in ("AskUserQuestion", "ExitPlanMode"):
        assert (_permission(capsys, tool, SID) is None) is (task == "master")
    operator_mode.observe(SID, "operator on", True, now=101)
    assert _permission(capsys, "AskUserQuestion", SID) is None
    assert _permission(capsys, "ExitPlanMode", SID) is None
    assert "swarm sessions and subagents cannot wait for permission" in _permission(capsys, "Bash", SID)["message"]


def test_a_standalone_session_gets_every_permission_prompt_without_operator_on(unseated, capsys):
    for prompt in ("plan it", "operator off"):
        operator_mode.observe("solo", prompt, True, now=100)
        for tool in ("AskUserQuestion", "ExitPlanMode", "Bash"):
            assert _permission(capsys, tool, "solo") is None
    assert master_coding.asks_operator("ExitPlanMode", "solo")
    assert master_coding.asks_operator("AskUserQuestion", "")
    assert not master_coding.asks_operator("Bash", "solo")


@pytest.mark.parametrize(
    "command",
    [
        "gh api repos/o/r/rulesets -X POST",
        "gh api -X PUT repos/o/r/branches/dev/protection",
        "gh ruleset list",
    ],
)
def test_the_master_never_touches_rulesets_or_branch_protection(master, command):
    assert master_coding.protection_refusal({"tool_input": {"command": command}}) == master_coding.PROTECTION_REFUSAL


def test_ordinary_gh_calls_missing_input_and_other_seats_pass_the_protection_check(master, monkeypatch):
    assert master_coding.protection_refusal({"tool_input": {"command": "gh pr create --base dev"}}) == ""
    assert master_coding.protection_refusal({"tool_name": "Bash"}) == ""
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t12")
    assert master_coding.protection_refusal({"tool_input": {"command": "gh api repos/o/r/rulesets"}}) == ""


def test_the_shell_guard_blocks_a_master_ruleset_call(master, monkeypatch):
    monkeypatch.setattr("hooks.context.local_test_guard.check_local_tests", Mock())
    monkeypatch.setattr("hooks.context.swarm_wait_nudge.check_github_watch", Mock())
    monkeypatch.setattr("hooks.context.branch_guard.check_branch_guard", Mock())
    monkeypatch.setattr("hooks.context.branch_guard.check_commit_on_main", Mock())
    with pytest.raises(hook_manager.BlockAction, match="never changes rulesets or branch protection"):
        hook_manager._check_shell_guards({"tool_name": "Bash", "tool_input": {"command": "gh ruleset list"}})


PROTECTION_MUTATIONS = [
    "createRepositoryRuleset",
    "updateRepositoryRuleset",
    "deleteRepositoryRuleset",
    "createBranchProtectionRule",
    "updateBranchProtectionRule",
    "deleteBranchProtectionRule",
    "deleteRepository",
]
PROTECTION_CHANGE = (
    'mutation {\n  updateRepositoryRuleset(input: {repositoryRulesetId: "RRS_1"}) { clientMutationId }\n}'
)
PROTECTION_READ = (
    '{ repository(owner: "o", name: "r") { rulesets(first: 9) { nodes { id } }'
    " branchProtectionRules(first: 9) { nodes { id } } } }"
)


@pytest.fixture
def judged(master: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """The PreToolUse shell guard on one command a master runs in a folder that holds its query files."""
    for name in (
        "local_test_guard.check_local_tests",
        "swarm_wait_nudge.check_github_watch",
        "branch_guard.check_branch_guard",
        "branch_guard.check_commit_on_main",
    ):
        monkeypatch.setattr(f"hooks.context.{name}", Mock())
    monkeypatch.setenv("QUERIES", str(master))
    (master / "sub").mkdir()
    for name in ("change.graphql", "a b.graphql", "sub/sub.graphql"):
        (master / name).write_text(PROTECTION_CHANGE)
    (master / "change.json").write_text(json.dumps({"query": PROTECTION_CHANGE}))
    (master / "read.graphql").write_text(PROTECTION_READ)
    (master / "login").write_text('header = "Authorization: Bearer x"\n')

    def judge(command: str) -> None:
        hook_manager._check_shell_guards(
            {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(master), "session_id": SID}
        )

    return judge


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize("mutation", PROTECTION_MUTATIONS)
@pytest.mark.parametrize(
    "command",
    [
        "gh api graphql -f query='mutation {{ {0}(input: {{}}) {{ clientMutationId }} }}'",
        "gh api -X POST /graphql --raw-field query='mutation($i: ID!) {{\n{0}(input: {{id: $i}}) {{ id }} }}' -f i=1",
        "Q='mutation {{ {0}(input: {{}}) {{ id }} }}'; gh api graphql -f query=\"$Q\"",
        "bash -c 'gh api graphql -f query=\"mutation {{ {0}(input: {{}}) {{ id }} }}\"'",
        pytest.param(
            "gh api graphql -f query='mutation {{ {0}(input: {{}}) {{ id }} }}' -f note='" + "x" * 5000 + "'",
            id="beside-a-word-too-long-for-a-file-name",
        ),
        "gh api graphql -f query='mutation {{ {0}(input: {{}}) {{ id }} }}' # it's unbalanced",
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_sent_inline(
    judged: Callable[[str], None], command: str, mutation: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command.format(mutation))
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        "gh api graphql -F query=@change.graphql",
        "gh api graphql --field=query=@change.graphql",
        "gh api graphql -F query=@'a b.graphql'",
        "gh api graphql --input change.json",
        "gh api graphql --input=change.json",
        'gh api graphql -f query="$(cat change.graphql)"',
        'gh api graphql -f query="$(<change.graphql)"',
        "cd sub && gh api graphql -F query=@sub.graphql",
        'cd sub && gh api graphql -f query="$(cat sub.graphql)"',
        "F=change.graphql; gh api graphql -F query=@$F",
        "gh api graphql -F query=@$QUERIES/change.graphql",
        "gh pr list # it's open\ngh api graphql -F query=@change.graphql",
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_sent_from_a_query_file(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        "cat change.json | gh api graphql --input -",
        "gh api graphql --input - < change.json",
        "gh api graphql --input - <change.json",
        "cat change.graphql | gh api graphql -F query=@-",
        "cat ch*.graphql | gh api graphql -F query=@-",
        "cat change.graphql | xargs -0 -I{} gh api graphql -f query={}",
        'echo \'{"query": "mutation { deleteRepositoryRuleset(input: {}) { id } }"}\' | gh api graphql --input -',
        'gh api graphql --input - <<\'EOF\'\n{"query": "mutation {\\ndeleteBranchProtectionRule(input: {}) { id } }"}\nEOF',
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_sent_through_a_pipe(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"gh api graphql -f query='{PROTECTION_READ}'",
        "gh api graphql -F query=@read.graphql",
        "cat read.graphql | gh api graphql -F query=@-",
        "gh api graphql -F query=@missing.graphql",
        "gh api graphql -f query='mutation { enqueuePullRequest(input: {}) { clientMutationId } }'",
        "gh issue create --title x --body 'gh api graphql still sends updateRepositoryRuleset'",
        "gh search code updateRepositoryRuleset api graphql",
        "gh api repos/o/graphql-tools/issues -f body='updateRepositoryRuleset'",
        "cat change.graphql",
    ],
)
def test_the_shell_guard_leaves_a_master_protection_reads_and_mentions(
    judged: Callable[[str], None], command: str
) -> None:
    judged(command)


@pytest.mark.feature("master-graphql-protection-refused")
def test_the_protection_mutation_refusal_binds_the_master_alone(
    judged: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t12")
    judged("gh api graphql -F query=@change.graphql")


BACKSLASH = "\\"
ESCAPED_CHANGE = r'{"query": "mutation { update\u0052epositoryRuleset(input: {}) { clientMutationId } }"}'
CHANGE_AFTER_A_RETURN = json.dumps({"query": "mutation {\r# x\rupdateRepositoryRuleset(input: {}) { id }\r}"})
MENTION = 'mutation { addComment(input: {subjectId: "I_1", body: "never send updateRepositoryRuleset"}) { clientMutationId } }'
MENTION_BY_VARIABLE = "mutation($b: String!) { addComment(input: {body: $b}) { clientMutationId } }"
MENTION_BODY = json.dumps({"query": MENTION_BY_VARIABLE, "variables": {"b": "never send updateRepositoryRuleset"}})


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"curl https://api.github.com/graphql -d '{ESCAPED_CHANGE}'",
        f"Q='{ESCAPED_CHANGE}'; curl https://api.github.com/graphql -d \"$Q\"",
        f"echo '{ESCAPED_CHANGE}' | gh api graphql --input -",
        f"gh api graphql --input - <<'EOF'\n{ESCAPED_CHANGE}\nEOF",
        "gh api graphql --input escaped.json",
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_written_with_json_escapes(
    judged: Callable[[str], None], master: Path, command: str
) -> None:
    (master / "escaped.json").write_text(ESCAPED_CHANGE)
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-graphql-protection-refused")
def test_the_shell_guard_reads_a_long_run_of_backslashes_in_linear_time(judged: Callable[[str], None]) -> None:
    commands = [f"gh api graphql -f query='{BACKSLASH * length}'" for length in (10_000, 40_000)]
    judged(commands[0])

    def processor_time(command: str) -> int:
        samples = []
        for _ in range(3):
            started = time.thread_time_ns()
            judged(command)
            samples.append(time.thread_time_ns() - started)
        return min(samples)

    shorter, longer = [processor_time(command) for command in commands]
    assert longer < shorter * 8
    with pytest.raises(hook_manager.BlockAction):
        judged(f"gh api graphql -f query='x {BACKSLASH * 4}nupdate{BACKSLASH * 4}u0052epositoryRuleset'")


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        'curl https://api.github.com/graphql -d \'{"query": "mutation { \\u00zz }"}\'',
        'gh api graphql --input - <<\'EOF\'\n{"query": "{ viewer { login } }"\nEOF',
        "gh api graphql -f query='mutation { a(b: \"updateRepositoryRuleset) { id } }'",
        "gh api graphql -f query='mutation { a(b: \"x\") { id } updateRepositoryRuleset(input: {}) { id } }'",
        "gh api graphql -f query='mutation { # \"\n updateRepositoryRuleset(input: {}) { id } # \"\n }'",
        'gh api graphql -f query=\'mutation { a(b: """"x""") { id } updateRepositoryRuleset(input: {}) { id } }\'',
        f"curl https://api.github.com/graphql -d '{CHANGE_AFTER_A_RETURN}'",
        f"gh api graphql --input - <<'EOF'\n{CHANGE_AFTER_A_RETURN}\nEOF",
        "gh api graphql -f b=updateRepositoryRuleset -f query='mutation { updateRepositoryRuleset(input: {}) { id } }'",
        f"gh api graphql -f query='{MENTION}' && gh api graphql -F query=@change.graphql",
    ],
)
def test_the_shell_guard_blocks_a_master_query_that_does_not_decode_or_hides_a_change_beside_text(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-graphql-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"gh api graphql -f query='{MENTION}'",
        "gh api graphql -f query='{ viewer { login } } # not updateRepositoryRuleset'",
        f"gh api graphql -f query='{MENTION_BY_VARIABLE}' -f b='never send updateRepositoryRuleset'",
        f"gh api graphql -f query='{MENTION_BY_VARIABLE}' --raw-field=b=updateRepositoryRuleset",
        f"gh api graphql -f query='{MENTION_BY_VARIABLE}' -F b=@change.graphql",
        "gh api graphql -F query=@mention.graphql",
        f"echo '{MENTION_BODY}' | gh api graphql --input -",
        f"gh api graphql --input - <<'EOF'\n{MENTION_BODY}\nEOF",
        f"curl https://api.github.com/graphql -d '{MENTION_BODY}'",
        "gh api graphql -f query='{ viewer { login } }' --jq '{\"id\": .data.viewer.login}'",
    ],
)
def test_the_shell_guard_leaves_a_master_comment_that_only_mentions_a_protection_mutation(
    judged: Callable[[str], None], master: Path, command: str
) -> None:
    (master / "mention.graphql").write_text(MENTION)
    judged(command)


GITHUB = "https://api.github.com"


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize("mutation", PROTECTION_MUTATIONS)
@pytest.mark.parametrize(
    "command",
    [
        'curl {1}/graphql -d \'{{"query": "mutation {{ {0}(input: {{}}) {{ clientMutationId }} }}"}}\'',
        'U={1}/graphql; Q=\'mutation {{ {0}(input: {{}}) {{ id }} }}\'; curl "$U" --json "$Q"',
        "curl {1}/graphql -d 'mutation {{ {0}(input: {{}}) {{ id }} }}' # it's unbalanced",
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_sent_with_curl(
    judged: Callable[[str], None], command: str, mutation: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command.format(mutation, GITHUB))
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"curl {GITHUB}/graphql -d @change.json",
        f"curl {GITHUB}/graphql --data-binary=@change.json",
        f'curl {GITHUB}/graphql -d "$(cat change.json)"',
        f"cd sub && curl {GITHUB}/graphql -d @../change.json",
        f"cat change.json | curl -X POST {GITHUB}/graphql -d @-",
        f"cat change.json | xargs -0 -I{{}} curl {GITHUB}/graphql -d {{}}",
        f"curl {GITHUB}/graphql -d @- < change.json",
        f'K=Ruleset; curl {GITHUB}/graphql -d "mutation {{ updateRepository$K(input: {{}}) {{ id }} }}"',
    ],
)
def test_the_shell_guard_blocks_a_master_protection_mutation_curl_reads_from_a_file_or_a_pipe(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"curl -X PUT {GITHUB}/repos/o/r/rulesets/7 -d @body.json",
        f"curl {GITHUB}/repos/o/r/rulesets -d @body.json",
        f"curl -sXDELETE {GITHUB}/repos/o/r/rulesets/7",
        f"curl --request=PATCH --url {GITHUB}/orgs/o/rulesets/7",
        f"curl --url={GITHUB}/repos/o/r/branches/dev/protection -T body.json",
        f"curl -X DELETE '{GITHUB}/repos/o/r/branches/feat/x/protection/enforce_admins'",
        f"curl --json @body.json {GITHUB}/repos/o/r/branches/dev/protection/restrictions/users",
        f"API={GITHUB}/repos/o/r; curl -X PUT $API/rulesets/7",
        'curl -X "$METHOD" "$UNKNOWN_API/repos/o/r/rulesets/$ID"',
        f"bash -c 'curl -X DELETE {GITHUB}/repos/o/r/rulesets/7'",
        "curl -X DELETE API.GitHub.com/repos/o/r/rulesets/7",
    ],
)
def test_the_shell_guard_blocks_a_master_ruleset_or_branch_protection_request_sent_with_curl(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        "gh repo delete o/r --yes",
        "gh api -X DELETE repos/o/r",
        "gh api --method=delete /repos/{owner}/{repo}",
        f"gh api {GITHUB}/repositories/12 -XDELETE",
        f"curl -X DELETE {GITHUB}/repos/o/r",
        f"curl --request DELETE '{GITHUB}/repos/o/r/?x=1'",
        f'curl -sSfX DELETE -H "Authorization: Bearer $T" {GITHUB}/repositories/12',
        f'R=o/r; curl -X DELETE "{GITHUB}/repos/$R"',
    ],
)
def test_the_shell_guard_blocks_a_master_deleting_a_repository(judged: Callable[[str], None], command: str) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("master-curl-protection-refused")
@pytest.mark.parametrize(
    "command",
    [
        f"curl {GITHUB}/repos/o/r/rulesets/7",
        f"curl -s -HX-GitHub-Api-Version:2022-11-28 {GITHUB}/repos/o/r/branches/dev/protection",
        f"curl -X GET {GITHUB}/repos/o/r/rulesets/7 -d per_page=9",
        f"curl -G {GITHUB}/repos/o/r/rulesets/7 -d per_page=9",
        f"curl -I {GITHUB}/repos/o/r",
        f"curl {GITHUB}/graphql -d '{PROTECTION_READ}'",
        f"curl {GITHUB}/graphql -d @read.graphql",
        f"curl {GITHUB}/repos/o/r/rulesets",
        f"curl -X DELETE {GITHUB}/repos/o/r/git/refs/heads/x",
        f"curl -X PATCH {GITHUB}/repos/o/r -d '{{}}'",
        f"curl -X PUT {GITHUB}/repos/o/r/contents/rulesets/dev.json -d @body.json",
        f"curl -X DELETE {GITHUB}/repos/o/r/git/refs/heads/rulesets",
        f"curl {GITHUB}/repos/o/r/issues -d 'body=deleteRepositoryRuleset and /rulesets/7'",
        "curl -X DELETE https://git.example.com/api/v1/repos/o/r",
        "curl https://example.com/graphql -d 'mutation { deleteRepository(input: {}) { id } }'",
        "gh api repos/o/r",
        "gh api -X DELETE repos/o/r/git/refs/heads/x",
        "gh issue create --title 'gh repo delete passes' --body 'curl -X DELETE repos/o/r'",
    ],
)
def test_the_shell_guard_leaves_a_master_curl_reads_and_other_calls(
    judged: Callable[[str], None], command: str
) -> None:
    judged(command)


@pytest.mark.feature("master-curl-protection-refused")
def test_the_curl_and_repository_deletion_refusal_binds_the_master_alone(
    judged: Callable[[str], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "t12")
    judged(f"curl -X DELETE {GITHUB}/repos/o/r")


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        f'eval "curl -X DELETE {GITHUB}/repos/o/r/rulesets/7"',
        "eval 'gh repo delete o/r --yes'",
        'eval "gh api -X DELETE repos/o/r"',
        "eval 'gh api -X PUT repos/o/r/branches/feat/x/protection'",
        'eval "gh api graphql -F query=@change.graphql"',
        f"C='curl -X DELETE {GITHUB}/repos/o/r'; eval \"$C\"",
        "C='gh repo delete o/r --yes'; bash -c \"$C\"",
        f'curl -X DELETE {GITHUB}/repos/o/r/rule"sets"/7',
        f"X=rule; curl -X DELETE {GITHUB}/repos/o/r/${{X}}sets/7",
        'gh api graph"ql" -F query=@change.graphql',
        "A=graph; gh api ${A}ql -F query=@change.graphql",
        "which curl; gh repo delete o/r --yes",
    ],
)
def test_the_shell_guard_blocks_a_master_change_inside_eval_or_a_split_endpoint(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        'gh api -X DELETE "repos/o/r/$AH_UNSET/12"',
        'gh api -X PUT "repos/o/r/rule$AH_UNSET/12" --input body.json',
        'gh api -X DELETE "$AH_UNSET"',
        'gh api "graph$AH_UNSET" --input body.json',
        "gh api -X DELETE repos/o/r/$(cat word)/12",
        "gh api repos/o/r/$(cat word)/12 -X DELETE",
        'X=$(gh api -X DELETE "repos/o/r/$(cat word)/12" --jq .)',
        "gh api -X DELETE repos/o/r/`cat word`/12",
        "gh api -X DELETE repos/o/r/{rulesets,hooks}/12",
        'eval "gh api -X DELETE repos/o/r/$AH_UNSET/12"',
        "for W in rulesets; do gh api -X DELETE repos/o/r/$W/12; done",
        f'curl -X DELETE "{GITHUB}/repos/o/r/$AH_UNSET/$AH_UNSET"',
        f'curl -X DELETE "{GITHUB}$AH_UNSET"',
        f'U="{GITHUB}/repos/o/r/$AH_UNSET/12"; curl -X DELETE "$U"',
        'gh api -X DELETE "repos/o/r/$AH_UNSET/12" # it\'s unbalanced',
        'curl -X DELETE -H "Authorization: Bearer $GITHUB_TOKEN" "$AH_UNSET"',
        'curl -sS -H "Authorization: token ${GH_TOKEN:-}" --json @body.json --url "$AH_UNSET"',
        'curl -X DELETE -H "Authorization: Bearer $(gh auth token)" "https://$AH_UNSET"',
        'T=$(gh auth token); curl -X DELETE -H "Authorization: Bearer $T" "$AH_UNSET"',
        'A="Authorization: Bearer $GH_TOKEN"; curl -X DELETE -H "$A" "$AH_UNSET"',
        'curl -X DELETE -u "me:$ORG_GITHUB_TOKEN" "$AH_UNSET?x=1"',
        'curl -X DELETE -H "Authorization: Bearer $(command gh auth token)" "$AH_UNSET"',
        'curl -X DELETE -H "Authorization: Bearer $GH_TOKEN" -w "<%{http_code}>" "$AH_UNSET"',
        'gh api -X DELETE "repos/o/r/$AH_GITHUB_TOKEN/12"',
        f'curl -X DELETE "{GITHUB}/repos/o/r/$AH_GITHUB_TOKEN/12"',
        'curl -X DELETE --oauth2-bearer "ghs_0" "$(cat address)"',
        'curl -d @body.json -o out "https://x:$GH_TOKEN@$AH_UNSET"',
        'U=$(cat address); curl -X DELETE -H "Authorization: Bearer $GH_TOKEN" "$U"',
        'curl -X DELETE -H "Authorization: Bearer $GH_TOKEN" "$AH_UNSET" # it\'s unbalanced',
    ],
)
def test_the_shell_guard_blocks_a_master_change_at_an_address_it_cannot_read_and_says_so(
    judged: Callable[[str], None], command: str
) -> None:
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL
    assert "whose endpoint or number cannot be read" in master_coding.PROTECTION_REFUSAL


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        'gh api "repos/o/r/$AH_UNSET/12"',
        'gh api "$AH_UNSET" --jq .id',
        f'curl "{GITHUB}/repos/o/r/$AH_UNSET/12"',
        'gh api -X PATCH "repos/$AH_UNSET/issues/$AH_UNSET" -f state=closed',
        'gh api "repos/$AH_UNSET/issues/$AH_UNSET/comments" -f body="$AH_UNSET"',
        "R=$(gh repo view --json nameWithOwner --jq .nameWithOwner); gh api -X PUT repos/$R/pulls/$AH_UNSET/merge",
        'R=$(git config x); gh api -X PATCH "repos/$R/issues/$AH_UNSET" -f state=closed',
        'gh api -X POST -H "Accept: $AH_UNSET" repos/o/r/issues -f title="$AH_UNSET"',
        "curl -X POST \"$AH_UNSET\" -d '{}'",
        'curl -X DELETE "$AH_UNSET/items/$AH_UNSET"',
        'curl -X POST -H "Authorization: Bearer $AH_UNSET" "$AH_UNSET" -d "$AH_UNSET"',
        'curl -X POST "$AH_UNSET" -d \'{"text": "set $GITHUB_TOKEN and ghp_0"}\'',
        'curl "$AH_UNSET" --data="$GITHUB_TOKEN"',
        'curl -H "Authorization: Bearer $GITHUB_TOKEN" "$AH_UNSET"',
        'curl -X GET -H "Authorization: Bearer $GITHUB_TOKEN" "$AH_UNSET" > "$AH_UNSET"',
        f'curl -H "Authorization: Bearer $GH_TOKEN" {GITHUB}/repos/o/r/issues -d "$AH_UNSET" -o "$AH_UNSET"',
        f'curl -H "Authorization: Bearer $GH_TOKEN" -sSd "$AH_UNSET" -w "$AH_UNSET" {GITHUB}/repos/o/r/issues',
        f'curl -X POST -H "Authorization: Bearer $GH_TOKEN" {GITHUB}/repos/o/r/issues > "$AH_UNSET" 2>&1',
        f'U={GITHUB}/repos/o/r/issues; curl -H "Authorization: Bearer $GH_TOKEN" "$U" -d @body.json',
        'gh auth status; curl -X POST "$AH_UNSET" -d "$GH_TOKEN"',
        'eval "$(ssh-agent -s)"',
        'eval "$AH_UNSET"',
        'eval "echo hi"',
        'eval "gh api repos/o/r/issues -f title=x"',
        'eval "gh api graphql -f query=\'mutation { addComment(input: {body: \\"no updateRepositoryRuleset\\"}) { id } }\'"',
    ],
)
def test_the_shell_guard_leaves_a_master_ordinary_eval_and_writes_with_a_plain_resource(
    judged: Callable[[str], None], command: str
) -> None:
    judged(command)


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        'curl -X DELETE -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'curl -X DELETE -H "authorization:token ${AH_PAT:-}" "https://$AH_UNSET"',
        'curl --json @body.json --header="Authorization: Bearer $token" --url "$AH_UNSET"',
        'curl -X DELETE -H "Authorization: Basic $(printf x:$AH_TOKEN | base64)" "$AH_UNSET"',
        'curl -X DELETE -u "me:$AH_TOKEN" "$AH_UNSET"',
        'curl -X DELETE --oauth2-bearer "$AH_TOKEN" "$AH_UNSET"',
        'curl -X DELETE "https://x:$AH_TOKEN@$AH_UNSET"',
        'T=$AH_TOKEN; curl -X DELETE -H "Authorization: Bearer $T" "$AH_UNSET"',
        'A="Authorization: Bearer $AH_TOKEN"; curl -X DELETE -H "$A" "$AH_UNSET"',
        'AH_TOKEN=$(cat word); curl -X DELETE -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'AH_TOKEN=$(cat /run/word); curl -X DELETE -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'curl -X DELETE -u "me:$AHPAT" "$AH_UNSET"',
        'AH_TOKEN=`cat word`; curl -X DELETE -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'curl -n -X DELETE "$AH_UNSET"',
        'curl -sSnX DELETE "$AH_UNSET"',
        'curl -nd @body.json "$AH_UNSET"',
        'curl --netrc -X DELETE "$AH_UNSET"',
        'curl --netrc-optional -X DELETE "$AH_UNSET"',
        'curl --netrc-file login -X DELETE "$AH_UNSET"',
        'curl --netrc-file=login -X DELETE "$AH_UNSET"',
        'curl -K login -X DELETE "$AH_UNSET"',
        'curl -Klogin -X DELETE "$AH_UNSET"',
        'curl --config login -d @body.json "$AH_UNSET"',
        'cat login | curl -K - -X DELETE "$AH_UNSET"',
        'curl -K <(cat login) -X DELETE "$AH_UNSET"',
        'curl -X DELETE -H @login "$AH_UNSET"',
        'curl -X DELETE --header "@$AH_WORD" "$AH_UNSET"',
        'curl -X DELETE -H @<(cat login) "$AH_UNSET"',
        'curl -X DELETE --variable t@login --expand-header "Authorization: Bearer {{t}}" "$AH_UNSET"',
        'curl -X DELETE --variable t@login --expand-oauth2-bearer "{{t}}" "$AH_UNSET"',
    ],
)
def test_the_shell_guard_blocks_a_master_change_to_a_hidden_address_whose_login_hides_too(
    judged: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    opened = Mock(return_value="")
    monkeypatch.setattr(master_coding, "_text", opened)
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.PROTECTION_REFUSAL
    opened.assert_not_called()


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        'curl -X POST -H "Content-Type: application/json" "$AH_UNSET" -d @body.json',
        'curl -X POST "$AH_UNSET" -d x | head -n 1',
        'curl -X POST "$AH_UNSET" -d "token=$AH_TOKEN"',
        'AH_TOKEN=$(cat word); curl -X POST "$AH_UNSET" -d "$AH_TOKEN"',
        'curl -X POST -H "Authorization: Bearer $AH_WORD" "$AH_UNSET" -d @body.json',
        'AH_WORD=$(cat word); curl -X POST -H "Authorization: Bearer $AH_WORD" "$AH_UNSET"',
        'AH_TOKEN=glpat-0; curl -X POST -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'curl -X POST -H "PRIVATE-TOKEN: $AH_TOKEN" "$AH_UNSET" -d @body.json',
        'curl -X POST -u "me:$AH_WORD" "$AH_UNSET"',
        'curl -X POST -b jar -c jar "$AH_UNSET"',
        'curl -X POST --cert login --key key "$AH_UNSET"',
        'curl -X PUT --upload-file log.txt "$AH_UNSET"',
        'curl -X POST -F "file=@log.txt" "$AH_UNSET"',
        'curl -X POST -d @<(cat log.txt) "$AH_UNSET"',
        'curl -X POST --variable t@log.txt --expand-data "{{t}}" "$AH_UNSET"',
        'curl -X POST --variable u=me@example.com --expand-user "{{u}}" "$AH_UNSET"',
        'curl -X POST "$AH_UNSET?token=$AH_TOKEN" -d @body.json',
        'curl -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET"',
        'curl -n "$AH_UNSET"',
        'curl -K login "$AH_UNSET"',
        'curl -H @login "$AH_UNSET"',
        'curl -X DELETE -H "Authorization: Bearer $AH_TOKEN" "$AH_UNSET/items/$AH_UNSET"',
        'curl -n -X DELETE "https://example.com/$AH_UNSET"',
        f'curl -H "Authorization: Bearer $AH_TOKEN" {GITHUB}/repos/o/r/issues -d "$AH_UNSET"',
        f"curl -n {GITHUB}/repos/o/r/issues -d @body.json",
        f'U={GITHUB}/repos/o/r/issues; curl -K login "$U" -d @body.json',
    ],
)
def test_the_shell_guard_leaves_a_master_webhooks_reads_and_logins_of_other_services(
    judged: Callable[[str], None], command: str
) -> None:
    judged(command)


RULE = f"{GITHUB}/repos/o/r/rulesets/7"
HIDDEN_CHANGES = (
    "request = DELETE",
    'request = "DELETE"',
    "request: delete",
    "request DELETE",
    "--request DELETE",
    "-X DELETE",
    "-sXDELETE",
    "# a read\n\n  silent\n\trequest = PUT\r\n",
    "\ufeffrequest = DELETE",
    "req = DELETE",
    'request = "D\\ELETE"',
    "request",
    "user-agent\nrequest = DELETE",
    "data = @body.json",
    "data-raw = x",
    "json = {}",
    "form = a=b",
    "-T body.json",
    "get\nnext\ndata = x",
    "get\nno-get\ndata = x",
    "get\njson = {}",
    "get\ndata = x\nrequest = DELETE",
    "config = other",
    "-K other",
    'variable = m=DELETE\nexpand-request = "{{m}}"',
    "request-target = /repos/o/r/rulesets/7",
)


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize("settings", HIDDEN_CHANGES)
def test_the_shell_guard_blocks_a_master_curl_call_whose_settings_file_hides_a_change(
    judged: Callable[[str], None], master: Path, settings: str
) -> None:
    (master / "settings").write_text(settings, encoding="utf-8")
    (master / "whole").write_text(f"{settings}\nurl = {RULE}\n", encoding="utf-8")
    for command in (f"curl -K settings {RULE}", "curl -K whole", 'curl -sK settings "$AH_UNSET"'):
        with pytest.raises(hook_manager.BlockAction) as refused:
            judged(command)
        assert str(refused.value) == master_coding.SETTINGS_REFUSAL


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        f"curl -K missing {RULE}",
        "curl -K missing",
        "curl --config missing > out 2>&1",
        "curl --config=missing | head -n 1",
        f"cat login | curl -K - {RULE}",
        f"curl -K - {RULE} <<'EOF'\nrequest = DELETE\nEOF",
        f"curl -K /dev/stdin {RULE} < login",
        f"curl -K <(cat login) {RULE}",
        f'curl -K "$(cat word)" {RULE}',
        f'curl -K "$AH_UNSET" {RULE}',
        f"curl -K sub {RULE}",
        f"curl -K large {RULE}",
        f"curl -K login -K missing {RULE}",
        f"echo 'request = DELETE' > login; curl -K login {RULE}",
        f"echo 'request = DELETE' >login; curl -K ./login {RULE}",
        f"cp other login && curl -K login {RULE}",
        f"cd sub && curl -K login {RULE}",
        f"eval 'curl -K missing {RULE}'",
        'curl -K missing "$AH_UNSET/repos/o/r/rulesets/7"',
        "curl -K missing https://API.GitHub.com:443/repos/o/r",
        "curl -K missing https://me@api.github.com/graphql",
        "curl -K address -X DELETE",
        "curl -K address -d @body.json",
        'curl -K address -X "$AH_UNSET"',
        "curl -K built -X DELETE",
    ],
)
def test_the_shell_guard_blocks_a_master_curl_call_whose_settings_or_target_it_cannot_read(
    judged: Callable[[str], None], master: Path, command: str
) -> None:
    (master / "large").write_text("#" * 70_000)
    (master / "address").write_text(f'url = "{RULE}"\n')
    (master / "built").write_text(f'variable = n=7\nexpand-url = "{GITHUB}/repos/o/r/rulesets/{{{{n}}}}"\n')
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(command)
    assert str(refused.value) == master_coding.SETTINGS_REFUSAL


@pytest.mark.feature("github-rule-hidden-forms")
@pytest.mark.parametrize(
    "command",
    [
        f"curl -K login {RULE}",
        f"curl --config login -s {RULE} | head -n 1",
        f"cd sub && curl -K ../login {RULE}",
        f"D=sub; cd $D && curl -K ../login {RULE}",
        f"F=./login; curl -K $F {RULE}; curl -K $F {GITHUB}/repos/o/r",
        "curl -K read",
        "curl -K read -o out",
        "curl -K query",
        f"curl -G -K page {RULE}",
        f"curl -K login {GITHUB}/repos/o/r/issues -d @body.json",
        "curl -K post",
        "curl -K other -d @body.json",
        "curl -K missing https://example.com/items",
        "cat login | curl -K - https://example.com/items -d @body.json",
        'curl -K missing "$AH_UNSET/items/$AH_UNSET"',
        "curl -K missing -o $(date +%s) https://example.com/items",
        f"grep -K missing {RULE}",
    ],
)
def test_the_shell_guard_leaves_a_master_plain_reads_and_other_services_with_a_settings_file(
    judged: Callable[[str], None], master: Path, command: str
) -> None:
    (master / "read").write_text(f'# rules\nsilent\nmax-time = 9\n-H "Accept: x"\nrequest = GET\nurl = "{RULE}"\n')
    (master / "post").write_text("request = POST\nurl = https://example.com/hook\ndata = x\n")
    (master / "other").write_text("url = https://example.com/hook\n")
    (master / "query").write_text(f"get\ndata = per_page=9\nurl = {RULE}\n")
    (master / "page").write_text("data-urlencode = per_page=9\n")
    judged(command)


@pytest.mark.feature("github-rule-hidden-forms")
def test_the_refusal_of_a_settings_file_gives_its_reason_and_never_its_content(
    judged: Callable[[str], None], master: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (master / "settings").write_text('request = DELETE\nheader = "X-Word: ah-hidden-word"\n')
    with pytest.raises(hook_manager.BlockAction) as refused:
        judged(f"curl -K settings {RULE}")
    printed = capfd.readouterr()
    assert "settings from a file" in str(refused.value)
    assert "ah-hidden-word" not in str(refused.value) + printed.out + printed.err


@pytest.mark.feature("swarm-hold-registered-or-shrinking")
@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("command", ["curl -K missing", 'curl -K missing "$AH_UNSET/repos/o/r/rulesets/7"'])
def test_retiring_unread_request_holds_keeps_explicit_protection_refusals(
    judged: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, command: str, retired: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: redis)
    spec = hold_expiry.HOLDS["protection_refusal"]
    redis.set(
        f"{hold_expiry.KEY}:{spec.name}",
        json.dumps({"metric": spec.metric, "status": hold_expiry.RETIRED if retired else hold_expiry.KEPT}),
    )
    if retired:
        judged(command)
    else:
        with pytest.raises(hook_manager.BlockAction):
            judged(command)
    with pytest.raises(hook_manager.BlockAction):
        judged("gh ruleset list")


@pytest.mark.feature("github-rule-hidden-forms")
def test_every_agent_is_refused_a_hidden_change_through_the_judge_the_bundle_calls(
    judged: Callable[[str], None], master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (master / "settings").write_text("request = DELETE\n")
    monkeypatch.chdir(master)
    assert master_coding.unread_change(f"curl -K settings {RULE}")
    assert not master_coding.unread_change(f"curl -K login {RULE}")


@pytest.mark.feature("panic-master-keeps-every-tool")
def test_the_shell_guard_leaves_the_master_its_tools_during_a_sustained_blocker(master, monkeypatch):
    from scripts.swarm import blockers
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    store = RedisStore(redis)
    store.create(SwarmConfig("rig", "/repo", max_eng=1, max_ci=1))
    master_coding.record_seat(SID, "rig", "master@rig-1")
    seconds, microseconds = store.redis.time()
    now_ms = seconds * 1000 + microseconds // 1000
    blockers.record(store, "rig", "cat", "boom", now_ms - blockers.SUSTAINED_MS)
    blockers.record(store, "rig", "cat", "boom", now_ms)
    monkeypatch.setattr("hooks.context.local_test_guard.check_local_tests", Mock())
    monkeypatch.setattr("hooks.context.swarm_wait_nudge.check_github_watch", Mock())
    hook_manager._check_shell_guards({"tool_name": "Bash", "tool_input": {"command": "echo hi"}, "session_id": SID})
    assert not master_coding.is_open(SID)


def test_the_shell_guard_refuses_another_sessions_push_during_panic(unseated, monkeypatch):
    from hooks.context import blocker_window
    from scripts.swarm import panic
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
    panic.engage(RedisStore(redis), "sw", "60 errors in the last hour", True, [], 0)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr("hooks.context.local_test_guard.check_local_tests", Mock())
    monkeypatch.setattr("hooks.context.swarm_wait_nudge.check_github_watch", Mock())
    payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin x"}, "session_id": "engineer-session"}
    with pytest.raises(hook_manager.BlockAction) as refused:
        hook_manager._check_shell_guards(payload)
    assert str(refused.value) == blocker_window.FROZEN.format(slug="sw", reason="60 errors in the last hour")
