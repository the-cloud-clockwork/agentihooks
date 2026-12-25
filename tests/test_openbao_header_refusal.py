import ast
import traceback
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from scripts import account_env, gws_credentials, openbao_kv
from scripts.hive import config_probes
from scripts.swarm_ledger.storage_migration import hosted

pytestmark = pytest.mark.unit

URL = "http://127.0.0.1:9"
PARTS = ("madeupalpha", "madeupomega")
REFUSED = [
    pytest.param(f"{PARTS[0]}\n{PARTS[1]}", id="line-break"),
    pytest.param(f"{PARTS[0]}\r{PARTS[1]}", id="carriage-return"),
    pytest.param(f"{PARTS[0]}{PARTS[1]}\n", id="trailing-line-break"),
    pytest.param(f"{PARTS[0]}\u2013{PARTS[1]}", id="not-ascii"),
]
PROBLEM = "OPENBAO_TOKEN holds a character an HTTP header cannot carry"


def _assert_no_value(text: str) -> None:
    assert not [part for part in PARTS if part in text]


@pytest.mark.feature("openbao-header-refusal")
@pytest.mark.parametrize("token", REFUSED)
def test_the_client_names_the_variable_of_a_refused_token_and_never_its_content(token: str) -> None:
    with pytest.raises(openbao_kv.OpenBaoError) as raised:
        openbao_kv.read(openbao_kv.OpenBao(URL, token), "record")
    _assert_no_value("".join(traceback.format_exception(raised.value)))
    assert str(raised.value) == f"OpenBao request failed: {PROBLEM}"
    assert raised.value.status == 0


@pytest.mark.feature("openbao-header-refusal")
@pytest.mark.parametrize("token", REFUSED)
def test_the_gws_install_reports_a_refused_token_without_its_content(token: str, tmp_path: Path) -> None:
    problem = gws_credentials.install({"OPENBAO_URL": URL, "OPENBAO_TOKEN": token}, tmp_path)
    _assert_no_value(problem)
    assert problem == f"gws: reading the OpenBao record gws failed: OpenBao request failed: {PROBLEM}"


@pytest.mark.feature("openbao-header-refusal")
@pytest.mark.parametrize("token", REFUSED)
def test_the_accounts_command_names_a_refused_token_and_reads_the_fallback_file(
    token: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fallback = tmp_path / "accounts" / "claude.env"
    fallback.parent.mkdir()
    fallback.write_text("AH_CC_TOKEN_example=fixture\n")
    fallback.chmod(0o600)
    environ = {"OPENBAO_URL": URL, "OPENBAO_TOKEN": token, "AGENTIHOOKS_HOME": str(tmp_path)}
    accounts = account_env.Accounts("AH_CC_TOKEN_", "claude.env", lambda environ: "record", None)
    assert account_env.load(environ, accounts) == ({"AH_CC_TOKEN_example": "fixture"}, True)
    err = capsys.readouterr().err
    _assert_no_value(err)
    assert err == f"agentihooks accounts: OpenBao request failed: {PROBLEM}, accounts from {fallback}\n"


@pytest.mark.feature("openbao-header-refusal")
@pytest.mark.parametrize("token", REFUSED)
def test_the_hive_probe_reads_unreachable_and_names_a_refused_token(token: str) -> None:
    found: dict[str, list[str]] = {}
    errors: dict[str, str] = {}
    environ = {"OPENBAO_URL": URL, "OPENBAO_TOKEN": token}
    config_probes._probe("openbao", config_probes.openbao, environ, found, errors)
    _assert_no_value(f"{found}{errors}")
    assert found == {"openbao": ["address=set", "lookup=unreachable", "token=present"]}
    assert errors == {"openbao": f"OpenBao request failed: {PROBLEM}"}


@pytest.mark.feature("openbao-header-refusal")
@pytest.mark.parametrize("token", REFUSED)
def test_the_hosted_migration_names_a_refused_token_and_never_its_content(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SWARM_SECRET", raising=False)
    monkeypatch.setenv("OPENBAO_URL", URL)
    monkeypatch.setenv("OPENBAO_TOKEN", token)
    with pytest.raises(openbao_kv.OpenBaoError) as raised:
        hosted.server_secret()
    _assert_no_value("".join(traceback.format_exception(raised.value)))
    assert str(raised.value) == f"OpenBao request failed: {PROBLEM}"


@pytest.mark.feature("openbao-header-refusal")
def test_the_gws_install_keeps_its_message_for_an_unreachable_openbao(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str | None] = []

    def unreachable(request: urllib.request.Request, timeout: float) -> None:
        sent.append(request.get_header("X-vault-token"))
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", unreachable)
    problem = gws_credentials.install({"OPENBAO_URL": URL, "OPENBAO_TOKEN": "fixture-token"}, tmp_path)
    assert problem == "gws: reading the OpenBao record gws failed: OpenBao request failed: connection refused"
    assert sent == ["fixture-token"]


def _header_values(source: str) -> list[str]:
    return [
        ast.unparse(value)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values, strict=True)
        if key is not None and ast.unparse(key) in ("'X-Vault-Token'", "TOKEN_HEADER")
    ]


def _unchecked(values: list[str]) -> list[str]:
    return [value for value in values if not value.startswith(("header_token(", "openbao_kv.header_token("))]


@pytest.mark.feature("openbao-header-refusal")
def test_every_openbao_header_takes_its_token_through_the_check() -> None:
    assert _unchecked(_header_values('{"X-Vault-Token": token}')) == ["token"]
    root = Path(__file__).parents[1]
    sources = [path.read_text() for folder in ("scripts", "hooks") for path in (root / folder).rglob("*.py")]
    values = [value for source in sources if "X-Vault-Token" in source for value in _header_values(source)]
    assert len(values) >= 4
    assert _unchecked(values) == []
