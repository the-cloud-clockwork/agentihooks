import json
import os
from pathlib import Path

import pytest

from scripts import init_agent, master_logins, openbao_kv
from scripts import master_claude_login as login
from scripts.routing import claude_ai, native_login


@pytest.mark.parametrize("route", [[], ["--route", "master-login"], ["--route", "worker"], ["--route=worker"]])
def test_front_door_command_forces_only_claude_ai(tmp_path, route):
    command, _ = init_agent._agent_command(
        init_agent.AgentSpec(profile="master", title="master 1 · rig", auth="worker"),
        tmp_path / "report",
        "master-123",
        [*route, "--model", "opus"],
        {},
        tmp_path,
    )
    assert command.count("--route") == 1
    assert command[command.index("--route") + 1] == "claude-ai"
    assert "--route=worker" not in command
    assert "--agentihooks-fallback-bare" not in command
    assert command[-2:] == ["--model", "opus"]


def test_launch_check_command_matches_the_launch_function(capsys):
    from scripts import front_door_route

    assert front_door_route.main(["--profile", "master", "--name", "master 1 · rig", "--", "--route", "worker"]) == 0
    assert json.loads(capsys.readouterr().out) == ["--route", "claude-ai"]


@pytest.mark.parametrize(
    "profile,name", [("engineer", "master 1 · rig"), ("master", "master 2 · rig"), ("master", "master-123")]
)
def test_other_launches_keep_their_route(profile, name):
    from scripts import front_door_route

    flags = ["--route", "worker", "--model", "opus"]
    assert front_door_route.check(profile, name, flags) == flags


def test_codex_keeps_its_route_under_a_master_profile():
    from scripts import front_door_route

    assert front_door_route.check("master", "master 1 · rig", ["--route", "worker"], "codex") == ["--route", "worker"]


@pytest.fixture
def shared_login(tmp_path, monkeypatch):
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
    monkeypatch.setattr(master_logins, "left", lambda *_: 80.0)
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    monkeypatch.setenv(login.ORDER_ENV, "one@example.com,two@example.com")
    rendered = tmp_path / "profiles" / "master" / "claude"
    rendered.mkdir(parents=True)
    (rendered / "settings.json").write_text("{}")
    (rendered / login.CONFIG).write_text("{}")
    for number, email in ((1, "one@example.com"), (2, "two@example.com")):
        target = login.home(number)
        target.mkdir(parents=True)
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "fixture"}}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": email}}))
        (target.parent / login.OWNER).write_text(json.dumps({"holders": {"master@old": 999999999}, "epoch": 3}))
    return {
        "CLAUDE_CONFIG_DIR": str(rendered),
        "AGENTIHOOKS_PROFILE": "master",
        "AGENTIHOOKS_AGENT_NAME": "master@successor",
        "AH_CC_TOKEN_workeratexample_com": "fixture",
        "CLAUDE_CODE_OAUTH_TOKEN": "fixture",
    }


def test_front_door_reclaims_dead_holders_and_uses_shared_login(shared_login, monkeypatch):
    executed = []
    monkeypatch.setattr("scripts.hive.account_slots.execute", lambda h, a, env, invoke: invoke(env))
    monkeypatch.setattr(claude_ai.os, "execvpe", lambda binary, argv, env: executed.append((argv, env)))
    claude_ai.launch_claude("claude", ["--name", "master 1 · rig"], shared_login, "")
    argv, env = executed[0]
    assert env["CLAUDE_CONFIG_DIR"] == str(login.home(1))
    assert login.holders(login.root(1)) == {"master@successor": os.getpid()}
    assert login._read(login.root(1) / login.OWNER)["holders"] == {"master@successor": os.getpid()}
    assert not any(key.startswith(("AH_CC_TOKEN_", "CLAUDE_CODE_OAUTH_TOKEN")) for key in env)
    assert json.loads((Path(env["CLAUDE_CONFIG_DIR"]) / login.CONFIG).read_text())[login.ACCOUNT] == {
        "emailAddress": "one@example.com"
    }
    assert argv[-2:] == ["--name", "master 1 · rig"]


def test_front_door_without_login_refuses_and_never_executes(tmp_path, monkeypatch):
    from scripts.claude_quota_balancer import RoutingError

    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(login, "MANAGED", tmp_path / "no-managed.json")
    monkeypatch.setattr(openbao_kv, "from_env", lambda _: None)
    monkeypatch.setattr(login, "_offered", lambda _: {})
    monkeypatch.setattr(login, "_adopt", lambda: None)
    executed = []
    monkeypatch.setattr(claude_ai.os, "execvpe", lambda *args: executed.append(args))
    with pytest.raises(RoutingError) as refused:
        claude_ai.launch_claude(
            "claude",
            ["--name", "master 1 · rig"],
            {"AGENTIHOOKS_PROFILE": "master", "AGENTIHOOKS_AGENT_NAME": "master@next"},
            "",
        )
    assert str(refused.value) == login.NO_LOGIN
    assert executed == []


@pytest.mark.parametrize("flags", [["--name", "master 1 · rig"], ["--profile", "master"]])
def test_launch_check_requires_both_identity_fields(flags):
    from scripts import front_door_route

    with pytest.raises(SystemExit) as refused:
        front_door_route.main(flags)
    assert refused.value.code == 2


def test_launch_check_removes_a_trailing_route_flag():
    from scripts import front_door_route

    assert front_door_route.check("master", "master 1 · rig", ["--model", "opus", "--route"]) == [
        "--route",
        "claude-ai",
        "--model",
        "opus",
    ]


@pytest.mark.feature("front-door-next-slot")
@pytest.mark.parametrize("moved", [False, True])
def test_front_login_takes_the_slot_the_check_or_move_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moved: bool
) -> None:
    from unittest.mock import Mock

    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next"}
    found = "three" if moved else "two"
    claimed, usable = tmp_path / "two", tmp_path / found
    child = {"CLAUDE_CONFIG_DIR": str(usable)}
    prepare = Mock(return_value=(claimed, "two"))
    checked = Mock(return_value=not moved)
    move = Mock(return_value=(usable, found))
    build = Mock(return_value=child)
    release = Mock()
    monkeypatch.setattr(login, "prepare", prepare)
    monkeypatch.setattr(login, "checked", checked)
    monkeypatch.setattr(login, "move", move)
    monkeypatch.setattr(login, "child", build)
    monkeypatch.setattr(login, "release", release)
    monkeypatch.setattr(login, "numbers", lambda: [1, 2, 3])
    monkeypatch.setattr(login, "home", lambda number: tmp_path / {1: "one", 2: "two", 3: "three"}[number])
    assert claude_ai._front(environ, tmp_path) == (child, found, 3 if moved else 2)
    prepare.assert_called_once_with(environ, tmp_path)
    checked.assert_called_once_with(claimed, environ, "two")
    assert move.call_args_list == ([((environ, tmp_path, claimed),)] if moved else [])
    build.assert_called_once_with(environ, usable, found)
    release.assert_not_called()


@pytest.mark.feature("front-door-next-slot")
def test_front_login_releases_its_claim_and_refuses_when_every_slot_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next"}
    claimed = tmp_path / "two"
    release = Mock()
    monkeypatch.setattr(login, "prepare", lambda *_: (claimed, "two"))
    monkeypatch.setattr(login, "checked", lambda *_: False)
    monkeypatch.setattr(login, "move", lambda *_: None)
    monkeypatch.setattr(login, "child", lambda *_: pytest.fail("a refused front door launch builds no child"))
    monkeypatch.setattr(login, "release", release)
    with pytest.raises(login.LoginRefused) as refused:
        claude_ai._front(environ, tmp_path)
    assert str(refused.value) == native_login.EXPIRED
    release.assert_called_once_with(claimed, environ)


@pytest.fixture
def three_logins(shared_login: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.setenv(login.ORDER_ENV, "two@example.com,three@example.com,one@example.com")
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    target = login.home(3)
    target.mkdir(parents=True)
    (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: {"refreshToken": "fixture"}}))
    (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": "three@example.com"}}))
    return shared_login


@pytest.mark.feature("front-door-next-slot")
@pytest.mark.parametrize("revoked", [False, True])
def test_front_door_moves_from_a_slot_failing_its_check_to_the_next_stored_login(
    three_logins: dict[str, str], monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    def check(environ: dict[str, str], found: str) -> dict[str, object]:
        if not revoked and environ.get("CLAUDE_CONFIG_DIR") == str(login.home(2)):
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    executed, tokens = [], []
    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(
        native_login, "rejected", lambda environ, found: environ.get("CLAUDE_CONFIG_DIR") == str(login.home(2))
    )
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append(args))
    monkeypatch.setattr("scripts.hive.account_slots.execute", lambda h, a, env, invoke: invoke(env))
    monkeypatch.setattr(claude_ai.os, "execvpe", lambda binary, argv, env: executed.append(env))
    claude_ai.launch_claude("claude", ["--name", "master 1 · rig"], three_logins, "")
    (env,) = executed
    assert env["CLAUDE_CONFIG_DIR"] == str(login.home(3))
    assert not any(key.startswith(("AH_CC_TOKEN_", "CLAUDE_CODE_OAUTH_TOKEN")) for key in env)
    assert tokens == []
    assert login.failed(2)
    assert not login.failed(3)
    assert "master@successor" not in login.holders(login.root(2))
    assert login.holders(login.root(3)) == {"master@successor": os.getpid()}


@pytest.mark.feature("front-door-next-slot")
def test_front_door_takes_the_token_fallback_only_after_every_stored_login_fails_its_check(
    three_logins: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[str | None] = []
    executed: list[object] = []
    tokens: list[dict[str, object]] = []

    def expired(environ: dict[str, str], found: str) -> dict[str, object]:
        checked.append(environ.get("CLAUDE_CONFIG_DIR"))
        raise native_login.LoginError(native_login.EXPIRED)

    monkeypatch.setattr(native_login, "check", expired)
    monkeypatch.setattr(login, "launch_token", lambda *args, **kwargs: tokens.append(kwargs))
    monkeypatch.setattr(claude_ai.os, "execvpe", lambda *args: executed.append(args))
    claude_ai.launch_claude("claude", ["--name", "master 1 · rig"], three_logins, "")
    assert tokens == [{"forced": False}]
    assert executed == []
    assert sorted(set(checked)) == sorted(str(login.home(number)) for number in (1, 2, 3))
    assert all(login.failed(number) for number in (1, 2, 3))
    assert not any("master@successor" in login.holders(login.root(number)) for number in (1, 2, 3))


@pytest.mark.parametrize("named", [False, True])
def test_front_launch_classifies_the_title_after_other_flags(monkeypatch, named):
    from unittest.mock import Mock

    from scripts import install

    environ = {"AGENTIHOOKS_PROFILE": "master"}
    args = ["--model", "opus", *(["--name", "master 1 · rig"] if named else [])]
    front = Mock(return_value=(environ, "shared", 2))
    standalone = Mock(return_value=(environ, "standalone", 1))
    execute = Mock()
    monkeypatch.setattr(claude_ai, "_front", front)
    monkeypatch.setattr(claude_ai, "prepare", standalone)
    monkeypatch.setattr("scripts.hive.account_slots.execute", execute)
    monkeypatch.setattr(install, "_write_route_report", Mock())
    claude_ai.launch_claude("claude", args, environ, "")
    selected, other = (front, standalone) if named else (standalone, front)
    selected.assert_called_once_with(environ, Path.cwd())
    other.assert_not_called()
    assert execute.call_args.args[:3] == ("claude", "shared" if named else "standalone", environ)
