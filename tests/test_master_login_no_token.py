"""A Claude master starts on a stored claude ai login or it does not start: no master launch takes a pool token."""

import json
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import config as hooks_config
from scripts import aicode_tokens, install, master_logins, openbao_kv, terminate_agent
from scripts import claude_quota_balancer as router
from scripts import master_claude_login as login
from scripts import master_login_chain as chain
from scripts.claude_config import ROUTE_FOLDER, claude_home
from scripts.feature_checks import front_door_login, master_login_refused
from scripts.hive import account_slots, daemon, registry
from scripts.routing import claude_ai, native_login
from scripts.swarm import fresh_proof, operator_email
from tests.store_double import StoreDouble

ACCOUNT = "masteratexample_com"
WORKER = "AH_CC_TOKEN_workeratexample_com"
FRONT = "master 1 · rig"
STORE = "CLAUDE_SECURESTORAGE_CONFIG_DIR"
Executed = list[tuple[list[str], dict[str, str]]]


@pytest.fixture(autouse=True)
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 80.0)
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    monkeypatch.setattr(chain, "authorize", lambda *_: "failure")
    monkeypatch.setattr(operator_email, "send", lambda *_: "")
    for name in (login.SLOT_ENV, login.ORDER_ENV, "AGENTIHOOKS_HIVE_POD_IDENTITY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path: Path) -> Path:
    out = tmp_path / "profiles" / "master" / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / login.CONFIG).write_text("{}")
    return out


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch) -> Executed:
    calls: Executed = []

    def admitted(
        harness: str, account: str, environ: Mapping[str, str], invoke: Callable[[dict[str, str]], Any], **_: Any
    ) -> Any:
        return invoke(dict(environ))

    monkeypatch.setattr(account_slots, "execute", admitted)
    monkeypatch.setattr(os, "execvpe", lambda binary, argv, env: calls.append((argv, env)))
    return calls


def _stored() -> None:
    home = login.home(1)
    home.mkdir(parents=True)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "r", "expiresAt": 2000}}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "master@example.com"}}))


def _environ(rendered: Path, name: str) -> dict[str, str]:
    return {
        "HOME": str(rendered.parent),
        "CLAUDE_CONFIG_DIR": str(rendered),
        "AGENTIHOOKS_SWARM": "rig",
        "AGENTIHOOKS_PROFILE": "master",
        "AGENTIHOOKS_AGENT_NAME": name,
    }


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize("name", ["master@rig-1", "master-2@rig-1"])
def test_every_master_takes_the_slot_login_with_no_pool_token_set(
    ah: Path, rendered: Path, executed: Executed, tmp_path: Path, name: str
) -> None:
    _stored()
    report = tmp_path / "route"
    login.launch_claude("/opt/claude", [], _environ(rendered, name), str(report))
    [(_, env)] = executed
    assert env["CLAUDE_CONFIG_DIR"] == str(ah / ROUTE_FOLDER / aicode_tokens.slug(name) / "claude")
    assert env[STORE] == str(login.home(1))
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert report.read_text().splitlines() == ["status=routed", f"account={ACCOUNT}", "placement=forced"]


@pytest.mark.feature("master-login-no-token")
def test_the_login_is_on_for_every_claude_master_and_has_no_setting() -> None:
    assert login.enabled("master", "claude") is True
    assert login.enabled("master", "codex") is False
    assert login.enabled("eng", "claude") is False
    assert not hasattr(hooks_config, "MASTER_CLAUDE_LOGIN")


def _missing(monkeypatch: pytest.MonkeyPatch) -> str:
    return login.NO_LOGIN


def _drained(monkeypatch: pytest.MonkeyPatch) -> str:
    _stored()
    monkeypatch.setattr(master_logins, "left", lambda account, now: 1.0 if account == ACCOUNT else 90.0)
    return f"{ACCOUNT} drained"


def _held(monkeypatch: pytest.MonkeyPatch) -> str:
    _stored()
    held = {"epoch": 1, "alone": "claude-login", "holders": {"claude-login": os.getppid()}}
    (login.root(1) / login.OWNER).write_text(json.dumps(held))
    return f"{ACCOUNT} by claude-login"


def _expired(monkeypatch: pytest.MonkeyPatch) -> str:
    _stored()

    def check(*_: object) -> dict[str, str]:
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    return native_login.EXPIRED


@pytest.fixture
def launch(rendered: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[list[str]], list[str]]:
    """The agentihooks claude command of a front door, with a pool token at hand; the report lines a refusal wrote."""
    monkeypatch.setattr(os, "environ", {**_environ(rendered, "master@rig-1"), WORKER: "routed"})
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/opt/claude")
    monkeypatch.setattr(router, "_cache_path", lambda environ: tmp_path / "quota.json")
    monkeypatch.setattr(router, "route_requires_fable", lambda *_: False)
    monkeypatch.setattr(router, "select_credential", lambda *_, **__: pytest.fail("a master read the token pool"))
    report = tmp_path / "route"

    def refused(args: list[str]) -> list[str]:
        with pytest.raises(SystemExit) as ended:
            install.cmd_claude([*args, "--agentihooks-report", str(report), "--name", FRONT])
        assert ended.value.code == 3
        return report.read_text().splitlines()

    return refused


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize("route", ["master-login", "claude-ai"])
@pytest.mark.parametrize("flags", [[], ["--agentihooks-forced"]])
@pytest.mark.parametrize("refused", [_missing, _drained, _held, _expired])
def test_no_usable_slot_login_refuses_the_route_and_starts_nothing(
    launch: Callable[[list[str]], list[str]],
    executed: Executed,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refused: Callable[[pytest.MonkeyPatch], str],
    flags: list[str],
    route: str,
) -> None:
    reason = refused(monkeypatch)
    status, error = launch(["--route", route, *flags])
    assert status == "status=failed" and reason in error
    assert executed == []
    out, err = capsys.readouterr()
    assert "account=" not in out and f"agentihooks: {error.removeprefix('error=')}" in err


@pytest.mark.feature("master-login-no-token")
def test_the_hive_beat_advertises_a_stored_login_with_no_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    _stored()
    redis: Any = StoreDouble()
    empty = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: json.loads(json.dumps(empty)))
    daemon.beat(redis, "machine")
    record = registry.show(redis, "machine")
    assert record is not None
    assert (record["master_login"], record["master_login_enabled"]) == ({"claude": ACCOUNT}, "yes")


@pytest.mark.feature("master-login-no-token")
def test_a_front_door_without_a_login_fails_the_live_check_even_with_every_login_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored()
    monkeypatch.setattr(master_logins, "left", lambda account, now: 1.0)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [SimpleNamespace(name="master@rig-1")])
    door = front_door_login.FrontDoor("rig", "master@rig-1", "", "workeratexample_com")
    found = front_door_login.violations([door], front_door_login.ordered(1.0))
    assert found == ["rig master master@rig-1 runs on no stored claude ai login"]


@pytest.mark.feature("master-login-no-token")
def test_the_registered_check_sees_both_routes_refuse_a_master_with_no_login() -> None:
    assert fresh_proof.CHECKS["master-login-refused"] is master_login_refused.refused
    assert master_login_refused.refused() is True


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize("module", [login, claude_ai])
def test_the_registered_check_fails_once_a_master_takes_a_pool_token(
    monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    def on_a_token(binary: str, args: list[str], environ: Mapping[str, str], report: str) -> None:
        router.select_credential(environ)
        raise router.RoutingError(login.NO_LOGIN)

    monkeypatch.setattr(module, "launch_claude", on_a_token)
    assert master_login_refused.refused() is False


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize("module", [login, claude_ai])
def test_the_registered_check_fails_once_a_master_starts_without_a_login(
    monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    monkeypatch.setattr(module, "launch_claude", lambda *_: None)
    assert master_login_refused.refused() is False


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize("module", [login, claude_ai])
def test_the_registered_check_sees_a_direct_start_and_keeps_to_its_own_home(
    monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    homes = list[set[Path]]()

    def starts(binary: str, args: list[str], environ: Mapping[str, str], report: str) -> None:
        process, cache = Path(os.environ["HOME"]), router._cache_path(environ)
        homes.append({Path(environ["HOME"]), process, claude_home().parent, cache.parents[1]})
        os.execvpe("no-such-claude", ["no-such-claude"], dict(environ))
        raise router.RoutingError(login.NO_LOGIN)

    monkeypatch.setattr(module, "launch_claude", starts)
    assert master_login_refused.refused() is False
    assert [len(found) for found in homes] == [1]
