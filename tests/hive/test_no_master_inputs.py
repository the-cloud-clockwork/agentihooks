import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotenv import dotenv_values

from hooks import config as hooks_config
from scripts import master_claude_login, openbao_kv
from scripts.hive import auth, cli, config, config_probes, invite, master_services

pytestmark = pytest.mark.unit

URL = "https://bao.example.test"
TOKEN = "fixture-bao-token"
POD = "AGENTIHOOKS_HIVE_CLUSTER_POD"
LOGINS = ("master-login", "master-login-2", "master-claude/seat")


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "state"
    (home / "master-services").mkdir(parents=True)
    (home / "master-services" / "access.env").write_text(f"OPENBAO_TOKEN={TOKEN}\n")
    (home / "hive.env").write_text(
        f"AGENTIHOOKS_HIVE_ID=member\nOPENBAO_URL={URL}\nOPENBAO_TOKEN={TOKEN}\nAGENTIHOOKS_BUS=nats\n"
    )
    (home / ".env").write_text(f"KEPT=yes\nexport OPENBAO_TOKEN='{TOKEN}'\n")
    (home / "hive-container.env").write_text("HIVE_MASTER_SERVICES='openbao claude-login'\n")
    for name in LOGINS:
        (home / name / "claude").mkdir(parents=True)
        (home / name / "claude" / ".credentials.json").write_text("fixture-login")
    (home / "master-login-2" / "former-login-1.json").write_text("fixture-login")
    monkeypatch.setattr(hooks_config, "AGENTIHOOKS_HOME", str(home))
    return home


def _environ(state: Path, **extra: str) -> dict[str, str]:
    return {"HOME": str(state.parent), "AGENTIHOOKS_HOME": str(state), **extra}


def _holding(state: Path) -> list[str]:
    texts = (TOKEN, URL, "fixture-login")
    files = [path for path in state.rglob("*") if path.is_file()]
    return sorted(str(path.relative_to(state)) for path in files if any(text in path.read_text() for text in texts))


@pytest.mark.feature("hive-no-master-inputs")
def test_a_pod_that_declares_no_master_service_keeps_none_of_their_inputs(state: Path) -> None:
    environ = _environ(state, **{POD: "true"}, HIVE_MASTER_SERVICES="openbao claude-login")
    assert master_services.restore((), environ, state.parent) == []
    assert _holding(state) == []
    assert (state / "hive.env").read_text() == "AGENTIHOOKS_HIVE_ID=member\nAGENTIHOOKS_BUS=nats\n"
    assert (state / "hive.env").stat().st_mode & 0o777 == 0o600
    assert (state / ".env").read_text() == "KEPT=yes\n"
    assert not any((state / name).exists() for name in LOGINS)
    assert master_services.restore((), environ, state.parent) == []


@pytest.mark.feature("hive-no-master-inputs")
def test_a_machine_outside_a_cluster_keeps_its_vault_settings_and_logins(state: Path) -> None:
    assert master_services.restore((), _environ(state), state.parent) == []
    kept = [".env", "hive.env", "master-login-2/former-login-1.json"]
    assert _holding(state) == sorted([*kept, *(f"{name}/claude/.credentials.json" for name in LOGINS)])


@pytest.mark.feature("hive-no-master-inputs")
def test_a_pod_that_declares_a_master_service_keeps_its_vault_settings_and_logins(state: Path) -> None:
    logins = [name for name in _holding(state) if name.startswith("master-login")]
    environ = _environ(state, **{POD: "true"}, OPENBAO_URL=URL)
    assert master_services.restore(("gws",), environ, state.parent) == []
    held = _holding(state)
    assert "hive.env" in held
    assert [name for name in held if name.startswith("master-login")] == logins


@pytest.fixture
def session(state: Path) -> Iterator[None]:
    held = {**os.environ, "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(state / "master-login-2" / "claude")}
    with subprocess.Popen(["sleep", "60"], env=held) as process:
        for _ in range(500):
            if 2 in master_claude_login.readers():
                break
            time.sleep(0.01)
        yield
        process.kill()


@pytest.mark.usefixtures("session")
@pytest.mark.feature("hive-no-master-inputs")
def test_a_login_folder_a_live_session_reads_is_kept_and_named(state: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert master_services.restore((), _environ(state, **{POD: "true"}), state.parent) == []
    assert [name for name in LOGINS if (state / name).exists()] == ["master-login-2"]
    printed = capsys.readouterr().err
    assert str(state / "master-login-2") in printed
    assert "fixture-login" not in printed


@pytest.mark.feature("hive-no-master-inputs")
def test_a_login_folder_that_cannot_be_deleted_fails_the_start_and_is_named(
    state: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(path: Path) -> None:
        raise PermissionError(13, "Permission denied")

    for name, value in _environ(state, **{POD: "true"}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(shutil, "rmtree", refused)
    assert master_services.main([]) == 1
    assert "master logins: PermissionError: Permission denied" in capsys.readouterr().err
    assert "OPENBAO" not in (state / "hive.env").read_text()


@pytest.mark.parametrize(("pod", "declared", "kept"), [("true", "", False), ("true", "openbao", True), ("", "", True)])
@pytest.mark.feature("hive-no-master-inputs")
def test_a_join_and_a_refresh_save_the_vault_settings_only_where_masters_are_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pod: str, declared: str, kept: bool
) -> None:
    home, invited = tmp_path / "joined", tmp_path / "invite"
    grant = {"id": "member", "ledger_credential": "fixture"}
    vault = f"OPENBAO_URL={URL}\nOPENBAO_TOKEN={TOKEN}\n"
    invited.write_text(auth.env_text("https://hub.example.test", grant) + vault)
    for name, value in (("AGENTIHOOKS_HOME", str(home)), (POD, pod), ("HIVE_MASTER_SERVICES", declared)):
        monkeypatch.setenv(name, value)
    for name in ("AGENTIHOOKS_HIVE_URL", "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "_post", lambda *args: {"id": "member"})
    wanted = (URL, TOKEN) if kept else (None, None)
    assert cli.main(["join", str(invited)]) == 0
    joined = dotenv_values(home / auth.ENV_FILE)
    assert (joined.get("OPENBAO_URL"), joined.get("OPENBAO_TOKEN")) == wanted
    with (home / auth.ENV_FILE).open("a") as stream:
        stream.write(vault)
    assert cli.main(["refresh"]) == 0
    refreshed = dotenv_values(home / auth.ENV_FILE)
    assert (refreshed.get("OPENBAO_URL"), refreshed.get("OPENBAO_TOKEN")) == wanted


@pytest.mark.parametrize("masters", [False, True])
@pytest.mark.feature("hive-no-master-inputs")
def test_the_invite_command_asks_for_a_masters_member_only_with_its_flag(
    monkeypatch: pytest.MonkeyPatch, masters: bool
) -> None:
    seen: list[invite.Request] = []

    def build(redis: object, bao: object, request: invite.Request) -> str:
        seen.append(request)
        return "invited"

    monkeypatch.setenv("OPENBAO_URL", URL)
    monkeypatch.setenv("OPENBAO_TOKEN", TOKEN)
    monkeypatch.setattr(cli, "redis_client", lambda: None)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: "")
    monkeypatch.setattr(invite, "identity", lambda redis, label: (label, label))
    monkeypatch.setattr(invite, "masters_identity", lambda redis, label: ("hive-cd45", "hive-cd45", "main"))
    monkeypatch.setattr(invite, "invite", build)
    assert cli.main(["invite", "hive-ab23", *(["--masters"] if masters else [])]) == 0
    assert [request.masters for request in seen] == [masters]


JOINED = {
    "AGENTIHOOKS_HIVE_ID": "member",
    "AGENTIHOOKS_HIVE_URL": "https://hub.example.test",
    "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "fixture",
}


@pytest.mark.feature("hive-no-master-inputs")
def test_the_required_report_of_such_a_hive_does_not_miss_the_vault_settings() -> None:
    pod = {**JOINED, POD: "true"}
    report = config.required(pod, True)
    assert report["OPENBAO_URL"] == report["OPENBAO_TOKEN"] == "not needed"
    assert config.missing(report, True) == []
    for environ in (JOINED, {**pod, "HIVE_MASTER_SERVICES": "gws"}):
        assert config.missing(config.required(environ, True), True) == ["OPENBAO_URL", "OPENBAO_TOKEN"]
    del pod["AGENTIHOOKS_HIVE_URL"]
    assert config.missing(config.required(pod, True), True) == ["AGENTIHOOKS_HIVE_URL"]


@pytest.mark.feature("hive-no-master-inputs")
def test_the_vault_section_of_such_a_hive_says_that_only_masters_need_it() -> None:
    assert config_probes.openbao({POD: "true"}) == ["access=masters only"]
    assert config_probes.openbao({POD: "true", "HIVE_MASTER_SERVICES": "gws"}) == ["address=missing", "token=missing"]
    assert config_probes.openbao({POD: "true", "OPENBAO_TOKEN": TOKEN}) == ["address=missing", "token=present"]


@pytest.mark.parametrize(("base", "word"), [(True, "missing"), (False, "extra")])
@pytest.mark.feature("hive-no-master-inputs")
def test_a_compare_does_not_count_the_vault_settings_against_such_a_hive(base: bool, word: str) -> None:
    served = {
        "settings": ["BRAIN_ENABLED", openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV],
        "openbao": ["address=set", "lookup=ok", "token=present"],
    }

    def lines(settings: list[str], openbao: list[str]) -> list[str]:
        found = {"settings": settings, "openbao": openbao}
        return config.differences(*((served, found) if base else (found, served)), ("settings", "openbao"))

    assert lines(["BRAIN_ENABLED"], ["access=masters only"]) == []
    assert lines([], ["access=masters only"]) == [f"settings {word} BRAIN_ENABLED"]
    unset = lines(["BRAIN_ENABLED"], ["address=missing", "token=missing"])
    assert f"settings {word} OPENBAO_TOKEN" in unset
    assert f"openbao {word} token=present" in unset
