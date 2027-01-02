import io
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import github_app_cli

pytestmark = pytest.mark.unit


def test_app_mode_defaults_to_the_shared_in_memory_cache(monkeypatch):
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "pem")
    monkeypatch.setattr(github_app_cli, "_AUTH", None)
    auth = Mock()
    auth.get_token.side_effect = ["fixture", "renewed"]
    factory = Mock(return_value=auth)
    monkeypatch.setattr(github_app_cli, "GitHubAppAuth", factory)
    assert github_app_cli.token() == "fixture"
    assert github_app_cli.token() == "renewed"
    factory.assert_called_once_with()
    assert auth.get_token.call_count == 2


@pytest.mark.parametrize("mode,expected", [("token", github_app_cli.GitAuthRefused), ("other", ValueError)])
def test_empty_selected_token_and_unknown_mode_are_refused(monkeypatch, mode, expected):
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", mode)
    monkeypatch.setenv("GITHUB_TOKEN", "")
    with pytest.raises(expected):
        github_app_cli.token()


def test_process_environment_overrides_stored_helpers_and_preserves_existing_git_settings(monkeypatch):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.bare")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")
    env = github_app_cli.environment()
    assert env["GH_TOKEN"] == env["GITHUB_TOKEN"] == "fixture"
    assert env["AGENTIHOOKS_GITHUB_AUTH_READY"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "core.bare"
    assert env["GIT_CONFIG_VALUE_0"] == "false"
    assert env["GIT_CONFIG_KEY_1"] == env["GIT_CONFIG_KEY_2"] == "credential.https://github.com.helper"
    assert env["GIT_CONFIG_VALUE_1"] == ""
    assert env["GIT_CONFIG_VALUE_2"] == f"!{github_app_cli.sys.executable} -P -m scripts.github_app_cli credential"


def test_cli_token_prints_only_the_selected_token(monkeypatch, capsys):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    assert github_app_cli.main(["token"]) == 0
    assert capsys.readouterr() == ("fixture\n", "")


def test_cli_helper_dispatches_git_protocol_to_standard_streams(monkeypatch, capsys):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    monkeypatch.setattr(github_app_cli.sys, "stdin", io.StringIO("protocol=https\nhost=github.com\n\n"))
    assert github_app_cli.main(["credential", "get"]) == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == ["username=x-access-token", "password=fixture", ""]
    assert output.err == ""


@pytest.mark.parametrize(
    "error", [KeyError, ValueError, github_app_cli.jwt.PyJWTError, github_app_cli.requests.RequestException]
)
def test_cli_refusals_never_print_error_details(monkeypatch, capsys, error):
    monkeypatch.setattr(github_app_cli, "token", Mock(side_effect=error("private fixture")))
    assert github_app_cli.main(["token"]) == 1
    assert capsys.readouterr() == ("", github_app_cli.REFUSED + "\n")


@pytest.mark.parametrize("arguments", [[], ["other"], ["credential", "other"], ["exec"]])
def test_cli_refuses_missing_commands_and_unknown_operations(arguments, capsys):
    with pytest.raises(SystemExit) as refused:
        github_app_cli.main(arguments)
    assert refused.value.code == 2
    assert capsys.readouterr().out == ""


def test_cli_is_registered_through_the_standard_delegate():
    from scripts.cli_delegates import delegated_cli

    assert delegated_cli(["github-app", "token"]) is github_app_cli.main


def test_empty_selected_token_reports_only_the_fixed_refusal(monkeypatch):
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "token")
    monkeypatch.setenv("GITHUB_TOKEN", "")
    with pytest.raises(github_app_cli.GitAuthRefused) as refused:
        github_app_cli.token()
    assert str(refused.value) == github_app_cli.REFUSED


def test_unknown_mode_names_the_two_valid_modes(monkeypatch):
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "other")
    with pytest.raises(ValueError) as refused:
        github_app_cli.token()
    assert str(refused.value) == "GitHub authentication mode must be token or app"


def helper_output(monkeypatch, request_text):
    mint = Mock(return_value="fixture")
    monkeypatch.setattr(github_app_cli, "token", mint)
    output = io.StringIO()
    assert github_app_cli.credential("get", io.StringIO(request_text), output) == 0
    return output.getvalue(), mint


@pytest.mark.parametrize(
    "request_text",
    [
        "protocol=https\nhost=github.com \n\n",
        "protocol=https\nhost=github.comX\n\n",
        "protocol=https\nhost=github.com\nhost=github.com=evil\n\n",
    ],
)
def test_credential_helper_matches_exact_host_values_only(monkeypatch, request_text):
    output, mint = helper_output(monkeypatch, request_text)
    assert output == ""
    mint.assert_not_called()


def test_credential_helper_accepts_values_that_contain_equals(monkeypatch):
    plain, _ = helper_output(monkeypatch, "protocol=https\nhost=github.com\n\n")
    extra, _ = helper_output(monkeypatch, "protocol=https\nhost=github.com\nwwwauth[]=Basic realm=GitHub\n\n")
    assert plain.startswith("username=x-access-token\n")
    assert extra == plain


@pytest.mark.parametrize("operation", ["store", "erase"])
def test_cli_helper_accepts_store_and_erase_without_output(monkeypatch, capsys, operation):
    mint = Mock(return_value="fixture")
    monkeypatch.setattr(github_app_cli, "token", mint)
    monkeypatch.setattr(github_app_cli.sys, "stdin", io.StringIO("protocol=https\nhost=github.com\n\n"))
    assert github_app_cli.main(["credential", operation]) == 0
    assert capsys.readouterr() == ("", "")
    mint.assert_not_called()


def test_cli_help_describes_each_command(capsys):
    with pytest.raises(SystemExit) as shown:
        github_app_cli.main(["--help"])
    assert shown.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    for text in (
        "Use GitHub App installation credentials without saving tokens",
        "Print a current installation token for scripts",
        "Git HTTPS credential helper",
        "Refresh GitHub credentials and execute a process",
    ):
        assert text in out


def test_exec_without_a_command_names_the_missing_command(capsys):
    with pytest.raises(SystemExit):
        github_app_cli.main(["exec"])
    assert capsys.readouterr().err.rstrip().endswith("error: exec requires a command")


def test_sessions_without_the_app_key_read_the_refreshed_token_file(monkeypatch, tmp_path):
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    factory = Mock()
    monkeypatch.setattr(github_app_cli, "GitHubAppAuth", factory)
    (tmp_path / "github-token").write_text("fixture\n")
    assert github_app_cli.token() == "fixture"
    factory.assert_not_called()


def test_token_file_defaults_to_the_agentihooks_home(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    monkeypatch.setattr(github_app_cli.Path, "home", Mock(return_value=tmp_path))
    assert github_app_cli.token_file() == tmp_path / ".agentihooks" / "github-token"


def test_an_empty_token_file_is_refused(monkeypatch, tmp_path):
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    (tmp_path / "github-token").write_text("\n")
    with pytest.raises(github_app_cli.GitAuthRefused) as refused:
        github_app_cli.token()
    assert str(refused.value) == github_app_cli.REFUSED


def test_a_missing_token_file_is_a_quiet_refusal(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("HIVE_GITHUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    assert github_app_cli.main(["token"]) == 1
    assert capsys.readouterr() == ("", github_app_cli.REFUSED + "\n")


def renewal(monkeypatch, tmp_path, mode="app", key=True):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", mode)
    if key:
        monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "pem")
    else:
        monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    monkeypatch.setattr(github_app_cli, "_AUTH", Mock(get_token=Mock(return_value="cached")))
    mint = Mock(return_value="fresh")
    factory = Mock(return_value=Mock(get_token=mint))
    monkeypatch.setattr(github_app_cli, "GitHubAppAuth", factory)
    return tmp_path / "github-token", mint


def test_renewal_rewrites_the_private_token_file_once_thirty_minutes_pass(monkeypatch, tmp_path):
    path, mint = renewal(monkeypatch, tmp_path)
    assert github_app_cli.renew(100.0, 100.0 + github_app_cli.RENEW_SECONDS - 1) == 100.0
    mint.assert_not_called()
    assert github_app_cli.renew(100.0, 100.0 + github_app_cli.RENEW_SECONDS) == 100.0 + github_app_cli.RENEW_SECONDS
    assert path.read_text() == "fresh\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not path.with_name("github-token.next").exists()


@pytest.mark.parametrize("mode,key", [("token", True), ("app", False)])
def test_renewal_needs_app_mode_and_the_app_key(monkeypatch, tmp_path, mode, key):
    path, mint = renewal(monkeypatch, tmp_path, mode, key)
    assert github_app_cli.renew(0.0, 99999.0) == 0.0
    mint.assert_not_called()
    assert not path.exists()


def test_a_failed_renewal_keeps_the_old_file_and_retries(monkeypatch, tmp_path):
    path, mint = renewal(monkeypatch, tmp_path)
    path.write_text("old\n")
    mint.side_effect = github_app_cli.GitAuthRefused(github_app_cli.REFUSED)
    assert github_app_cli.renew(0.0, 99999.0) == 0.0
    assert path.read_text() == "old\n"


def gh_exec(monkeypatch, remaining, arguments, command="/usr/bin/gh", get=None):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    reply = Mock(
        headers={
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Limit": "5000",
            "X-RateLimit-Reset": "1793160000",
        }
    )
    read = get or Mock(return_value=reply)
    monkeypatch.setattr(github_app_cli.requests, "get", read)
    execute = Mock()
    monkeypatch.setattr(github_app_cli.os, "execvpe", execute)
    return github_app_cli.main(["exec", command, *arguments]), read, execute


def test_exec_accepts_the_command_delimiter(monkeypatch):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    execute = Mock()
    monkeypatch.setattr(github_app_cli.os, "execvpe", execute)
    assert github_app_cli.main(["exec", "--", "/bin/true"]) == 0
    assert execute.call_args.args[:2] == ("/bin/true", ["/bin/true"])


def test_exec_missing_command_is_not_reported_as_credentials_failure(monkeypatch, capsys):
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    monkeypatch.setattr(github_app_cli.os, "execvpe", Mock(side_effect=FileNotFoundError("private detail")))
    assert github_app_cli.main(["exec", "missing"]) == 127
    assert capsys.readouterr().err == "GitHub credential wrapper could not execute the command\n"


READS = [
    ["api", "repos/{owner}/{repo}/actions/artifacts?name=flake-budget&per_page=100"],
    ["api", "--paginate", "repos/o/r/actions/runs"],
    ["api", "-X", "GET", "search/issues", "-f", "q=repo:o/r"],
    ["api", "--method=get", "repos/o/r/pulls"],
    ["api", "graphql", "-f", "query=query { viewer { login } }"],
    ["api", "graphql", "-f", 'query=query { user(login: "a@b.c") { id } }'],
    ["api", "graphql", "-f", 'query=query { search(query: "mutation", type: ISSUE) { issueCount } }'],
    ["run", "list"],
    ["run", "download", "123"],
    ["pr", "view", "8"],
    ["pr", "checks", "8"],
    ["search", "prs", "flaky"],
    ["api", "-XGET", "repos/o/r/actions/artifacts/1/zip"],
    ["api", "repos/o/r/pulls", "-X"],
]
WRITES = [
    ["pr", "merge", "8", "--squash"],
    ["pr", "create", "--base", "dev"],
    ["api", "-X", "POST", "repos/o/r/actions/jobs/1/rerun"],
    ["api", "--method", "PUT", "repos/o/r/pulls/8/merge"],
    ["api", "repos/o/r/issues/8/comments", "-f", "body=done"],
    ["api", "repos/o/r/dispatches", "--input", "body.json"],
    ["api", "graphql", "-f", "query=mutation { enqueuePullRequest(input: {}) { clientMutationId } }"],
    ["api", "-XPOST", "repos/o/r/actions/jobs/1/rerun"],
    ["api", "-fbody=done", "repos/o/r/issues/8/comments"],
    ["api", "graphql", "-F", "query=@enqueue.graphql"],
    ["api", "graphql", "--input", "enqueue.json"],
    ["workflow", "run", "publish-pypi.yml"],
    ["api", "repos/o/r/actions/jobs/1/rerun", "-X", "POST"],
    ["api", "--method=POST", "repos/o/r/actions/jobs/1/rerun"],
    ["api", "graphql", "-f", "query= mutation { enqueuePullRequest(input: {}) { clientMutationId } }"],
    ["api", "graphql", "-f", 'query=mutation { addComment(input: {body: "a=b=c"}) { clientMutationId } }'],
]
UNCHECKED = [
    *WRITES,
    ["api", "rate_limit"],
    ["api", "/rate_limit"],
    ["auth", "status"],
    ["config", "list"],
    ["pr"],
    [],
]


@pytest.mark.parametrize("arguments", READS)
def test_a_read_below_the_reserve_is_refused_naming_the_reset(monkeypatch, capsys, arguments):
    status, read, execute = gh_exec(monkeypatch, 999, arguments)
    assert status == 3
    execute.assert_not_called()
    read.assert_called_once_with(
        "https://api.github.com/installation/repositories?per_page=1",
        headers={"Authorization": "Bearer fixture", "Accept": "application/vnd.github+json"},
        timeout=10,
    )
    assert capsys.readouterr().err == (
        "GitHub read refused: the shared App limit has 999 of 5000 calls left, below the reserve of 1000 kept for "
        "launches, queueing and merges; reads resume after the reset at 2026-10-28T04:00:00Z\n"
    )


@pytest.mark.parametrize("arguments", READS)
def test_a_read_at_the_reserve_runs(monkeypatch, arguments):
    status, _, execute = gh_exec(monkeypatch, 1000, arguments)
    assert status == 0
    execute.assert_called_once()
    assert execute.call_args.args[1] == ["/usr/bin/gh", *arguments]


@pytest.mark.parametrize("arguments", UNCHECKED)
def test_writes_and_local_commands_run_below_the_reserve_without_a_budget_read(monkeypatch, arguments):
    status, read, execute = gh_exec(monkeypatch, 0, arguments)
    assert status == 0
    read.assert_not_called()
    execute.assert_called_once()


def test_other_commands_never_read_the_budget(monkeypatch):
    status, read, execute = gh_exec(monkeypatch, 0, ["run", "list"], command="bash")
    assert status == 0
    read.assert_not_called()
    execute.assert_called_once()


def test_the_reserve_is_set_by_environment(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_GITHUB_READ_RESERVE", "50")
    assert gh_exec(monkeypatch, 50, ["run", "list"])[0] == 0
    assert gh_exec(monkeypatch, 49, ["run", "list"])[0] == 3


def test_the_reset_time_is_named_in_utc_whatever_the_local_zone(monkeypatch, capsys):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        gh_exec(monkeypatch, 0, ["run", "list"])
    finally:
        monkeypatch.undo()
        time.tzset()
    assert capsys.readouterr().err.endswith("reset at 2026-10-28T04:00:00Z\n")


@pytest.mark.parametrize("failure", ["error", "headers"])
def test_an_unreadable_budget_lets_the_read_run(monkeypatch, failure):
    unreadable = (
        Mock(side_effect=github_app_cli.requests.ConnectionError("down"))
        if failure == "error"
        else Mock(return_value=Mock(headers={}))
    )
    status, read, execute = gh_exec(monkeypatch, 0, ["run", "list"], get=unreadable)
    assert status == 0
    read.assert_called_once()
    execute.assert_called_once()


def _budget(monkeypatch: pytest.MonkeyPatch, remaining: int) -> Mock:
    """Answer the reserve's rate limit read with the remaining calls given."""
    reply = Mock(
        headers={"X-RateLimit-Remaining": str(remaining), "X-RateLimit-Limit": "5000", "X-RateLimit-Reset": "1"}
    )
    read = Mock(return_value=reply)
    monkeypatch.setattr(github_app_cli.requests, "get", read)
    return read


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """An executable system client, whatever the test host has installed."""
    assert github_app_cli.CLIENT == "/usr/bin/gh"
    path = tmp_path / "gh"
    path.touch()
    path.chmod(0o755)
    monkeypatch.setattr(github_app_cli, "CLIENT", str(path))
    return str(path)


@pytest.mark.feature("controller-gh-token-in-process")
def test_signed_runs_the_wrapped_client_on_the_process_token_over_the_caller_environment(
    monkeypatch: pytest.MonkeyPatch, client: str
) -> None:
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    monkeypatch.setenv("AGENTIHOOKS_SIGNED_PROBE", "outer")
    read = _budget(monkeypatch, 5000)
    found = github_app_cli.signed(["gh", "pr", "view", "8"], {"GH_REPO": "o/r"})
    assert found is not None
    command, env = found
    assert command == [client, "pr", "view", "8"]
    assert env["GH_REPO"] == "o/r"
    assert env["GH_TOKEN"] == env["GITHUB_TOKEN"] == "fixture"
    assert env["AGENTIHOOKS_GITHUB_AUTH_READY"] == "1"
    assert "AGENTIHOOKS_SIGNED_PROBE" not in env
    assert read.call_args.kwargs["headers"]["Authorization"] == "Bearer fixture"


@pytest.mark.feature("controller-gh-token-in-process")
def test_signed_leaves_a_read_below_the_reserve_to_the_wrapper(monkeypatch: pytest.MonkeyPatch, client: str) -> None:
    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    _budget(monkeypatch, 10)
    assert github_app_cli.signed(["gh", "pr", "view", "8"], {}) is None
    write = github_app_cli.signed(["gh", "api", "-X", "POST", "repos/o/r/issues"], {})
    assert write is not None
    assert write[0] == [client, "api", "-X", "POST", "repos/o/r/issues"]


@pytest.mark.feature("controller-gh-token-in-process")
@pytest.mark.parametrize(
    "failure",
    [
        github_app_cli.GitAuthRefused(github_app_cli.REFUSED),
        KeyError("GITHUB_APP_ID"),
        OSError("unreadable"),
        github_app_cli.jwt.InvalidKeyError("bad key"),
        github_app_cli.requests.ConnectionError("down"),
    ],
    ids=["refused", "missing-setting", "os-error", "bad-key", "network"],
)
def test_signed_leaves_a_token_the_process_cannot_mint_to_the_wrapper(
    monkeypatch: pytest.MonkeyPatch, client: str, failure: Exception
) -> None:
    monkeypatch.setattr(github_app_cli, "token", Mock(side_effect=failure))
    read = _budget(monkeypatch, 5000)
    assert github_app_cli.signed(["gh", "pr", "view", "8"], {}) is None
    read.assert_not_called()


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_agent_diagnostic_reads_stop_at_three_hundred_and_internal_readers_still_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@fixture")
    monkeypatch.delenv("AGENTIHOOKS_GITHUB_READER", raising=False)
    monkeypatch.setattr(github_app_cli, "environment", lambda: {"GH_TOKEN": "fixture"})
    monkeypatch.setattr(github_app_cli, "reserve_refusal", lambda *args: None)
    execute = Mock()
    monkeypatch.setattr(github_app_cli.os, "execvpe", execute)
    command = ["exec", "gh", "api", "repos/owner/repo/actions/runs/42/jobs"]
    for _ in range(300):
        assert github_app_cli.main(command) == 0
    assert github_app_cli.main(command) == 3
    assert execute.call_count == 300
    refusal = capsys.readouterr().err
    assert "300" in refusal and "engineer@fixture" in refusal
    assert "github-app read" in refusal and "UTC" in refusal
    monkeypatch.setenv("AGENTIHOOKS_GITHUB_READER", "wait.declared")
    assert github_app_cli.main(command) == 0
    assert execute.call_count == 301


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_wrapper_keeps_the_agent_as_the_audited_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import github_reads

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@fixture")
    monkeypatch.delenv("AGENTIHOOKS_GITHUB_READER", raising=False)
    monkeypatch.setattr(github_app_cli, "environment", lambda: {"GH_TOKEN": "fixture"})
    monkeypatch.setattr(github_app_cli, "reserve_refusal", lambda *args: None)
    readers: list[str | None] = []
    monkeypatch.setattr(github_app_cli.os, "execvpe", lambda *args: readers.append(github_reads.CALLER.get(None)))
    assert github_app_cli.main(["exec", "gh", "api", "repos/owner/repo"]) == 0
    assert readers == ["agent.engineer@fixture"]


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_the_reserve_samples_a_real_answer_instead_of_the_quota_page(monkeypatch: pytest.MonkeyPatch) -> None:
    read = _budget(monkeypatch, 0)
    assert github_app_cli.budget("fixture") == (0, 5000, 1)
    assert read.call_args.args[0] == "https://api.github.com/installation/repositories?per_page=1"


@pytest.mark.feature("github-refusal-headers-and-diagnostic-ceiling")
def test_a_cached_real_reserve_refusal_ends_at_its_named_reset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [1000.0]
    monkeypatch.setattr(github_app_cli.time, "time", lambda: now[0])
    replies = [
        Mock(headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "6300", "X-RateLimit-Reset": "1120"}),
        Mock(headers={"X-RateLimit-Remaining": "6299", "X-RateLimit-Limit": "6300", "X-RateLimit-Reset": "4720"}),
    ]
    read = Mock(side_effect=replies)
    monkeypatch.setattr(github_app_cli.requests, "get", read)
    assert github_app_cli.reserve_refusal(["gh", "api", "repos/o/r"], "fixture") is not None
    now[0] = 1119
    assert github_app_cli.reserve_refusal(["gh", "api", "repos/o/r"], "fixture") is not None
    assert read.call_count == 1
    now[0] = 1120
    assert github_app_cli.reserve_refusal(["gh", "api", "repos/o/r"], "fixture") is None
    assert read.call_count == 2
