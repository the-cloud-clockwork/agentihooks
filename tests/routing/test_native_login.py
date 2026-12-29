import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.routing import envs, native_login
from scripts.routing.native_login import rejected as REJECTED


@pytest.mark.parametrize(
    "payload", ["Login: Expired — log in again", "API key: managed key", "", "Login method: Console account"]
)
def test_invalid_native_login_is_refused(payload):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=payload))
    with pytest.raises(native_login.LoginError, match="native Claude login is expired or missing"):
        native_login.check({}, "master", run)


@pytest.mark.parametrize(
    "payload",
    [
        "Auth token: sk-ant-redacted\nAnthropic base URL: https://gateway.example/v1",
        "Anthropic base URL: https://gateway.example/v1",
        "Auth token: sk-ant-redacted",
    ],
)
def test_an_api_token_session_is_named_instead_of_claimed_expired(payload, monkeypatch):
    from scripts.routing import login_expiry

    notified = Mock()
    monkeypatch.setattr(login_expiry, "notify", notified)
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=payload))
    with pytest.raises(native_login.LoginError, match=r"^this session authenticates through an API token.*--auth api$"):
        native_login.check({}, "master", run)
    notified.assert_not_called()


@pytest.mark.parametrize("method", ["Claude account", "Claude Max account", "Claude Pro account"])
def test_claude_subscription_login_methods_pass(method):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=f"Login method: {method}\nEmail: private"))
    assert native_login.check({}, "master", run) == native_login.PROOF


@pytest.mark.parametrize("failure", [OSError("missing"), subprocess.TimeoutExpired("claude", 30)])
def test_unavailable_status_is_refused(failure):
    with pytest.raises(native_login.LoginError, match="native Claude login could not be checked"):
        native_login.check({}, "master", Mock(side_effect=failure))


@pytest.mark.parametrize("binary", ["/opt/claude", None])
def test_status_is_redacted_and_uses_native_environment(monkeypatch, binary):
    which = Mock(side_effect={"claude": binary}.get)
    monkeypatch.setattr(native_login.shutil, "which", which)
    source = dict.fromkeys(["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"], "sentinel")
    source["HOME"] = "/native"
    payload = "Login method: Claude account\nEmail: private\nOrganization: private"
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=payload))
    proof = native_login.check(source, "master", run)
    which.assert_called_once_with("claude")
    assert proof == {"command": "claude auth status --text", "status": "Login method: Claude account"}
    run.assert_called_once_with(
        [binary or "claude", "auth", "status", "--text"],
        env=envs.claude_interactive_child(source, "master"),
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("binary", ["/opt/claude", None])
def test_a_login_the_provider_revokes_or_rejects_reads_as_rejected(monkeypatch, binary):
    monkeypatch.setattr(native_login.shutil, "which", Mock(side_effect={"claude": binary}.get))
    source = {"HOME": "/native", "CLAUDE_CODE_OAUTH_TOKEN": "sentinel"}
    answer = json.dumps({"type": "result", "is_error": True, "api_error_status": 401})
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout=answer))
    assert REJECTED(source, "master", run) is True
    run.assert_called_once_with(
        balancer._probe_command("haiku", binary or "claude"),
        env=envs.claude_interactive_child(source, "master"),
        capture_output=True,
        text=True,
        timeout=native_login.PROBE_TIMEOUT_S,
    )


def test_a_login_whose_oauth_session_cannot_be_refreshed_reads_as_rejected():
    stream = "\n".join(
        json.dumps(event)
        for event in (
            {"type": "system", "subtype": "init"},
            {"type": "assistant", "error": "authentication_failed"},
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "result": "Failed to authenticate: OAuth session expired and could not be refreshed",
            },
        )
    )
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="Login expired\n" + stream))
    assert REJECTED({}, "master", run) is True


@pytest.mark.parametrize(
    "probe",
    [
        OSError("missing"),
        subprocess.TimeoutExpired("claude", 60),
        SimpleNamespace(returncode=1, stdout=json.dumps({"api_error_status": 529})),
        SimpleNamespace(returncode=1, stdout=json.dumps({"type": "assistant", "error": "rate_limit"})),
        SimpleNamespace(returncode=1, stdout='["authentication_failed"]'),
        SimpleNamespace(returncode=0, stdout="OK"),
    ],
)
def test_a_probe_without_a_rejection_reads_as_usable(probe):
    run = Mock(side_effect=[probe])
    assert REJECTED({}, "master", run) is False


@pytest.mark.parametrize(
    ("probe", "live"),
    [
        (SimpleNamespace(returncode=0, stdout='{"type": "result", "is_error": false}'), True),
        (SimpleNamespace(returncode=1, stdout='{"type": "result", "is_error": true, "api_error_status": 429}'), True),
        (SimpleNamespace(returncode=1, stdout='{"type": "result", "is_error": true, "api_error_status": 401}'), False),
        (SimpleNamespace(returncode=1, stdout='{"type": "result", "is_error": true, "api_error_status": 529}'), False),
        (SimpleNamespace(returncode=1, stdout='{"type": "result", "is_error": true}'), False),
        (SimpleNamespace(returncode=0, stdout='{"type": "system"}\nOK\n["result"]'), False),
        (OSError("missing"), False),
        (subprocess.TimeoutExpired("claude", 60), False),
    ],
)
def test_only_an_answer_or_a_usage_limit_of_the_service_reads_as_live(probe: object, live: bool) -> None:
    run = Mock(side_effect=[probe])
    assert native_login.answered({"HOME": "/native"}, "master", run) is live
    assert run.call_args.kwargs["env"] == envs.claude_interactive_child({"HOME": "/native"}, "master")


def test_first_successful_spawn_proof_is_kept(tmp_path):
    tmp_path = tmp_path / "nested" / "home"
    first = {"command": "claude auth status --text", "status": "Login method: Claude account"}
    native_login.record(tmp_path, "proof", first)
    native_login.record(tmp_path, "proof", {**first, "authMethod": "changed"})
    assert json.loads((tmp_path / "proof" / "interactive-claude-status.json").read_text()) == first


@pytest.mark.parametrize("valid", [True, False])
def test_interactive_account_preserves_status_marker_and_refusal(tmp_path, monkeypatch, valid):
    from scripts.claude_quota_balancer import RoutingError
    from scripts.routing import interactive, master_account

    (tmp_path / ".credentials.json").touch()
    source = {"CLAUDE_CONFIG_DIR": str(tmp_path)}
    monkeypatch.setattr(master_account, "load", lambda _: {"claude": master_account.MasterAccount("claude", "master")})
    run = Mock(
        return_value=SimpleNamespace(
            returncode=0,
            stdout="Login method: Claude account" if valid else "Login: Expired — log in again",
        )
    )
    if valid:
        assert interactive.account("claude", source, run).slug == "master"
    else:
        with pytest.raises(
            RoutingError, match="^native Claude login is expired or missing; renew the native Claude login$"
        ) as raised:
            interactive.account("claude", source, run)
        assert isinstance(raised.value.__cause__, native_login.LoginError)
    assert run.call_args.kwargs["env"]["AH_ROUTE_INTERACTIVE_master"] == "1"


CLAUDE = """#!{python}
import os, pathlib, time

lock = pathlib.Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".oauth_refresh.lock"
time.sleep(1.5)
{then}
print('{{"type": "result", "is_error": false}}')
"""


@pytest.mark.feature("master-login-one-request-at-a-time")
@pytest.mark.parametrize(
    ("renews", "then", "hung_s", "live"),
    [
        (True, "", 300, True),
        (False, "", 300, False),
        (True, "lock.rmdir(); time.sleep(600)", 300, False),
        (True, "time.sleep(600)", 2, False),
    ],
    ids=["renews to its end", "renews nothing", "goes on after its renewal", "hangs"],
)
def test_claude_code_is_ended_at_its_time_limit_only_while_it_renews_no_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, renews: bool, then: str, hung_s: float, live: bool
) -> None:
    claude = tmp_path / "claude"
    claude.write_text(CLAUDE.format(python=sys.executable, then=then))
    claude.chmod(0o700)
    if renews:
        (tmp_path / ".oauth_refresh.lock").mkdir()
    monkeypatch.setattr(native_login.shutil, "which", {"claude": str(claude)}.get)
    monkeypatch.setattr(native_login, "PROBE_TIMEOUT_S", 0.75)
    monkeypatch.setattr(native_login, "HUNG_S", hung_s)
    environ = {"PATH": os.environ["PATH"], "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(tmp_path)}
    assert native_login.answered(environ, "master") is live
