import io
from unittest.mock import Mock

import pytest

OUTSIDE = "GitHub answered 201 with a token outside that scope"


def app(monkeypatch):
    from scripts import github_app

    monkeypatch.setenv("GITHUB_APP_ID", "123")
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "456")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "fixture")
    clock = Mock(return_value=1893456000)
    monkeypatch.setattr(github_app.time, "time", clock)
    signed = Mock(return_value="fixture")
    monkeypatch.setattr(github_app.jwt, "encode", signed)
    post = Mock(
        return_value=Mock(
            status_code=201,
            json=Mock(
                return_value={
                    "token": "fixture",
                    "expires_at": "2030-01-01T01:00:00Z",
                }
            ),
            headers={},
            text="",
        )
    )
    monkeypatch.setattr(github_app.requests, "post", post)
    return github_app, clock, signed, post


def test_installation_tokens_use_the_agenticore_exchange_and_cache_until_five_minutes_early(monkeypatch):
    module, clock, signed, post = app(monkeypatch)
    auth = module.GitHubAppAuth()
    assert auth.get_token() == "fixture"
    signed.assert_called_once_with({"iat": 1893455940, "exp": 1893456600, "iss": "123"}, "fixture", algorithm="RS256")
    post.assert_called_once_with(
        "https://api.github.com/app/installations/456/access_tokens",
        headers={"Authorization": "Bearer fixture"},
        json={},
        timeout=10,
    )
    clock.return_value += 3299
    assert auth.get_token() == "fixture"
    assert post.call_count == 1
    clock.return_value += 1
    post.return_value.json.return_value = {"token": "renewed", "expires_at": "2030-01-01T02:00:00Z"}
    assert auth.get_token() == "renewed"
    assert post.call_count == 2


def test_refused_refresh_never_returns_the_expiring_token(monkeypatch):
    module, clock, _, post = app(monkeypatch)
    auth = module.GitHubAppAuth()
    assert auth.get_token() == "fixture"
    clock.return_value += 3300
    post.return_value.status_code = 401
    with pytest.raises(module.GitAuthRefused):
        auth.get_token()


def test_worker_and_general_consumers_share_the_same_minting_class():
    from scripts import github_app
    from scripts.swarm_v2.worker import git_auth

    assert git_auth.GitHubAppAuth is github_app.GitHubAppAuth


def test_credential_helper_emits_only_for_github_https_and_never_handles_store(monkeypatch):
    from scripts import github_app_cli

    mint = Mock(return_value="fixture")
    monkeypatch.setattr(github_app_cli, "token", mint)
    output = io.StringIO()
    assert github_app_cli.credential("get", io.StringIO("protocol=https\nhost=github.com\n\n"), output) == 0
    assert output.getvalue().splitlines() == ["username=x-access-token", "password=fixture", ""]
    for operation, request in (
        ("store", "protocol=https\nhost=github.com\n\n"),
        ("erase", ""),
        ("get", "protocol=http\nhost=github.com\n\n"),
        ("get", "protocol=https\nhost=elsewhere.example\n\n"),
    ):
        output = io.StringIO()
        assert github_app_cli.credential(operation, io.StringIO(request), output) == 0
        assert output.getvalue() == ""
    mint.assert_called_once_with()


def test_token_mode_is_explicit_and_app_failure_never_falls_back(monkeypatch, tmp_path):
    from scripts import github_app_cli

    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "token")
    monkeypatch.setenv("GITHUB_TOKEN", "fixture")
    assert github_app_cli.token() == "fixture"
    monkeypatch.setenv("HIVE_GITHUB_AUTH_MODE", "app")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv("GITHUB_APP_PRIVATE_KEY", raising=False)
    with pytest.raises(FileNotFoundError):
        github_app_cli.token()


def test_exec_refreshes_environment_without_putting_a_token_in_arguments(monkeypatch):
    from scripts import github_app_cli

    monkeypatch.setattr(github_app_cli, "token", Mock(return_value="fixture"))
    execute = Mock()
    monkeypatch.setattr(github_app_cli.os, "execvpe", execute)
    assert github_app_cli.main(["exec", "fixture-command", "argument"]) == 0
    program, arguments, env = execute.call_args.args
    assert program == "fixture-command"
    assert arguments == ["fixture-command", "argument"]
    assert env["GH_TOKEN"] == env["GITHUB_TOKEN"] == "fixture"
    assert env["AGENTIHOOKS_GITHUB_AUTH_READY"] == "1"


def scoped(monkeypatch, permissions, repositories):
    module, _, _, post = app(monkeypatch)
    post.return_value.json.return_value = {
        "token": "scoped",
        "expires_at": "2030-01-01T01:00:00Z",
        "permissions": permissions,
        "repositories": [{"full_name": name} for name in repositories],
    }
    return module, post


def test_project_tokens_request_and_verify_only_contents_write_on_that_repository(monkeypatch):
    module, post = scoped(monkeypatch, {"contents": "write", "metadata": "read"}, ["Example/Private"])
    auth = module.GitHubAppAuth("github.com/Example/Private")
    assert auth.project == "github.com/example/private"
    assert auth.get_token() == "scoped"
    assert post.call_args.kwargs["json"] == {"repositories": ["private"], "permissions": {"contents": "write"}}


@pytest.mark.parametrize(
    "permissions,repositories",
    [
        ({"contents": "read"}, ["example/private"]),
        ({}, ["example/private"]),
        ({"contents": "write"}, ["example/other"]),
        ({"contents": "write"}, ["example/private", "example/other"]),
        ({"contents": "write"}, []),
    ],
)
def test_project_tokens_outside_the_requested_scope_are_refused(
    monkeypatch: pytest.MonkeyPatch, permissions: dict[str, str], repositories: list[str]
) -> None:
    module, _ = scoped(monkeypatch, permissions, repositories)
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth("github.com/example/private").get_token()
    assert str(refused.value) == f"GitHub App cannot supply scoped contents write credentials: {OUTSIDE}"
    assert refused.value.status_code is None


def test_rejected_exchange_reports_only_the_requested_scope_and_the_answer_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, _, _, post = app(monkeypatch)
    post.return_value.status_code = 403
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth().get_token()
    assert str(refused.value) == "GitHub App cannot supply installation credentials: GitHub answered 403"


@pytest.mark.feature("lab-token-mint-status")
@pytest.mark.parametrize("status", [403, 499, 500, 599])
def test_rejected_exchange_preserves_the_http_status_and_names_it_in_its_message(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    module, _, _, post = app(monkeypatch)
    post.return_value.status_code = status
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth().get_token()
    assert refused.value.status_code == status
    assert str(refused.value) == f"GitHub App cannot supply installation credentials: GitHub answered {status}"


@pytest.mark.feature("lab-token-mint-status")
def test_a_refusal_without_an_http_status_keeps_its_message() -> None:
    from scripts.github_app import REFUSED, GitAuthRefused

    refused = GitAuthRefused(REFUSED)
    assert refused.status_code is None
    assert str(refused) == REFUSED


def test_permission_tokens_request_only_those_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    module, post = scoped(monkeypatch, {"checks": "write", "metadata": "read"}, [])
    requested = {"checks": "write"}
    auth = module.GitHubAppAuth(permissions=requested)
    requested["contents"] = "write"
    assert auth.get_token() == "scoped"
    assert post.call_args.kwargs["json"] == {"permissions": {"checks": "write"}}


def test_project_permission_tokens_name_the_repository_and_only_those_permissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module, post = scoped(monkeypatch, {"checks": "write", "metadata": "read"}, ["Example/Private"])
    auth = module.GitHubAppAuth("github.com/example/private", permissions={"checks": "write"})
    assert auth.get_token() == "scoped"
    assert post.call_args.kwargs["json"] == {"repositories": ["private"], "permissions": {"checks": "write"}}


@pytest.mark.parametrize("permissions", [{"checks": "read"}, {}, {"contents": "write"}, {"metadata": "read"}])
def test_permission_tokens_without_the_requested_grant_are_refused(
    monkeypatch: pytest.MonkeyPatch, permissions: dict[str, str]
) -> None:
    module, _ = scoped(monkeypatch, permissions, [])
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth(permissions={"checks": "write"}).get_token()
    assert str(refused.value) == f"GitHub App cannot supply scoped checks write credentials: {OUTSIDE}"
    assert refused.value.status_code is None


@pytest.mark.feature("lab-relay-app-refusal")
def test_a_refused_checks_token_names_checks_write_and_the_answer_status(monkeypatch: pytest.MonkeyPatch) -> None:
    module, _, _, post = app(monkeypatch)
    post.return_value.status_code = 422
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth("github.com/example/private", permissions={"checks": "write"}).get_token()
    assert refused.value.status_code == 422
    assert str(refused.value) == "GitHub App cannot supply scoped checks write credentials: GitHub answered 422"


@pytest.mark.feature("lab-relay-app-refusal")
def test_a_refused_push_token_names_contents_write_and_workflows_write(monkeypatch: pytest.MonkeyPatch) -> None:
    module, _, _, post = app(monkeypatch)
    post.return_value.status_code = 422
    with pytest.raises(module.GitAuthRefused) as refused:
        module.GitHubAppAuth(
            "github.com/example/private", permissions={"contents": "write", "workflows": "write"}
        ).get_token()
    assert str(refused.value) == (
        "GitHub App cannot supply scoped contents write and workflows write credentials: GitHub answered 422"
    )
