import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from scripts import gws_credentials, init_agent, master_claude_login
from scripts.hive import config_probes, daemon, master_services

pytestmark = pytest.mark.unit

TOKEN = "fixture-bao-token's $value"
URL = "https://bao.example.test"
ALL = ("openbao", "gws", "claude-login")


def _environ(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path / "state"), **extra}


def _trusted(tmp_path: Path) -> dict[str, str]:
    return _environ(tmp_path, OPENBAO_URL=URL, OPENBAO_TOKEN=TOKEN, UNRELATED="no")


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    state: dict[str, object] = {"lookup": "ok", "grant": "{}"}

    def openbao(environ: dict[str, str]) -> list[str]:
        return ["address=set", f"lookup={state['lookup']}", "token=present"]

    monkeypatch.setattr(config_probes, "openbao", openbao)
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(
        master_claude_login, "stored", lambda bao, number: {"grant": state["grant"]} if number == 2 else {}
    )
    return state


@pytest.mark.feature("hive-master-services-restored")
def test_a_restore_writes_the_access_file_owner_only_and_clears_the_wait(
    tmp_path: Path, services: dict[str, object]
) -> None:
    environ = _trusted(tmp_path)
    assert master_services.restore(ALL, environ, tmp_path) == []
    access = master_services.access_file(environ)
    assert access.stat().st_mode & 0o777 == 0o600
    assert access.parent.stat().st_mode & 0o777 == 0o700
    assert access.parent.parent == tmp_path / "state"
    assert not list((tmp_path / "state").glob("*.env"))
    assert "UNRELATED" not in access.read_text()
    assert not master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_missing_inputs_are_named_and_hold_the_wait(tmp_path: Path, services: dict[str, object]) -> None:
    environ = _environ(tmp_path, OPENBAO_URL=URL)
    problems = master_services.restore(ALL, environ, tmp_path)
    assert [line.partition(":")[0] for line in problems] == ["openbao", "claude-login"]
    assert all("OPENBAO_TOKEN" in line and "OPENBAO_URL" not in line for line in problems)
    assert URL not in "".join(problems)
    assert master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
@pytest.mark.parametrize("lookup", ["refused", "unreachable"])
def test_a_token_openbao_does_not_accept_is_reported_and_never_written(
    tmp_path: Path, services: dict[str, object], lookup: str
) -> None:
    environ = _trusted(tmp_path)
    services["lookup"] = lookup
    problems = master_services.restore(("openbao",), environ, tmp_path)
    assert len(problems) == 1
    assert lookup in problems[0]
    assert TOKEN not in problems[0]
    assert "OPENBAO" not in master_services.access_file(environ).read_text()
    assert master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_a_malformed_address_is_reported_without_its_value(tmp_path: Path) -> None:
    environ = _environ(tmp_path, OPENBAO_URL="not-an-address", OPENBAO_TOKEN=TOKEN)
    problems = master_services.restore(("openbao",), environ, tmp_path)
    assert len(problems) == 1
    assert "unreachable" in problems[0]
    assert "not-an-address" not in problems[0]


@pytest.mark.feature("hive-master-services-restored")
def test_a_later_try_recovers_after_an_outage(tmp_path: Path, services: dict[str, object]) -> None:
    environ = _trusted(tmp_path)
    services["lookup"] = "unreachable"
    assert master_services.restore(ALL, environ, tmp_path)
    services["lookup"] = "ok"
    assert master_services.restore(ALL, environ, tmp_path) == []
    assert "OPENBAO_TOKEN" in master_services.access_file(environ).read_text()
    assert not master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_a_declared_gws_deletes_the_shared_sign_in_and_its_token_caches(tmp_path: Path) -> None:
    shared = gws_credentials.folder(tmp_path)
    (shared / "cache").mkdir(parents=True)
    for name in (*gws_credentials.SHARED, "credentials.enc.next", "account_timezone"):
        (shared / name).write_text("fixture")
    assert master_services.restore(("gws",), _environ(tmp_path, OPENBAO_URL=URL), tmp_path) == []
    assert sorted(path.name for path in shared.iterdir()) == ["account_timezone", "cache"]


@pytest.mark.feature("hive-master-services-restored")
def test_a_declared_gws_needs_the_address_and_deletes_the_shared_sign_in_without_it(tmp_path: Path) -> None:
    environ = _environ(tmp_path, OPENBAO_TOKEN=TOKEN)
    gws_credentials.write(gws_credentials.folder(tmp_path), {"credentials.enc": b"fixture"})
    assert master_services.restore(("gws",), environ, tmp_path) == ["gws: OPENBAO_URL is missing"]
    assert not list(gws_credentials.folder(tmp_path).iterdir())
    assert master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
@pytest.mark.parametrize(("declared", "kept"), [(("gws",), False), (("openbao",), True)])
def test_only_a_declared_gws_deletes_the_kept_program_that_hides_the_wrapper(
    tmp_path: Path, services: dict[str, object], declared: tuple[str, ...], kept: bool
) -> None:
    program, other = (tmp_path / ".local" / "bin" / name for name in ("gws", "gh"))
    program.parent.mkdir(parents=True)
    for path in (program, other):
        path.write_text("fixture")
    assert master_services.restore(declared, _trusted(tmp_path), tmp_path) == []
    assert (program.exists(), other.exists()) == (kept, True)


@pytest.mark.feature("hive-master-services-restored")
def test_a_kept_program_that_cannot_be_deleted_is_a_gws_problem_and_holds_the_wait(tmp_path: Path) -> None:
    program = tmp_path / ".local" / "bin" / "gws"
    program.mkdir(parents=True)
    environ = _environ(tmp_path, OPENBAO_URL=URL)
    assert master_services.restore(("gws",), environ, tmp_path) == ["gws: IsADirectoryError: Is a directory"]
    assert master_services.pending(environ)
    program.rmdir()
    assert master_services.restore(("gws",), environ, tmp_path) == []
    assert not master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_an_absent_or_disabled_login_is_reported(
    tmp_path: Path, services: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    environ = _trusted(tmp_path)
    services["grant"] = ""
    absent = master_services.restore(("claude-login",), environ, tmp_path)
    assert len(absent) == 1
    assert master_claude_login.CREDS in absent[0]
    monkeypatch.setattr(master_claude_login, "unusable", lambda: master_claude_login.OFF)
    off = master_services.restore(("claude-login",), environ, tmp_path)
    assert len(off) == 1
    assert "AGENTIHOOKS_MASTER_CLAUDE_LOGIN" in off[0]


@pytest.mark.feature("hive-master-services-restored")
def test_an_unknown_service_holds_the_wait(tmp_path: Path, services: dict[str, object]) -> None:
    environ = _trusted(tmp_path)
    assert master_services.restore(("openbao", "gmail"), environ, tmp_path) == ["gmail: not a master service"]
    assert master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_a_hive_that_declares_nothing_drops_an_earlier_access_file(tmp_path: Path, services: dict[str, object]) -> None:
    environ = _trusted(tmp_path)
    assert master_services.restore((), _environ(tmp_path), tmp_path) == []
    assert not (tmp_path / "state").exists()
    services["lookup"] = "refused"
    master_services.restore(("openbao",), environ, tmp_path)
    assert master_services.pending(environ)
    assert master_services.restore((), environ, tmp_path) == []
    assert not master_services.access_file(environ).exists()
    assert not master_services.pending(environ)


@pytest.mark.feature("hive-master-services-restored")
def test_the_command_reports_names_and_exits_on_the_result(
    tmp_path: Path, services: dict[str, object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in _trusted(tmp_path).items():
        monkeypatch.setenv(name, value)
    assert master_services.main(["openbao", "gws"]) == 0
    printed = capsys.readouterr()
    assert printed.out == "master services restored: openbao, gws\n"
    monkeypatch.delenv("OPENBAO_TOKEN")
    assert master_services.main(["openbao"]) == 1
    refused = capsys.readouterr()
    assert "OPENBAO_TOKEN" in refused.err
    assert TOKEN not in printed.out + printed.err + refused.out + refused.err
    assert master_services.main([]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.feature("hive-master-services-restored")
def test_the_retry_waits_between_tries_and_reports_a_problem_once(
    tmp_path: Path, services: dict[str, object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in _trusted(tmp_path).items():
        monkeypatch.setenv(name, value)
    services["lookup"] = "unreachable"
    waits: list[float] = []

    def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            services["lookup"] = "ok"

    monkeypatch.setattr(master_services, "wait", wait)
    assert master_services.main(["--retry", "openbao"]) == 0
    assert waits == [master_services.RETRY_SECONDS] * 3
    printed = capsys.readouterr()
    assert printed.err.count("unreachable") == 1
    assert printed.out == "master services restored: openbao\n"


@pytest.mark.feature("hive-master-services-restored")
@pytest.mark.parametrize(
    ("module", "step", "name"),
    [(gws_credentials, "remove", "gws"), (master_services.aicode_tokens, "atomic_write", "access file")],
)
def test_a_file_error_is_a_problem_and_the_retry_goes_on(
    tmp_path: Path,
    services: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    module: ModuleType,
    step: str,
    name: str,
) -> None:
    environ = _trusted(tmp_path)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    working = getattr(module, step)

    def refused(*args: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(module, step, refused)
    assert master_services.restore(ALL, environ, tmp_path) == [f"{name}: PermissionError: Permission denied"]
    assert master_services.pending(environ)
    monkeypatch.setattr(master_services, "wait", lambda seconds: None)
    tries: list[int] = []

    def recovers(*args: object) -> object:
        tries.append(1)
        return refused() if len(tries) == 1 else working(*args)

    monkeypatch.setattr(module, step, recovers)
    assert master_services.main(["--retry", *ALL]) == 0
    assert len(tries) == 2
    assert not master_services.pending(environ)
    assert capsys.readouterr().err == f"{name}: PermissionError: Permission denied\n"


@pytest.mark.feature("hive-master-services-restored")
def test_the_access_file_holds_only_what_the_declared_services_need(
    tmp_path: Path, services: dict[str, object]
) -> None:
    environ = _trusted(tmp_path)
    assert master_services.restore(("openbao",), environ, tmp_path) == []
    assert "OPENBAO_TOKEN" in master_services.access_file(environ).read_text()
    assert master_services.restore(("gws",), environ, tmp_path) == []
    assert master_services.access_file(environ).read_text() == f"OPENBAO_URL={URL}\n"
    assert master_services.restore(("claude-login",), environ, tmp_path) == []
    assert master_services.access_file(environ).read_text() == ""


def _seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str) -> dict[str, str | None]:
    names = ["OPENBAO_URL", "OPENBAO_TOKEN"]
    receipt = tmp_path / f"{lane}.json"
    child = f"import json, os; open({str(receipt)!r}, 'w').write(json.dumps({{n: os.environ.get(n) for n in {names}}}))"
    monkeypatch.setattr(init_agent, "_agent_command", lambda *args: ([sys.executable, "-c", child], ""))
    monkeypatch.setattr(init_agent, "LAUNCH_GRACE_S", 0)
    dropped = {*names, "HIVE_GITHUB_AUTH_MODE", "AGENTIHOOKS_QUICK_SWARM", "HIVE_MASTER_SERVICES"}
    env = {
        **{key: value for key, value in os.environ.items() if key not in dropped},
        **_environ(tmp_path),
        "XDG_RUNTIME_DIR": str(tmp_path),
        "SHELL": "/bin/true",
        "AGENTIHOOKS_SWARM_LANE": lane,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    launcher, _ = init_agent._write_launcher(tmp_path, f"fixture-{lane}", "", [], env)
    assert TOKEN not in launcher.read_text()
    result = subprocess.run(["bash", str(launcher)], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert TOKEN not in result.stdout + result.stderr
    return json.loads(receipt.read_text())


@pytest.mark.feature("hive-master-services-restored")
def test_only_a_spawned_master_gets_the_restored_access(
    tmp_path: Path, services: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _seen(tmp_path, monkeypatch, "master") == dict.fromkeys(["OPENBAO_URL", "OPENBAO_TOKEN"])
    assert master_services.restore(ALL, _trusted(tmp_path), tmp_path) == []
    assert _seen(tmp_path, monkeypatch, "master") == {"OPENBAO_URL": URL, "OPENBAO_TOKEN": TOKEN}
    assert set(_seen(tmp_path, monkeypatch, "eng").values()) == {None}


@pytest.mark.feature("hive-master-services-restored")
def test_the_ready_marker_waits_for_the_declared_services(
    tmp_path: Path, services: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ready"
    environ = _trusted(tmp_path)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HIVE_READY_FILE", str(marker))
    services["lookup"] = "unreachable"
    assert master_services.restore(("openbao",), environ, tmp_path)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda *args: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted: (worker, attempted))
    monkeypatch.setattr(daemon.master_login_recovery, "start", lambda environ, worker, attempted: (worker, attempted))
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda bundled, now, environ: bundled)
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda *args: None)
    monkeypatch.setattr(daemon, "_moved", lambda loaded: False)
    monkeypatch.setattr(daemon, "hive_id", lambda: "fixture")
    monkeypatch.setattr(daemon, "beat", lambda *args: None)
    seen: list[bool] = []

    def wait(*args: object, **kwargs: object) -> None:
        seen.append(marker.is_file())
        if len(seen) == 2:
            raise KeyboardInterrupt
        services["lookup"] = "ok"
        assert master_services.restore(("openbao",), environ, tmp_path) == []

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(Mock(return_value=(object(), object())))
    assert seen == [False, True]
