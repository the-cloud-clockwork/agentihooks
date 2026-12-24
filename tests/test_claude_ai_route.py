import json
import os
import time
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts import master_logins, openbao_kv, quota_state
from scripts.profiles import binding
from scripts.routing import claude_ai, native_login

PREFERRED = {"emailAddress": "nestor.colt@gmail.com"}
SECOND = {"emailAddress": "thecloudclockwork@gmail.com"}
GRANT = {"accessToken": "access", "refreshToken": "refresh", "expiresAt": 2000}
ORDER = "nestor.colt@gmail.com,thecloudclockwork@gmail.com"


@pytest.fixture(autouse=True)
def ah(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed-settings.json")
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: None)
    monkeypatch.setenv(login.ORDER_ENV, ORDER)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "ah"


@pytest.fixture
def rendered(tmp_path):
    out = tmp_path / "profiles" / "engineer" / "claude"
    out.mkdir(parents=True)
    (out / "settings.json").write_text("{}")
    (out / "CLAUDE.md").write_text("engineer persona")
    (out / ".claude.json").write_text(json.dumps({"mcpServers": {}}))
    (out / ".credentials.json").symlink_to(tmp_path / "operator-credentials.json")
    return out


@pytest.fixture
def checked(monkeypatch):
    seen = []

    def check(environ, account, run=None):
        seen.append((account, environ[claude_ai.STORE], environ["CLAUDE_CONFIG_DIR"]))
        return dict(native_login.PROOF)

    monkeypatch.setattr(native_login, "check", check)
    return seen


@pytest.fixture
def executed(monkeypatch):
    calls = []
    monkeypatch.setattr(claude_ai.os, "execvpe", lambda binary, argv, env: calls.append((binary, argv, env)))
    return calls


def _slot(number, account, grant=GRANT):
    home = login.home(number)
    home.mkdir(parents=True)
    (home / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (home / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))
    return home


def _left(values):
    def left(account, now):
        assert abs(now - time.time()) < 60
        return values[account]

    return left


def _environ(rendered, **extra):
    return {"CLAUDE_CONFIG_DIR": str(rendered), "AGENTIHOOKS_AGENT_NAME": "s-251025", **extra}


def _master_holds(number):
    folder = login.root(number)
    (folder / login.OWNER).write_text(
        json.dumps({"holders": {"master@rig": os.getpid()}, "epoch": 3, "alone": "master@rig"})
    )
    return (folder / login.OWNER).read_bytes()


def test_the_launcher_table_routes_claude_ai_to_the_standalone_launcher():
    from scripts import install

    assert install.ROUTE_LAUNCHERS["claude-ai"] == "scripts.routing.claude_ai"
    assert claude_ai.ROUTE == "claude-ai"


def test_the_preferred_login_wins_over_the_one_with_more_room(rendered, monkeypatch, checked, executed):
    _slot(1, SECOND)
    _slot(2, PREFERRED)
    monkeypatch.setattr(
        master_logins, "left", _left({"thecloudclockworkatgmail_com": 90.0, "nestor_coltatgmail_com": 40.0})
    )
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["nestor_coltatgmail_com"]
    assert executed[0][2][claude_ai.STORE] == str(login.home(2))
    home = executed[0][2]["CLAUDE_CONFIG_DIR"]
    assert json.loads((Path(home) / login.CONFIG).read_text())[login.ACCOUNT] == PREFERRED


def test_a_spent_login_falls_to_the_next_in_order(rendered, monkeypatch, checked, executed, capsys):
    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(
        master_logins,
        "left",
        _left({"nestor_coltatgmail_com": float(quota_state.DRAIN_LEFT), "thecloudclockworkatgmail_com": 10.5}),
    )
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["thecloudclockworkatgmail_com"]
    assert executed[0][2][claude_ai.STORE] == str(login.home(2))
    assert capsys.readouterr().out == "[agenti] account=thecloudclockworkatgmail_com route=claude-ai slot=2\n"


def test_the_primary_login_above_its_reserve_is_still_offered_first(rendered, monkeypatch, checked, executed):
    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    monkeypatch.setattr(
        master_logins, "week_left", _left({"nestor_coltatgmail_com": 21.0, "thecloudclockworkatgmail_com": 90.0})
    )
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["nestor_coltatgmail_com"]


def test_the_primary_login_at_its_reserve_is_skipped_for_the_next_in_order(rendered, monkeypatch, checked, executed):
    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    monkeypatch.setattr(
        master_logins, "week_left", _left({"nestor_coltatgmail_com": 2.0, "thecloudclockworkatgmail_com": 90.0})
    )
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["thecloudclockworkatgmail_com"]


def test_a_reserved_primary_login_alone_still_routes_and_names_its_week(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    monkeypatch.setattr(master_logins, "week_left", lambda *_: 2.0)
    assert claude_ai.prepare(_environ(rendered), rendered.parent)[1:] == ("nestor_coltatgmail_com", 1)
    assert capsys.readouterr().err == (
        "[agenti] nestor_coltatgmail_com is the primary login reserve at 2% of the week left; routing on it anyway\n"
    )


def test_a_login_that_fails_its_native_check_falls_to_the_next(rendered, monkeypatch, executed):
    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 80.0)
    tried = []

    def check(environ, account, run=None):
        tried.append(account)
        if account == "nestor_coltatgmail_com":
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    monkeypatch.setattr(native_login, "check", check)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert tried == ["nestor_coltatgmail_com", "thecloudclockworkatgmail_com"]
    assert executed[0][2][claude_ai.STORE] == str(login.home(2))


class _Stdout:
    def __init__(self):
        self.text, self.flushed = "", ""

    def write(self, text):
        self.text += text

    def flush(self):
        self.flushed = self.text


def test_the_session_shares_a_held_master_slot_without_claiming_it(rendered, monkeypatch, checked, executed, tmp_path):
    from scripts import install

    _slot(1, PREFERRED)
    held = _master_holds(1)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    report, slots, out = tmp_path / "route", [], _Stdout()

    def execute(harness, account, environ, invoke):
        slots.append((harness, account, out.flushed))
        return invoke(environ)

    monkeypatch.setattr("scripts.hive.account_slots.execute", execute)
    monkeypatch.setattr("sys.stdout", out)
    claude_ai.launch_claude(
        "/opt/claude", ["--model", "opus"], _environ(rendered, CLAUDE_CODE_OAUTH_TOKEN="x"), str(report)
    )
    binary, argv, env = executed[0]
    assert slots == [
        ("claude", "nestor_coltatgmail_com", "[agenti] account=nestor_coltatgmail_com route=claude-ai slot=1\n")
    ]
    target = login.root(1).parent / "claude-ai" / "s_251025" / "claude"
    assert (login.root(1) / login.OWNER).read_bytes() == held
    assert login.holders(login.root(1)) == {"master@rig": os.getpid()}
    assert env["CLAUDE_CONFIG_DIR"] == str(target)
    assert env[claude_ai.STORE] == str(login.home(1))
    assert not (target / login.CREDENTIALS).exists()
    assert json.loads((target / login.CONFIG).read_text()) == {"mcpServers": {}, login.ACCOUNT: PREFERRED}
    assert (target / "CLAUDE.md").read_text() == "engineer persona"
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert env["AH_ROUTE_INTERACTIVE_nestor_coltatgmail_com"] == "1"
    assert binary == "/opt/claude"
    assert argv == install._claude_command(
        "/opt/claude", ["--settings", '{"forceLoginMethod":"claudeai"}', "--model", "opus"]
    )
    assert report.read_text().splitlines() == ["status=routed", "account=nestor_coltatgmail_com", "placement=forced"]


def test_a_master_claim_after_a_standalone_launch_takes_the_slot_alone(rendered, monkeypatch, checked, executed):
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert login.holders(login.root(1)) == {}
    assert login.claim("master@rig", os.getpid(), floor=0, alone=True) == 1


def test_a_stored_copy_restores_into_a_free_slot_home(rendered, monkeypatch, checked, executed):
    copy = {"grant": json.dumps(GRANT), "account": json.dumps(PREFERRED), "epoch": "2"}
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao" if environ.get("OPENBAO_URL") else None)
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if (bao, number) == ("bao", 3) else {})
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered, OPENBAO_URL="u"), "")
    assert json.loads((login.home(3) / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}
    assert executed[0][2][claude_ai.STORE] == str(login.home(3))
    assert checked == [("nestor_coltatgmail_com", str(login.home(3)), executed[0][2]["CLAUDE_CONFIG_DIR"])]
    assert login.home(3).stat().st_mode & 0o777 == login.PRIVATE_DIR


def test_a_stored_copy_restores_into_an_empty_slot_folder(rendered, monkeypatch, checked, executed):
    copy = {"grant": json.dumps(GRANT), "account": json.dumps(PREFERRED), "epoch": "2"}
    login.home(1).mkdir(parents=True)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if number == 1 else {})
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert json.loads((login.home(1) / login.CREDENTIALS).read_text()) == {login.GRANT: GRANT}


def test_a_stored_copy_never_restores_into_a_slot_a_master_holds(rendered, monkeypatch, checked, executed):
    copy = {"grant": json.dumps(GRANT), "account": json.dumps(PREFERRED), "epoch": "2"}
    login.root(1).mkdir(parents=True)
    _master_holds(1)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: "bao")
    monkeypatch.setattr(login, "stored", lambda bao, number=None: copy if number == 1 else {})
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert not (login.home(1) / login.CREDENTIALS).exists()


def test_unranked_logins_follow_the_ranked_ones_by_slot_number(rendered, monkeypatch, checked, executed):
    _slot(1, {"emailAddress": "zed@example.com"})
    _slot(2, {"emailAddress": "amy@example.com"})
    _slot(3, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    monkeypatch.delenv(login.ORDER_ENV)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["thecloudclockworkatgmail_com", "zedatexample_com"]


def test_no_usable_login_refuses_with_every_reason_and_never_routes_a_token(rendered, monkeypatch, executed):
    from scripts.claude_quota_balancer import RoutingError

    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(
        master_logins, "left", _left({"nestor_coltatgmail_com": 3.0, "thecloudclockworkatgmail_com": 60.0})
    )

    def check(environ, account, run=None):
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", check)
    with pytest.raises(RoutingError) as refused:
        claude_ai.launch_claude("/opt/claude", [], _environ(rendered, AH_CC_TOKEN_workeratexample_com="x"), "")
    assert str(refused.value) == (
        f"no usable claude ai login: thecloudclockworkatgmail_com: {native_login.EXPIRED}; "
        f"nestor_coltatgmail_com: {native_login.EXPIRED}"
    )
    assert executed == []


def test_no_stored_login_refuses_naming_the_login_command(rendered, executed):
    from scripts.claude_quota_balancer import RoutingError

    with pytest.raises(RoutingError, match="^no claude ai login is stored: run agentihooks claude login --master$"):
        claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    assert executed == []


def test_a_chosen_slot_wins_over_the_login_order(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import install

    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda *_: 80.0)
    claude_ai.launch_claude("/opt/claude", ["--slot", "2", "-r"], _environ(rendered), "")
    assert [account for account, _, _ in checked] == ["thecloudclockworkatgmail_com"]
    assert executed[0][2][claude_ai.STORE] == str(login.home(2))
    assert executed[0][1] == install._claude_command("/opt/claude", [*login.SETTINGS, "-r"])
    assert capsys.readouterr().out == "[agenti] account=thecloudclockworkatgmail_com route=claude-ai slot=2\n"


def test_a_chosen_slot_routes_without_reading_its_quota(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _slot(1, PREFERRED)
    _slot(2, SECOND)

    def unread(*_: object) -> float:
        raise AssertionError("a chosen slot never reads quota")

    monkeypatch.setattr(master_logins, "left", unread)
    monkeypatch.setattr(master_logins, "week_left", unread)
    assert claude_ai.prepare(_environ(rendered), rendered.parent, 1)[1:] == ("nestor_coltatgmail_com", 1)
    assert [account for account, _, _ in checked] == ["nestor_coltatgmail_com"]
    assert capsys.readouterr().err == ""


def test_every_spent_login_still_routes_on_the_first_in_order(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _slot(1, SECOND)
    _slot(2, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda *_: 3.0)
    assert claude_ai.prepare(_environ(rendered), rendered.parent)[1:] == ("nestor_coltatgmail_com", 2)
    assert capsys.readouterr().err == "[agenti] nestor_coltatgmail_com has 3% left; routing on it anyway\n"


def test_an_empty_chosen_slot_refuses_naming_the_slot(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, executed: list[tuple[str, list[str], dict[str, str]]]
) -> None:
    from scripts.claude_quota_balancer import RoutingError

    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda *_: 80.0)
    with pytest.raises(RoutingError, match="^master login slot 3 holds no login$"):
        claude_ai.launch_claude("/opt/claude", ["--slot=3"], _environ(rendered), "")
    assert executed == []


@pytest.mark.parametrize("chosen", ["0", "9", "two", ""])
def test_a_chosen_slot_outside_the_slot_range_refuses(
    rendered: Path, executed: list[tuple[str, list[str], dict[str, str]]], chosen: str
) -> None:
    from scripts.claude_quota_balancer import RoutingError

    _slot(1, PREFERRED)
    with pytest.raises(RoutingError) as refused:
        claude_ai.launch_claude("/opt/claude", ["--slot", chosen], _environ(rendered), "")
    assert str(refused.value) == f"master login slot {chosen} is outside 1 to {login.MAX_SLOTS}"
    assert executed == []


def test_a_trailing_slot_flag_without_a_value_refuses(
    rendered: Path, executed: list[tuple[str, list[str], dict[str, str]]]
) -> None:
    from scripts.claude_quota_balancer import RoutingError

    _slot(1, PREFERRED)
    with pytest.raises(RoutingError) as refused:
        claude_ai.launch_claude("/opt/claude", ["-r", "--slot"], _environ(rendered), "")
    assert str(refused.value) == f"master login slot  is outside 1 to {login.MAX_SLOTS}"
    assert executed == []


def test_settings_that_bring_back_a_credential_refuse_before_any_login_is_read(rendered, monkeypatch, executed):
    from scripts.claude_quota_balancer import RoutingError

    _slot(1, PREFERRED)
    (rendered / "settings.json").write_text('{"apiKeyHelper": "/bin/key"}')
    monkeypatch.setattr(master_logins, "left", lambda account, now: pytest.fail("quota read before refusal"))
    with pytest.raises(RoutingError, match="sets apiKeyHelper$"):
        claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")


def test_a_launch_without_an_agent_name_builds_a_home_by_process(rendered, monkeypatch, checked, executed):
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], {"CLAUDE_CONFIG_DIR": str(rendered)}, "")
    assert executed[0][2]["CLAUDE_CONFIG_DIR"] == str(
        login.root(1).parent / "claude-ai" / f"pid_{os.getpid()}" / "claude"
    )


def test_the_launch_report_is_rehomed_to_the_standalone_home(rendered, monkeypatch, checked, executed, tmp_path: Path):
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    report = tmp_path / "route-report"
    report.write_text(json.dumps({"profile": "planner", "harness": "claude", "state": "pending"}))
    seen = []
    monkeypatch.setattr(binding, "rehome", lambda report, home, shared=False: seen.append((str(report), home, shared)))
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered, AGENTIHOOKS_PROFILE_REPORT=str(report)), "")
    assert seen == [(str(report), login.root(1).parent / "claude-ai" / "s_251025" / "claude", False)]


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_a_validated_report_from_an_earlier_launch_skips_the_rehome(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
    tmp_path: Path,
) -> None:
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    report = tmp_path / "stale-report"
    report.write_text(json.dumps({"profile": "planner", "harness": "claude", "state": "validated"}))
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered, AGENTIHOOKS_PROFILE_REPORT=str(report)), "")
    assert executed != []
    assert json.loads(report.read_text()) == {"profile": "planner", "harness": "claude", "state": "validated"}


@pytest.mark.feature("claude-ai-manual-launch-rehome-evidence-guard")
def test_a_pending_report_on_a_home_without_binding_evidence_still_refuses(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[tuple[str, list[str], dict[str, str]]],
    tmp_path: Path,
) -> None:
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    report = tmp_path / "pending-report"
    report.write_text(json.dumps({"profile": "planner", "harness": "claude", "state": "pending"}))
    with pytest.raises(ValueError, match="profile mismatch in rendered binding"):
        claude_ai.launch_claude("/opt/claude", [], _environ(rendered, AGENTIHOOKS_PROFILE_REPORT=str(report)), "")
    assert executed == []


def test_the_claude_launcher_hands_the_route_over_without_holding_the_route_lock(tmp_path, monkeypatch):
    import fcntl

    from scripts import install

    seen = []
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda _: tmp_path / "quota.json")
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/opt/{name}")

    def launch(*args):
        with (tmp_path / "claude-route.lock").open("a+") as waiting:
            fcntl.flock(waiting, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(args)

    monkeypatch.setattr(claude_ai, "launch_claude", launch)
    install.cmd_claude(["--route", "claude-ai", "--agentihooks-fallback-bare", "--version"])
    assert seen == [("/opt/claude", ["--version"], install.os.environ, "")]


def test_the_interactive_route_still_launches_under_the_route_lock(tmp_path, monkeypatch):
    import fcntl

    from scripts import install
    from scripts.routing import interactive

    seen = []
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda _: tmp_path / "quota.json")
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/opt/{name}")

    def launch(*args):
        with (tmp_path / "claude-route.lock").open("a+") as waiting, pytest.raises(BlockingIOError):
            fcntl.flock(waiting, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen.append(args)

    monkeypatch.setattr(interactive, "launch_claude", launch)
    install.cmd_claude(["--route", "interactive", "--version"])
    assert seen == [("/opt/claude", ["--version"], install.os.environ, "")]


def _plain_shell(tmp_path, monkeypatch):
    operator, decoy = tmp_path / "operator", tmp_path / "process-claude"
    (operator / ".claude").mkdir(parents=True)
    (operator / ".claude" / "settings.json").write_text("{}")
    (operator / ".claude" / "CLAUDE.md").write_text("operator persona")
    (operator / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True}))
    decoy.mkdir()
    (decoy / "settings.json").write_text('{"apiKeyHelper": "/bin/decoy"}')
    (decoy / "CLAUDE.md").write_text("process persona")
    (decoy / ".claude.json").write_text(json.dumps({"decoy": True}))
    monkeypatch.setenv("HOME", str(operator))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: operator))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(decoy))
    for name in ("CLAUDE_CODE_HOME_DIR", "AGENTIHOOKS_CLAUDE_HOME"):
        monkeypatch.delenv(name, raising=False)
    return operator


def test_prepare_with_no_claude_config_dir_picks_a_stored_login_from_the_default_home(tmp_path, monkeypatch, checked):
    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    child, found, number = claude_ai.prepare({"HOME": str(operator), "AGENTIHOOKS_AGENT_NAME": "s-251026"}, tmp_path)
    target = login.root(1).parent / "claude-ai" / "s_251026" / "claude"
    assert (found, number) == ("nestor_coltatgmail_com", 1)
    assert child["CLAUDE_CONFIG_DIR"] == str(target)
    assert child[claude_ai.STORE] == str(login.home(1))
    assert (target / "CLAUDE.md").read_text() == "operator persona"
    assert json.loads((target / login.CONFIG).read_text()) == {
        "hasCompletedOnboarding": True,
        login.ACCOUNT: PREFERRED,
    }


def test_default_home_settings_that_bring_back_a_credential_refuse(tmp_path, monkeypatch, executed):
    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    (operator / ".claude" / "settings.json").write_text('{"apiKeyHelper": "/bin/key"}')
    with pytest.raises(login.LoginRefused) as refused:
        claude_ai.prepare({"HOME": str(operator)}, tmp_path)
    assert str(refused.value) == login.API_HELPER.format(path=operator / ".claude" / "settings.json")


def test_the_resume_flag_passes_through_from_a_plain_shell(tmp_path, monkeypatch, checked, executed):
    from scripts import install

    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", ["-r"], {"HOME": str(operator)}, "")
    assert executed[0][1] == install._claude_command("/opt/claude", [*login.SETTINGS, "-r"])


def test_a_conversation_written_under_the_route_home_survives_the_next_launch(tmp_path, monkeypatch, checked, executed):
    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    environ = {"HOME": str(operator), "AGENTIHOOKS_AGENT_NAME": "s-251026"}
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    target = Path(executed[0][2]["CLAUDE_CONFIG_DIR"])
    for name in ("projects", "sessions"):
        assert (target / name).readlink() == operator / ".claude" / name
    (target / "projects" / "repo").mkdir()
    (target / "projects" / "repo" / "conversation.jsonl").write_text("resumed\n")
    (target / "sessions" / "1.json").write_text("{}")
    claude_ai.launch_claude("/opt/claude", ["-r"], environ, "")
    assert Path(executed[1][2]["CLAUDE_CONFIG_DIR"]) == target
    assert (target / "projects" / "repo" / "conversation.jsonl").read_text() == "resumed\n"
    assert (operator / ".claude" / "projects" / "repo" / "conversation.jsonl").read_text() == "resumed\n"
    assert (operator / ".claude" / "sessions" / "1.json").read_text() == "{}"


def test_the_route_home_links_a_rendered_home_folder_to_where_it_points(
    rendered, tmp_path, monkeypatch, checked, executed
):
    shared = tmp_path / "operator-claude" / "projects"
    (rendered / "projects").symlink_to(shared)
    (rendered / "plugins" / "kit" / "sessions").mkdir(parents=True)
    (rendered / "plugins" / "kit" / "sessions" / "notes.json").write_text("{}")
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    claude_ai.launch_claude("/opt/claude", [], _environ(rendered), "")
    target = Path(executed[0][2]["CLAUDE_CONFIG_DIR"])
    assert (target / "projects").readlink() == shared
    assert shared.is_dir()
    assert (target / "sessions").readlink() == rendered / "sessions"
    assert (rendered / "sessions").is_dir()
    assert (target / "plugins" / "kit" / "sessions").is_dir()
    assert not (target / "plugins" / "kit" / "sessions").is_symlink()
    assert (target / "plugins" / "kit" / "sessions" / "notes.json").read_text() == "{}"


def test_conversations_copied_into_an_older_route_home_move_to_the_default_folder(
    tmp_path, monkeypatch, checked, executed
):
    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    shared = operator / ".claude" / "projects" / "repo"
    shared.mkdir(parents=True)
    (shared / "kept.jsonl").write_text("operator\n")
    folder = login.root(1).parent / "claude-ai" / "s_251026"
    older = login._rebuild(folder, operator / ".claude")
    assert not (older / "projects").is_symlink()
    (shared / "appended.jsonl").write_text("operator\n")
    os.utime(shared / "appended.jsonl", (1000, 1000))
    (older / "projects" / "repo" / "kept.jsonl").write_text("same age\n")
    os.utime(older / "projects" / "repo" / "kept.jsonl", (2000, 2000))
    os.utime(shared / "kept.jsonl", (2000, 2000))
    (older / "projects" / "repo" / "appended.jsonl").write_text("operator\nresumed\n")
    os.utime(older / "projects" / "repo" / "appended.jsonl", (3000, 3000))
    (older / "projects" / "repo" / "resumed.jsonl").write_text("resumed\n")
    (older / "projects" / "repo" / "link.jsonl").symlink_to(tmp_path / "gone.jsonl")
    (tmp_path / "outside.jsonl").write_text("outside\n")
    (older / "projects" / "repo" / "outside.jsonl").symlink_to(tmp_path / "outside.jsonl")
    (older / "projects" / "repo" / "kept-link.jsonl").symlink_to(tmp_path / "outside.jsonl")
    (shared / "kept-link.jsonl").write_text("operator\n")
    (older / "sessions").mkdir()
    (older / "sessions" / "1.json").write_text("{}")
    claude_ai.launch_claude("/opt/claude", [], {"HOME": str(operator), "AGENTIHOOKS_AGENT_NAME": "s-251026"}, "")
    target = Path(executed[0][2]["CLAUDE_CONFIG_DIR"])
    assert target == older
    assert (target / "projects").readlink() == operator / ".claude" / "projects"
    assert (shared / "kept.jsonl").read_text() == "operator\n"
    assert (shared / "kept.jsonl").stat().st_mtime == 2000
    assert (shared / "resumed.jsonl").read_text() == "resumed\n"
    assert (shared / "appended.jsonl").read_text() == "operator\nresumed\n"
    assert not (shared / "link.jsonl").is_symlink()
    assert not (shared / "outside.jsonl").exists()
    assert (shared / "kept-link.jsonl").read_text() == "operator\n"
    assert (operator / ".claude" / "sessions" / "1.json").read_text() == "{}"


def _slot_home(name: str) -> Path:
    return login.root(1).parent / "claude-ai" / name / "claude"


@pytest.mark.feature("claude-ai-slot-links-home")
@pytest.mark.parametrize("inside", ["slot", "master login"])
def test_a_launch_from_inside_a_login_folder_links_to_the_main_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
    inside: str,
) -> None:
    main = _plain_shell(tmp_path, monkeypatch) / ".claude"
    (main / "rules").mkdir()
    (main / "rules" / "one.md").write_text("old rule")
    (main / "settings.json").write_text("{}")
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    environ = {"HOME": str(main.parent), "AGENTIHOOKS_AGENT_NAME": "quick"}
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    target = _slot_home("quick")
    for name in ("CLAUDE.md", "rules", "settings.json"):
        assert (target / name).readlink() == main / name
    (main / "CLAUDE.md").write_text("new persona")
    (main / "rules" / "one.md").write_text("new rule")
    assert (target / "CLAUDE.md").read_text() == "new persona"
    assert (target / "rules" / "one.md").read_text() == "new rule"
    caller = target if inside == "slot" else login.home(1)
    within = {**environ, "CLAUDE_CONFIG_DIR": str(caller), claude_ai.STORE: str(login.home(1))}
    claude_ai.launch_claude("/opt/claude", [], within, "")
    assert executed[1][2]["CLAUDE_CONFIG_DIR"] == str(target)
    assert executed[1][2][claude_ai.STORE] == str(login.home(1))
    for name in ("CLAUDE.md", "rules", "settings.json"):
        assert (target / name).readlink() == main / name
    assert (target / "CLAUDE.md").read_text() == "new persona"
    assert sorted(path.name for path in target.parent.iterdir()) == ["claude", login.LOCK]


@pytest.mark.feature("claude-ai-slot-links-home")
def test_two_slots_on_one_main_folder_keep_their_own_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
) -> None:
    operator = _plain_shell(tmp_path, monkeypatch)
    _slot(1, PREFERRED)
    _slot(2, SECOND)
    (operator / ".claude" / login.CREDENTIALS).write_text("{}")
    before = (operator / ".claude.json").read_text()
    for number in ("1", "2"):
        environ = {"HOME": str(operator), "AGENTIHOOKS_AGENT_NAME": f"seat{number}"}
        claude_ai.launch_claude("/opt/claude", ["--slot", number], environ, "")
    for number, account in ((1, PREFERRED), (2, SECOND)):
        target = _slot_home(f"seat{number}")
        assert json.loads((target / login.CONFIG).read_text())[login.ACCOUNT] == account
        assert not (target / login.CONFIG).is_symlink()
        assert not (target / login.CREDENTIALS).exists()
        assert executed[number - 1][2][claude_ai.STORE] == str(login.home(number))
    assert (operator / ".claude.json").read_text() == before


@pytest.mark.feature("claude-ai-slot-links-home")
def test_an_old_copied_slot_folder_is_set_aside_and_its_session_files_survive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
) -> None:
    main = _plain_shell(tmp_path, monkeypatch) / ".claude"
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    older = login._rebuild(_slot_home("quick").parent, main)
    (older / "CLAUDE.md").write_text("four days old")
    (older / login.CREDENTIALS).write_text("private")
    for name in ("projects/repo", "session-env/s1", "shell-snapshots"):
        (older / name).mkdir(parents=True)
        (older / name / "kept").write_text(name)
    (main / "CLAUDE.md").write_text("today")
    environ = {"HOME": str(main.parent), "AGENTIHOOKS_AGENT_NAME": "quick", "CLAUDE_CONFIG_DIR": str(older)}
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    assert (older / "CLAUDE.md").readlink() == main / "CLAUDE.md"
    assert (older / "CLAUDE.md").read_text() == "today"
    assert (older / login.CREDENTIALS).read_text() == "private"
    for name in ("projects/repo", "session-env/s1", "shell-snapshots"):
        assert (main / name / "kept").read_text() == name
        assert (older / name / "kept").read_text() == name
    [aside] = older.parent.glob("copy-*")
    assert (aside / "CLAUDE.md").read_text() == "four days old"


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_slot_keeps_a_real_plans_folder_and_no_file_fetched_for_another_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
) -> None:
    main = _plain_shell(tmp_path, monkeypatch) / ".claude"
    (main / "plans").mkdir()
    (main / "plans" / "main.md").write_text("main plan")
    fetched = ("policy-limits.json", "policy-limits.json.stamp.json", "remote-settings.json.synced-at")
    for name in fetched:
        (main / name).write_text("main account")
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    environ = {"HOME": str(main.parent), "AGENTIHOOKS_AGENT_NAME": "quick"}
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    plans = _slot_home("quick") / "plans"
    assert not plans.is_symlink()
    assert not [name for name in fetched if (plans.parent / name).exists()]
    (plans / "slot.md").write_text("slot plan")
    (plans.parent / "remote-settings.json").write_text("slot account")
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    assert (plans / "slot.md").read_text() == "slot plan" and not (plans / "slot.md").is_symlink()
    assert (plans / "main.md").readlink() == main / "plans" / "main.md"
    assert not (main / "remote-settings.json").exists()


@pytest.mark.feature("claude-ai-slot-links-home")
def test_a_file_a_slot_session_made_moves_to_the_main_folder_at_the_next_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
) -> None:
    main = _plain_shell(tmp_path, monkeypatch) / ".claude"
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda account, now: 50.0)
    environ = {"HOME": str(main.parent), "AGENTIHOOKS_AGENT_NAME": "quick"}
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    target = _slot_home("quick")
    (target / "keybindings.json").write_text("made in the slot")
    (target / "backups").mkdir()
    (target / "CLAUDE.md").unlink()
    (target / "CLAUDE.md").write_text("replaced in the slot")
    claude_ai.launch_claude("/opt/claude", [], environ, "")
    assert (main / "keybindings.json").read_text() == "made in the slot"
    assert (target / "keybindings.json").readlink() == main / "keybindings.json"
    assert (target / "CLAUDE.md").read_text() == (main / "CLAUDE.md").read_text() == "operator persona"
    assert not (main / "backups").exists()


def _front_door(rendered):
    return _environ(rendered, AGENTIHOOKS_PROFILE="master")


def test_an_expired_front_door_login_falls_back_to_a_quota_token_route(rendered, monkeypatch, executed, capsys):
    def expired(environ, cwd):
        raise login.LoginRefused(native_login.EXPIRED)

    tokens = []
    monkeypatch.setattr(claude_ai, "_front", expired)
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append((args, kwargs)))
    environ = _front_door(rendered)
    args = ["--name", "master 1 · rig", "--remote-control", "master 1 · rig"]
    claude_ai.launch_claude("/opt/claude", args, environ, "/run/route")
    assert tokens == [(("/opt/claude", args, environ, "/run/route"), {"forced": False})]
    assert executed == []
    assert capsys.readouterr() == ("", f"[agenti] claude ai login refused: {native_login.EXPIRED}\n")


def test_a_front_door_launch_ignores_a_chosen_slot_and_never_passes_it_on(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, executed: list[tuple[str, list[str], dict[str, str]]]
) -> None:
    from scripts import install

    environ = _front_door(rendered)
    monkeypatch.setattr(claude_ai, "_front", lambda environ, cwd: (dict(environ), "nestor_coltatgmail_com", 1))
    claude_ai.launch_claude("/opt/claude", ["--name", "master 1 · rig", "--slot", "9"], environ, "")
    assert executed[0][1] == install._claude_command("/opt/claude", [*login.SETTINGS, "--name", "master 1 · rig"])


def test_a_refused_login_outside_the_front_door_still_fails_the_route(rendered, monkeypatch):
    from scripts.claude_quota_balancer import RoutingError

    def expired(environ, cwd):
        raise login.LoginRefused(native_login.EXPIRED)

    monkeypatch.setattr(claude_ai, "prepare", expired)
    monkeypatch.setattr(login, "launch_token", lambda *args: pytest.fail("token fallback outside the front door"))
    with pytest.raises(RoutingError) as raised:
        claude_ai.launch_claude("/opt/claude", ["--name", "master 2 · rig"], _front_door(rendered), "")
    assert str(raised.value) == native_login.EXPIRED


FORCED = "--agentihooks-forced"
FLOOR_HELD = (
    "every stored master claude ai login is held by a live master (nestor_coltatgmail_com reserved at 2% of the week "
    "left): add one with agentihooks claude login --master"
)


def _at_the_master_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    _slot(1, PREFERRED)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    monkeypatch.setattr(master_logins, "week_left", lambda *_: 2.0)


DRAINED_HELD = (
    "every stored master claude ai login is held by a live master (thecloudclockworkatgmail_com drained): "
    "add one with agentihooks claude login --master"
)


def _drained(monkeypatch: pytest.MonkeyPatch) -> None:
    _slot(1, SECOND)
    monkeypatch.setattr(master_logins, "left", lambda *_: 100.0)
    monkeypatch.setattr(master_logins, "week_left", lambda *_: 2.0)


@pytest.mark.feature("forced-master-start")
def test_a_forced_front_door_launch_at_the_master_floor_starts_on_the_token_fallback(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[tuple[str, list[str], dict[str, str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from hooks.context import account_sessions
    from scripts import claude_quota_balancer as router

    _at_the_master_floor(monkeypatch)
    monkeypatch.setattr(account_sessions, "sessions_by_account", dict)
    picked: list[dict[str, object]] = []
    closed = [
        router.ProbeResult(account, "ok", "CLOSED", margin, router.QuotaWindow(), router.QuotaWindow(used))
        for account, margin, used in (("spentatexample_com", 1.0, 99.0), ("workeratexample_com", 3.0, 97.0))
    ]

    def master(environ: dict[str, str], **options: object) -> router.RouteDecision:
        picked.append(options)
        raise router.RoutingError("no Claude account has a free session under its quota band", closed)

    monkeypatch.setattr(router, "select_master_credential", master)
    report = tmp_path / "route"
    environ = {
        **_front_door(rendered),
        "AH_CC_TOKEN_spentatexample_com": "spent",
        "AH_CC_TOKEN_workeratexample_com": "routed",
    }
    claude_ai.launch_claude("/opt/claude", [FORCED, "--name", "master 1 · rig"], environ, str(report))
    assert picked == [{"claude_bin": "/opt/claude", "sessions": {}, "exclude": (router.API_ACCOUNT,)}]
    assert report.read_text().splitlines() == [
        "status=routed",
        "account=workeratexample_com",
        "placement=fallback",
        "remote_control=off",
    ]
    binary, argv, env = executed[0]
    assert (binary, FORCED in argv, env["CLAUDE_CODE_OAUTH_TOKEN"]) == ("/opt/claude", False, "routed")
    assert argv[-2:] == ["--name", "master 1 · rig"]
    out, err = capsys.readouterr()
    assert out == "[agenti] account=workeratexample_com route=token-fallback remote-control=off\n"
    assert f"[agenti] claude ai login refused: {FLOOR_HELD}" in err.splitlines()


@pytest.mark.feature("forced-master-start")
def test_a_forced_launch_hands_the_token_fallback_a_forced_start_without_the_flag(
    rendered: Path, monkeypatch: pytest.MonkeyPatch, executed: list[tuple[str, list[str], dict[str, str]]]
) -> None:
    _at_the_master_floor(monkeypatch)
    tokens: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append((args, kwargs)))
    environ = _front_door(rendered)
    claude_ai.launch_claude("/opt/claude", ["--name", "master 1 · rig", FORCED], environ, "/run/route")
    assert tokens == [(("/opt/claude", ["--name", "master 1 · rig"], environ, "/run/route"), {"forced": True})]
    assert executed == []


@pytest.mark.feature("forced-master-start")
def test_a_forced_launch_outside_the_front_door_also_takes_the_token_fallback(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def spent(environ: dict[str, str], cwd: Path) -> None:
        raise login.LoginRefused("no usable claude ai login: spent")

    tokens: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(claude_ai, "prepare", spent)
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append((args, kwargs)))
    environ = _front_door(rendered)
    claude_ai.launch_claude("/opt/claude", [FORCED, "--name", "master 2 · rig"], environ, "")
    assert tokens == [(("/opt/claude", ["--name", "master 2 · rig"], environ, ""), {"forced": True})]


@pytest.mark.feature("forced-master-start")
def test_an_unforced_front_door_launch_at_the_master_floor_still_fails_the_route(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.claude_quota_balancer import RoutingError

    _at_the_master_floor(monkeypatch)
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: pytest.fail("token fallback unforced"))
    with pytest.raises(RoutingError) as raised:
        claude_ai.launch_claude("/opt/claude", ["--name", "master 1 · rig"], _front_door(rendered), "")
    assert str(raised.value) == FLOOR_HELD


@pytest.mark.feature("front-door-drained-token-fallback")
def test_an_unforced_front_door_launch_with_every_login_drained_takes_the_token_fallback(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[tuple[str, list[str], dict[str, str]]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from hooks.context import account_sessions
    from scripts import claude_quota_balancer as router

    _drained(monkeypatch)
    monkeypatch.setattr(account_sessions, "sessions_by_account", dict)

    def master(environ: dict[str, str], **options: object) -> router.RouteDecision:
        return router.RouteDecision(router.Credential("AH_CC_TOKEN_workeratexample_com", "routed"), None, "cache")

    monkeypatch.setattr(router, "select_master_credential", master)
    report = tmp_path / "route"
    environ = {**_front_door(rendered), "AH_CC_TOKEN_workeratexample_com": "routed"}
    claude_ai.launch_claude("/opt/claude", ["--name", "master 1 · rig"], environ, str(report))
    assert report.read_text().splitlines() == [
        "status=routed",
        "account=workeratexample_com",
        "placement=fallback",
        "remote_control=off",
    ]
    binary, argv, env = executed[0]
    assert (binary, FORCED in argv, env["CLAUDE_CODE_OAUTH_TOKEN"]) == ("/opt/claude", False, "routed")
    out, err = capsys.readouterr()
    assert out == "[agenti] account=workeratexample_com route=token-fallback remote-control=off\n"
    assert f"[agenti] claude ai login refused: {DRAINED_HELD}" in err.splitlines()


@pytest.mark.feature("front-door-drained-token-fallback")
def test_a_drained_login_refusal_outside_the_front_door_still_fails_the_route(
    rendered: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.claude_quota_balancer import RoutingError

    def drained(environ: dict[str, str], cwd: Path) -> None:
        raise login.LoginRefused(DRAINED_HELD)

    monkeypatch.setattr(claude_ai, "prepare", drained)
    monkeypatch.setattr(
        login, "launch_token", lambda *args, **kwargs: pytest.fail("token fallback outside the front door")
    )
    with pytest.raises(RoutingError) as raised:
        claude_ai.launch_claude("/opt/claude", ["--name", "master 2 · rig"], _front_door(rendered), "")
    assert str(raised.value) == DRAINED_HELD


@pytest.mark.feature("master-login-pick-agrees-with-handoff-week-line")
def test_a_forced_front_door_start_leaves_a_second_login_at_the_hooks_week_line_for_the_token_fallback(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    executed: list[tuple[str, list[str], dict[str, str]]],
) -> None:
    from hooks import config as hooks_config

    _slot(1, PREFERRED)
    _slot(2, SECOND)
    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 97.0, now))
    monkeypatch.setattr(master_logins, "left", lambda *_: 3.0)
    monkeypatch.setattr(master_logins, "week_left", lambda *_: 3.0)
    monkeypatch.setattr(native_login, "check", lambda *_args, **_kwargs: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    tokens: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append((args, kwargs)))
    environ = {**_front_door(rendered), "AH_CC_TOKEN_workeratexample_com": "routed"}
    claude_ai.launch_claude("/opt/claude", [FORCED, "--name", "master 1 · rig"], environ, "")
    assert tokens == [(("/opt/claude", ["--name", "master 1 · rig"], environ, ""), {"forced": True})]
    assert executed == []


@pytest.mark.feature("login-session-quota-reading-account")
def test_a_quick_session_from_a_shell_naming_another_account_stores_its_reading_under_its_own_login(
    rendered: Path,
    monkeypatch: pytest.MonkeyPatch,
    checked: list[tuple[str, str, str]],
    executed: list[tuple[str, list[str], dict[str, str]]],
    tmp_path: Path,
) -> None:
    from hooks.context import quota_usage
    from scripts.quick import launch, registry

    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(master_logins, "left", lambda *_: 80.0)
    _slot(1, PREFERRED)
    seat = registry.Seat(1, "master", "w1:p1", "claude", "quick-proof-master")
    shell = {"CLAUDE_CONFIG_DIR": str(rendered), "AGENTIHOOKS_ROUTE_ACCOUNT": "nestor_coltatthecloudclockwork_com"}
    started = launch.environ(shell, tmp_path, registry.Swarm("quick-proof", str(tmp_path), (seat,)), seat)
    claude_ai.launch_claude("/opt/claude", [], {**started, "AGENTIHOOKS_AGENT_NAME": seat.name}, "")
    limits = {"seven_day": {"used_percentage": 34, "resets_at": 9_000}}
    quota_usage.record_rate_limits("quick-session", limits, executed[0][2])
    saved = json.loads((tmp_path / "ah" / "quota_usage" / "quick-session.json").read_text())
    assert [account for account, _, _ in checked] == ["nestor_coltatgmail_com"]
    assert saved["account"] == "nestor_coltatgmail_com"
