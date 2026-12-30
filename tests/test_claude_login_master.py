import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import claude_login, openbao_kv, openbao_step
from scripts import master_claude_login as login
from tests.renewing_machine import renewing_machine  # noqa: F401


@pytest.fixture
def ah(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(
        claude_login.shutil, "which", lambda name, **kwargs: f"/opt/{name}" if name == "claude" else None
    )
    rendered = tmp_path / "profiles" / "master" / "claude"
    rendered.mkdir(parents=True)
    (rendered / "settings.json").write_text("{}")
    return rendered


def _console(tty=False):
    return openbao_step.Console(lambda prompt: "", lambda prompt: "", lambda: tty)


def _deps(rendered, runs, code=0):
    def run(argv, env):
        runs.append((argv, env))
        return SimpleNamespace(returncode=code)

    return claude_login.Deps(
        console=_console(), run=run, render=lambda profile: rendered if profile == "master" else None
    )


def _owner() -> dict[str, object]:
    return json.loads((login.root() / login.OWNER).read_text())


def test_master_mode_runs_the_native_login_in_the_private_home_only(
    ah: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = []
    environ = {
        "HOME": "/home/op",
        "CLAUDE_CODE_OAUTH_TOKEN": "x",
        "AH_CC_TOKEN_w": "x",
        "CLAUDE_CONFIG_DIR": "/home/op/.claude",
    }
    assert claude_login.master(False, environ, _deps(ah, runs)) == 0
    argv, env = runs[0]
    assert argv == ["/opt/claude", "--settings", '{"forceLoginMethod":"claudeai"}', "auth", "login"]
    home = str(login.home())
    staged = Path(env["CLAUDE_CONFIG_DIR"])
    assert staged != login.home() and staged.parent.parent == login.root()
    assert env == {
        "HOME": "/home/op",
        "CLAUDE_CONFIG_DIR": str(staged),
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": str(staged),
        "BROWSER": "true",
    }
    assert not staged.exists()
    assert not (login.home() / "settings.json").exists()
    assert {path.name for path in login.home().iterdir()} == {login.CONFIG}
    out = capsys.readouterr().out
    assert f"Sign in to the master claude ai account in the browser; the login stays in {home}" in out
    owner = json.loads((login.root() / login.OWNER).read_text())
    assert owner["holders"] == {}
    assert "alone" not in owner


@pytest.mark.feature("master-login-slot-free-at-store-prompt")
def test_master_mode_reports_a_failed_login_and_stores_nothing(
    ah: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(openbao_step, "target", lambda *_: pytest.fail("no store after a failed login"))
    assert claude_login.master(True, {}, _deps(ah, [], code=4)) == 4
    assert "claude auth login exited 4; the master login is unchanged" in capsys.readouterr().err
    assert _owner() == {"holders": {}, "epoch": 1}


def test_master_mode_refuses_while_any_master_holds_the_login(ah, monkeypatch, capsys):
    login.claim("master@a-1", os.getppid())
    runs = []
    assert claude_login.master(False, {}, _deps(ah, runs)) == 1
    assert runs == []
    assert "held by master@a-1, still running" in capsys.readouterr().err


@pytest.mark.feature("master-login-slot-free-at-store-prompt")
def test_a_second_login_and_a_master_launch_are_refused_while_the_native_login_runs(ah: Path) -> None:
    refused = []

    def run(argv: list[str], env: dict[str, str]) -> SimpleNamespace:
        for name, alone in (("agentihooks claude login", True), ("master@rig-1", False)):
            with pytest.raises(login.LoginRefused, match=f"held by {claude_login.PROG}, still running"):
                login.claim(name, os.getppid(), alone=alone)
            refused.append(name)
        return SimpleNamespace(returncode=0)

    deps = claude_login.Deps(console=_console(), run=run, render=lambda profile: ah)
    assert claude_login.master(False, {}, deps) == 0
    assert refused == ["agentihooks claude login", "master@rig-1"]


@pytest.mark.feature("master-login-slot-free-at-store-prompt")
def test_the_login_slot_is_free_while_the_openbao_store_prompt_waits(ah: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def prompt(choice: bool | None, environ: dict[str, str], console: openbao_step.Console, opener: object) -> None:
        seen.append(dict(login.holders(login.root())))
        seen.append(login.claim("master@rig-1", os.getppid()))
        return None

    monkeypatch.setattr(claude_login.openbao_step, "target", prompt)
    assert claude_login.master(None, {}, _deps(ah, [])) == 0
    assert seen[0] == {}
    assert login.holders(login.root()) == {"master@rig-1": os.getppid()}


@pytest.mark.feature("master-login-slot-free-at-store-prompt")
@pytest.mark.parametrize(
    ("stored", "written"),
    [({"grant": json.dumps({"refreshToken": "later", "expiresAt": 8}), "epoch": "0"}, False), ({"epoch": "2"}, True)],
)
def test_the_recovery_publish_after_the_release_keeps_the_login_epoch(
    ah: Path, monkeypatch: pytest.MonkeyPatch, stored: dict[str, str], written: bool
) -> None:
    grant = {"refreshToken": "r", "expiresAt": 7}
    account = {"emailAddress": "master@example.com"}
    writes: list[tuple[str, dict[str, str]]] = []

    def run(argv: list[str], env: dict[str, str]) -> SimpleNamespace:
        home = Path(env["CLAUDE_CONFIG_DIR"])
        (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))
        return SimpleNamespace(returncode=0)

    def prompt(choice: bool | None, environ: dict[str, str], console: openbao_step.Console, opener: object) -> str:
        assert login.claim("master@rig-1", os.getppid()) == 2
        return "bao"

    def read(bao: str, path: str) -> tuple[dict[str, str], int]:
        return (stored if (bao, path) == ("bao", login.creds()) else {}), 3

    def merge(bao: str, path: str, entries: dict[str, str]) -> None:
        writes.append((path, dict(entries)))

    monkeypatch.setattr(claude_login.openbao_step, "target", prompt)
    monkeypatch.setattr(openbao_kv, "read", read)
    monkeypatch.setattr(
        openbao_kv,
        "update",
        lambda bao, path, change: (entries := change(read(bao, path)[0])) and merge(bao, path, entries),
    )
    deps = claude_login.Deps(console=_console(), run=run, render=lambda profile: ah)
    assert claude_login.master(True, {}, deps) == 0
    entries = {"grant": json.dumps(grant), "account": json.dumps(account), "epoch": "1", "generation": "7"}
    assert writes == ([(login.creds(), {**entries, "renewer": login.machine()})] if written else [])


@pytest.mark.feature("master-login-slot-free-at-store-prompt")
def test_master_mode_reports_a_missing_claude_binary(ah: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def run(argv: list[str], env: dict[str, str]) -> SimpleNamespace:
        raise FileNotFoundError(2, "No such file or directory")

    deps = claude_login.Deps(console=_console(), run=run, render=lambda profile: ah)
    assert claude_login.master(False, {}, deps) == 1
    assert "cannot run /opt/claude: No such file or directory" in capsys.readouterr().err
    assert _owner() == {"holders": {}, "epoch": 1}


def test_master_mode_falls_back_to_claude_on_the_path(ah: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = []
    monkeypatch.setattr(claude_login.shutil, "which", lambda name, **kwargs: None)
    assert claude_login.master(False, {}, _deps(ah, runs)) == 0
    assert runs[0][0][0] == "claude"


def test_master_mode_stores_the_recovery_copy_when_asked(ah, monkeypatch, capsys):
    stored = []
    deps = replace(_deps(ah, []), opener="opener")
    monkeypatch.setattr(
        openbao_step,
        "target",
        lambda choice, environ, console, opener: (
            "bao" if (choice, environ, console, opener) == (True, {"A": "1"}, deps.console, "opener") else None
        ),
    )
    monkeypatch.setattr(login, "publish", lambda bao, target, epoch, replace: stored.append((bao, target, epoch)))
    assert claude_login.master(True, {"A": "1"}, deps) == 0
    assert stored == [("bao", login.home(), 1)]
    assert "Storing the master login recovery copy in OpenBao" in capsys.readouterr().out


def test_master_mode_reports_a_refused_or_failed_store(ah, monkeypatch, capsys):
    def refused(*_):
        raise openbao_step.StoreRefused("needs both")

    monkeypatch.setattr(openbao_step, "target", refused)
    assert claude_login.master(True, {}, _deps(ah, [])) == 1
    assert "needs both" in capsys.readouterr().err

    def failed(*_, **__):
        raise openbao_kv.OpenBaoError(503, "sealed")

    monkeypatch.setattr(openbao_step, "target", lambda *_: "bao")
    monkeypatch.setattr(login, "publish", failed)
    assert claude_login.master(True, {}, _deps(ah, [])) == 1
    assert "OpenBao HTTP 503: sealed" in capsys.readouterr().err


def test_the_master_flag_routes_main_to_master_mode(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(claude_login, "master", lambda *args: seen.append(args) or 0)
    console = _console()
    assert claude_login.main(["--master", "--openbao"], {"A": "1"}, console=console, opener="op") == 0
    openbao, environ, deps, slot = seen[0]
    assert (openbao, environ, deps.console, deps.opener, slot) == (True, {"A": "1"}, console, "op", None)
    with pytest.raises(SystemExit):
        claude_login.main(["--master", "rig"], {}, console=console)
    assert len(seen) == 1
    assert claude_login.MASTER_SLUG in capsys.readouterr().err


def test_without_the_master_flag_the_setup_token_login_is_unchanged(monkeypatch):
    monkeypatch.setattr(claude_login, "master", lambda *args: pytest.fail("master mode"))
    assert claude_login.main([], {}, console=_console(tty=False)) == 2


def test_the_default_render_renders_the_profile_and_returns_its_claude_home(monkeypatch, tmp_path):
    from scripts.profiles import render

    rendered = []
    monkeypatch.setattr(render, "render_claude", lambda name, strict: rendered.append((name, strict)))
    monkeypatch.setattr(render, "profile_dir", lambda name: tmp_path / name)
    assert claude_login._rendered("master") == tmp_path / "master" / "claude"
    assert rendered == [("master", False)]
    assert claude_login.Deps(console=_console()).render is None


def test_a_slot_login_builds_its_own_home_and_becomes_the_active_master_login(
    ah: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(login.SLOT_ENV, "1")
    runs = []
    assert claude_login.master(False, {"HOME": "/home/op"}, _deps(ah, runs), 2) == 0
    base = Path(login.hooks_config.AGENTIHOOKS_HOME)
    staged = Path(runs[0][1]["CLAUDE_CONFIG_DIR"])
    assert staged.parent.parent == base / "master-login-2" and not staged.exists()
    monkeypatch.delenv(login.SLOT_ENV)
    assert login.slot() == 2
    assert login.home() == base / "master-login-2" / "claude"
    assert login.creds() == "agentihooks/master-claude-login-2"


def test_a_failed_slot_login_keeps_the_active_master_login(ah, monkeypatch):
    monkeypatch.setenv(login.SLOT_ENV, "1")
    assert claude_login.master(False, {"HOME": "/home/op"}, _deps(ah, [], code=1), 3) == 1
    monkeypatch.delenv(login.SLOT_ENV)
    assert login.slot() == 1
    assert login.home() == Path(login.hooks_config.AGENTIHOOKS_HOME) / "master-login" / "claude"


def test_a_slot_outside_the_cap_is_refused_before_any_login(ah, monkeypatch, capsys):
    monkeypatch.setenv(login.SLOT_ENV, "1")
    runs = []
    assert claude_login.master(False, {"HOME": "/home/op"}, _deps(ah, runs), login.MAX_SLOTS + 1) == 2
    assert runs == []
    assert "outside 1 to" in capsys.readouterr().err


def test_slot_needs_the_master_flag():
    with pytest.raises(SystemExit):
        claude_login.main(["--slot", "2"])


def test_slot_without_master_names_the_refusal(capsys):
    with pytest.raises(SystemExit):
        claude_login.main(["--slot", "2"])
    assert "error: --slot picks a master login slot and needs --master" in capsys.readouterr().err


def test_the_slot_flag_reaches_master_mode_as_an_integer(monkeypatch):
    seen = []
    monkeypatch.setattr(claude_login, "master", lambda *args: seen.append(args) or 0)
    assert claude_login.main(["--master", "--slot", "3"], {}, console=_console()) == 0
    assert seen[0][3] == 3


@pytest.mark.parametrize("number", [0, login.MAX_SLOTS + 1])
def test_a_slot_outside_one_to_the_cap_is_refused_with_its_number(ah, monkeypatch, capsys, number):
    monkeypatch.setenv(login.SLOT_ENV, "1")
    runs = []
    assert claude_login.master(False, {"HOME": "/home/op"}, _deps(ah, runs), number) == 2
    assert runs == []
    assert f"master login slot {number} is outside 1 to {login.MAX_SLOTS}" in capsys.readouterr().err


@pytest.mark.parametrize("number", [1, login.MAX_SLOTS])
def test_the_first_and_last_slot_log_in_and_become_active(ah, monkeypatch, number):
    monkeypatch.setenv(login.SLOT_ENV, "1")
    runs = []
    assert claude_login.master(False, {"HOME": "/home/op"}, _deps(ah, runs), number) == 0
    assert len(runs) == 1
    monkeypatch.delenv(login.SLOT_ENV)
    assert login.slot() == number
