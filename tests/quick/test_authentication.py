from pathlib import Path

import pytest

from scripts import operator_env
from scripts.quick import authentication
from scripts.quick.guard import QuickError

pytestmark = pytest.mark.unit


@pytest.fixture
def authentication_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    def fill(active: dict[str, str]) -> None:
        active.update({"AH_CC_TOKEN_alpha": "claude-example", "AH_CX_TOKEN_beta": "codex-example"})

    monkeypatch.setattr(operator_env, "fill", fill)
    return {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / "state")}


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("routed", [("routed", ""), ("routed", "")]),
        ("default", [("default", ""), ("default", "")]),
        ("api", [("api", ""), ("api", "")]),
        ("api,default", [("api", ""), ("default", "")]),
        ("named:alpha,named:beta", [("named", "alpha"), ("named", "beta")]),
        ("named:AH_CC_TOKEN_alpha,named:AH_CX_TOKEN_beta", [("named", "alpha"), ("named", "beta")]),
        ("default,named:beta", [("default", ""), ("named", "beta")]),
        ("named:alpha,routed", [("named", "alpha"), ("routed", "")]),
    ],
)
def test_common_and_per_engineer_native_authentication_resolve_safe_references(
    value: str, expected: list[tuple[str, str]], authentication_env: dict[str, str]
) -> None:
    assert authentication.selections(value, ["claude", "codex"], authentication_env) == expected
    assert "AH_CC_TOKEN_alpha" not in authentication_env


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize(
    ("value", "harnesses", "message"),
    [
        ("default,routed,default", ["claude", "codex"], "authentication needs one choice or 2 engineer choices"),
        ("named:", ["claude"], "authentication must be routed, default, api or named:reference"),
        ("interactive", ["codex"], "authentication must be routed, default, api or named:reference"),
        ("", ["claude"], "authentication must be routed, default, api or named:reference"),
        ("named:missing", ["claude"], "named Claude authentication reference is unavailable"),
        ("named:missing", ["codex"], "named Codex authentication reference is unavailable"),
        ("named:beta", ["claude"], "named Claude authentication reference is unavailable"),
        ("named:alpha", ["codex"], "named Codex authentication reference is unavailable"),
    ],
)
def test_invalid_native_authentication_reports_the_exact_refusal(
    value: str, harnesses: list[str], message: str, authentication_env: dict[str, str]
) -> None:
    with pytest.raises(QuickError) as error:
        authentication.selections(value, harnesses, authentication_env)
    assert str(error.value) == message


@pytest.mark.feature("quick-native-authentication")
@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"ANTHROPIC_BASE_URL": "https://gateway.example/v1", "ANTHROPIC_AUTH_TOKEN": "unused"}, "api"),
        ({"AH_ROUTE_API": "1"}, "api"),
        ({}, "routed"),
        ({"AH_CC_TOKEN_alpha": "unused"}, "routed"),
    ],
)
def test_master_auth_reports_the_master_s_own_real_authentication(environ: dict[str, str], expected: str) -> None:
    assert authentication.master_auth(environ) == expected


@pytest.mark.feature("quick-native-authentication")
def test_default_auth_picks_api_with_nothing_registered_to_route_to() -> None:
    environ = {"ANTHROPIC_BASE_URL": "https://gateway.example/v1", "ANTHROPIC_AUTH_TOKEN": "unused"}
    assert authentication.default_auth(environ) == "api"


@pytest.mark.feature("quick-native-authentication")
def test_default_auth_picks_api_for_a_token_master_even_with_accounts_registered() -> None:
    """How the master runs decides, not whether an account is registered: a token master has no claude ai login
    such an account could fall back to, stale or fresh."""
    environ = {
        "ANTHROPIC_BASE_URL": "https://gateway.example/v1",
        "ANTHROPIC_AUTH_TOKEN": "unused",
        "AH_CC_TOKEN_stale": "unused",
        "AH_CC_TOKEN_fresh": "unused",
    }
    assert authentication.default_auth(environ) == "api"


@pytest.mark.feature("quick-native-authentication")
def test_default_auth_stays_routed_on_a_claude_ai_login_master_with_accounts_registered() -> None:
    environ = {"AH_CC_TOKEN_stale": "unused", "AH_CC_TOKEN_fresh": "unused"}
    assert authentication.master_auth(environ) == "routed"
    assert authentication.default_auth(environ) == "routed"


@pytest.mark.feature("quick-native-authentication")
def test_default_auth_stays_routed_on_an_already_routed_master() -> None:
    environ = {"AH_CC_TOKEN_alpha": "unused"}
    assert authentication.master_auth(environ) == "routed"
    assert authentication.default_auth(environ) == "routed"


@pytest.mark.feature("quick-native-authentication")
def test_default_auth_stays_routed_with_no_gateway() -> None:
    assert authentication.default_auth({}) == "routed"
