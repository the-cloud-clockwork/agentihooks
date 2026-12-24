import base64
import io
import json
import subprocess
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import gws_credentials, openbao_kv

pytestmark = pytest.mark.unit

ENCRYPTED = bytes(range(256))
RECORD = {
    "client_secret": '{"installed": {"client_id": "fixture-client"}}',
    "encryption_key": "fixture-encryption-key",
    "credentials_enc_b64": base64.b64encode(ENCRYPTED).decode(),
}
BAO = openbao_kv.OpenBao("https://bao.example.test", "fixture-bao-token")


def _bao(monkeypatch: pytest.MonkeyPatch, record: dict[str, str] | Exception) -> list[str]:
    paths: list[str] = []

    def read(bao: openbao_kv.OpenBao, path: str) -> tuple[dict[str, str], int]:
        assert bao is BAO
        paths.append(path)
        if isinstance(record, Exception):
            raise record
        return dict(record), 1

    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: BAO if environ.get("OPENBAO_URL") else None)
    monkeypatch.setattr(openbao_kv, "read", read)
    return paths


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


@pytest.mark.feature("gws-hive-signed-in")
def test_install_writes_the_three_gws_files_owner_only_from_the_openbao_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _bao(monkeypatch, RECORD)
    assert gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path) == ""
    folder = tmp_path / ".config/gws"
    assert paths == ["gws"]
    assert _mode(folder) == 0o700
    assert sorted(p.name for p in folder.iterdir()) == [".encryption_key", "client_secret.json", "credentials.enc"]
    assert (folder / "client_secret.json").read_text() == RECORD["client_secret"]
    assert (folder / ".encryption_key").read_text() == "fixture-encryption-key"
    assert (folder / "credentials.enc").read_bytes() == ENCRYPTED
    for name in ("client_secret.json", ".encryption_key", "credentials.enc"):
        assert _mode(folder / name) == 0o600, name


@pytest.mark.feature("gws-hive-signed-in")
def test_install_replaces_an_earlier_delivery_and_keeps_the_token_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bao(monkeypatch, RECORD)
    folder = tmp_path / ".config/gws"
    folder.mkdir(parents=True, mode=0o755)
    (folder / ".encryption_key").write_text("stale key")
    (folder / ".encryption_key").chmod(0o644)
    (folder / "token_cache.json").write_text("cache")
    assert gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path) == ""
    assert (folder / ".encryption_key").read_text() == "fixture-encryption-key"
    assert _mode(folder / ".encryption_key") == 0o600
    assert _mode(folder) == 0o700
    assert (folder / "token_cache.json").read_text() == "cache"
    assert sorted(p.name for p in folder.iterdir()) == [
        ".encryption_key",
        "client_secret.json",
        "credentials.enc",
        "token_cache.json",
    ]


@pytest.mark.feature("gws-hive-signed-in")
def test_install_over_a_stale_temp_file_still_leaves_owner_only_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bao(monkeypatch, RECORD)
    folder = tmp_path / ".config/gws"
    folder.mkdir(parents=True)
    stale = folder / "credentials.enc.next"
    stale.write_text("half written")
    stale.chmod(0o644)
    assert gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path) == ""
    assert not stale.exists()
    assert (folder / "credentials.enc").read_bytes() == ENCRYPTED
    assert _mode(folder / "credentials.enc") == 0o600


@pytest.mark.feature("gws-hive-signed-in")
def test_install_without_openbao_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _bao(monkeypatch, RECORD)
    assert gws_credentials.install({}, tmp_path) == "gws: OpenBao is not configured, so no credentials were delivered"
    assert paths == []
    assert not (tmp_path / ".config").exists()


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize("field", ["client_secret", "encryption_key", "credentials_enc_b64"])
@pytest.mark.parametrize("value", [None, ""])
def test_install_with_a_missing_field_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: str | None
) -> None:
    record = dict(RECORD)
    if value is None:
        del record[field]
    else:
        record[field] = value
    _bao(monkeypatch, record)
    assert gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path) == f"gws: the OpenBao record gws lacks {field}"
    assert not (tmp_path / ".config").exists()


@pytest.mark.feature("gws-hive-signed-in")
def test_install_names_every_missing_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bao(monkeypatch, {"client_secret": "x"})
    assert (
        gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path)
        == "gws: the OpenBao record gws lacks credentials_enc_b64, encryption_key"
    )


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize("encoded", ["not base64!", "ZmFrZQ==!"])
def test_install_refuses_credentials_that_are_not_base64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, encoded: str
) -> None:
    _bao(monkeypatch, {**RECORD, "credentials_enc_b64": encoded})
    assert (
        gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path)
        == "gws: the OpenBao record gws holds a credentials_enc_b64 that is not base64"
    )
    assert not (tmp_path / ".config").exists()


@pytest.mark.feature("gws-hive-signed-in")
def test_install_reports_an_openbao_refusal_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bao(monkeypatch, openbao_kv.OpenBaoError(403, "permission denied"))
    assert (
        gws_credentials.install({"OPENBAO_URL": "set"}, tmp_path)
        == "gws: reading the OpenBao record gws failed: OpenBao HTTP 403: permission denied"
    )
    assert not (tmp_path / ".config").exists()


def _sealed(**changed: str) -> dict[str, str]:
    key, nonce = bytes(32), bytes(12)
    plain = {"client_id": "id-1", "client_secret": "hush-1", "refresh_token": "hush-2", **changed}
    sealed = nonce + AESGCM(key).encrypt(nonce, json.dumps(plain).encode(), None)
    encoded = base64.b64encode(sealed).decode()
    return {"client_secret": "{}", "encryption_key": base64.b64encode(key).decode(), "credentials_enc_b64": encoded}


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize("wrong", [base64.b64encode(bytes(range(32))).decode(), "hush-not-base64", "aHVzaA=="])
def test_a_record_its_key_does_not_open_is_refused_without_a_value(wrong: str) -> None:
    with pytest.raises(ValueError, match="^gws: the OpenBao record gws holds no sign in its key opens$"):
        gws_credentials.access_token({**_sealed(), "encryption_key": wrong})


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (urllib.error.HTTPError("url", 400, "hush-2", Message(), None), "Google refused the sign in with HTTP 400"),
        (urllib.error.URLError("hush-2"), "Google gave no access token (URLError)"),
        (io.BytesIO(b'{"hush-2": 1}'), "Google gave no access token (KeyError)"),
    ],
)
def test_a_refusal_of_google_is_named_without_a_value(
    monkeypatch: pytest.MonkeyPatch, answer: Exception | io.BytesIO, said: str
) -> None:
    monkeypatch.setattr(gws_credentials.urllib.request, "urlopen", Mock(side_effect=[answer]))
    with pytest.raises(ValueError, match="^gws: ") as refused:
        gws_credentials.access_token(_sealed())
    assert str(refused.value) == f"gws: {said}"


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize(
    ("output", "problem"),
    [
        ('{"token_valid": true, "user": "someone"}', ""),
        ('{"token_valid": false}', "gws: gws auth status does not read token_valid true"),
        ('{"token_valid": "true"}', "gws: gws auth status does not read token_valid true"),
        ('{"user": "someone"}', "gws: gws auth status does not read token_valid true"),
        ("[true]", "gws: gws auth status printed no JSON object"),
        ("Error: no credentials", "gws: gws auth status printed no JSON object"),
        ("", "gws: gws auth status printed no JSON object"),
    ],
)
def test_check_needs_token_valid_true_from_gws_auth_status(output: str, problem: str) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> str:
        calls.append(argv)
        return output

    assert gws_credentials.check(run) == problem
    assert calls == [["gws", "auth", "status"]]


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (FileNotFoundError("gws"), "gws: gws is not installed"),
        (subprocess.TimeoutExpired(["gws"], 30), "gws: gws auth status timed out"),
    ],
)
def test_check_reports_a_missing_or_hung_gws(error: Exception, problem: str) -> None:
    def run(argv: list[str]) -> str:
        raise error

    assert gws_credentials.check(run) == problem


@pytest.mark.feature("gws-hive-signed-in")
def test_status_runs_gws_auth_status_with_a_bound_and_returns_its_output(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 1, stdout='{"token_valid": true}', stderr="noise")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert gws_credentials.status(["gws", "auth", "status"]) == '{"token_valid": true}'
    assert seen == [
        (["gws", "auth", "status"], {"capture_output": True, "text": True, "timeout": 30, "check": False}),
    ]


@pytest.mark.feature("gws-hive-signed-in")
def test_main_install_reports_the_folder_and_never_prints_a_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bao(monkeypatch, RECORD)
    monkeypatch.setenv("OPENBAO_URL", "set")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert gws_credentials.main(["install"]) == 0
    out, err = capsys.readouterr()
    home = Path.home()
    assert out == f"gws: installed client_secret.json, .encryption_key, credentials.enc in {home / '.config/gws'}\n"
    assert (home / ".config/gws/credentials.enc").read_bytes() == ENCRYPTED
    assert err == ""
    for value in RECORD.values():
        assert value not in out + err


@pytest.mark.feature("gws-hive-signed-in")
def test_main_install_fails_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bao(monkeypatch, RECORD)
    monkeypatch.delenv("OPENBAO_URL", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert gws_credentials.main(["install"]) == 1
    assert capsys.readouterr() == ("", "gws: OpenBao is not configured, so no credentials were delivered\n")


@pytest.mark.feature("gws-hive-signed-in")
@pytest.mark.parametrize(
    ("output", "code", "out", "err"),
    [
        ('{"token_valid": true}', 0, "gws: signed in\n", ""),
        ('{"token_valid": false}', 1, "", "gws: gws auth status does not read token_valid true\n"),
    ],
)
def test_main_check_exits_on_the_signed_in_state(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], output: str, code: int, out: str, err: str
) -> None:
    monkeypatch.setattr(gws_credentials, "status", lambda argv: output)
    assert gws_credentials.main(["check"]) == code
    assert capsys.readouterr() == (out, err)


@pytest.mark.feature("gws-hive-signed-in")
def test_main_names_the_command_and_its_two_actions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as shown:
        gws_credentials.main(["--help"])
    assert shown.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: agentihooks gws [-h] {install,check}\n\n")
    assert f"\n\n{gws_credentials.__doc__}\n\n" in out
    assert "\npositional arguments:\n  {install,check}\n" in out
    with pytest.raises(SystemExit) as refused:
        gws_credentials.main(["login"])
    assert refused.value.code == 2
    assert "argument action: invalid choice: 'login'" in capsys.readouterr().err


def test_the_gws_command_is_delegated_to_the_module() -> None:
    from scripts.cli_delegates import DELEGATED_CLIS

    assert DELEGATED_CLIS["gws"] == "scripts.gws_credentials"
