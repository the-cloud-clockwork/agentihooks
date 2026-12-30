import json
import os
from pathlib import Path

import pytest

from scripts import aicode_tokens, init_agent, master_logins, openbao_kv
from scripts import master_claude_login as login
from scripts.claude_config import ROUTE_FOLDER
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
    "profile,name", [("engineer", "master 1 · rig"), ("engineer", "master 2 · rig"), ("master", "slave@a1b2c3-0002")]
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
    linked = login.hooks_config.AGENTIHOOKS_HOME / ROUTE_FOLDER / aicode_tokens.slug("master@successor") / "claude"
    assert env["CLAUDE_CONFIG_DIR"] == str(linked)
    assert env[claude_ai.STORE] == str(login.home(1))
    assert login.holders(login.root(1)) == {"master@successor": os.getpid()}
    assert login._read(login.root(1) / login.OWNER)["holders"] == {"master@successor": os.getpid()}
    assert not any(key.startswith(("AH_CC_TOKEN_", "CLAUDE_CODE_OAUTH_TOKEN")) for key in env)
    assert json.loads((linked / login.CONFIG).read_text())[login.ACCOUNT] == {"emailAddress": "one@example.com"}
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


@pytest.mark.feature("mcp-operator-workflows")
@pytest.mark.parametrize("expired", [False, True])
def test_front_login_checks_the_claim_and_releases_it_on_auth_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expired: bool
) -> None:
    from unittest.mock import Mock

    monkeypatch.chdir(tmp_path)
    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next", "PWD": str(tmp_path / "profile-home")}
    target = tmp_path / "two"
    linked = tmp_path / "linked"
    base_child = {"CLAUDE_CONFIG_DIR": str(linked), "AH_ROUTE_INTERACTIVE_two": "1"}
    child = {**base_child, claude_ai.STORE: str(target), "PWD": str(tmp_path), "AGENTIHOOKS_CALLER_CWD": str(tmp_path)}
    prepare = Mock(return_value=(target, "two"))
    build = Mock(return_value=base_child)
    authenticate = Mock(side_effect=native_login.LoginError("expired login") if expired else None)
    release = Mock()
    monkeypatch.setattr(login, "prepare", prepare)
    monkeypatch.setattr(login, "child", build)
    monkeypatch.setattr(claude_ai, "_home", lambda *_: linked)
    monkeypatch.setattr(native_login, "check", authenticate)
    monkeypatch.setattr(native_login, "rejected", lambda *_: False)
    monkeypatch.setattr(login, "release", release)
    monkeypatch.setattr(login, "move", lambda *_: None)
    monkeypatch.setattr(login, "numbers", lambda: [1, 2])
    monkeypatch.setattr(login, "home", lambda number: tmp_path / {1: "one", 2: "two"}[number])
    if expired:
        with pytest.raises(login.LoginRefused) as refused:
            claude_ai._front(environ, tmp_path)
        assert str(refused.value) == "expired login"
        release.assert_called_once_with(target, environ)
    else:
        assert claude_ai._front(environ, tmp_path) == (child, "two", 2)
        release.assert_not_called()
    prepare.assert_called_once_with(environ, tmp_path)
    build.assert_called_once_with(environ, linked, "two")
    authenticate.assert_called_once_with(child, "two")


@pytest.mark.feature("mcp-operator-workflows")
def test_front_login_refuses_a_revoked_login_that_passes_the_local_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    monkeypatch.chdir(tmp_path)
    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next", "PWD": str(tmp_path / "profile-home")}
    target = tmp_path / "two"
    linked = tmp_path / "linked"
    base_child = {"CLAUDE_CONFIG_DIR": str(linked)}
    probed = Mock(return_value=True)
    release = Mock()
    monkeypatch.setattr(login, "prepare", lambda *_: (target, "two"))
    monkeypatch.setattr(login, "child", lambda *_: base_child)
    monkeypatch.setattr(claude_ai, "_home", lambda *_: linked)
    monkeypatch.setattr(login, "numbers", lambda: [1, 2])
    monkeypatch.setattr(login, "home", lambda number: tmp_path / {1: "one", 2: "two"}[number])
    monkeypatch.setattr(native_login, "check", lambda *_: dict(native_login.PROOF))
    monkeypatch.setattr(native_login, "rejected", probed)
    monkeypatch.setattr(login, "release", release)
    monkeypatch.setattr(login, "move", lambda *_: None)
    with pytest.raises(login.LoginRefused) as refused:
        claude_ai._front(environ, tmp_path)
    assert str(refused.value) == native_login.EXPIRED
    probed.assert_called_once_with(
        {**base_child, claude_ai.STORE: str(target), "PWD": str(tmp_path), "AGENTIHOOKS_CALLER_CWD": str(tmp_path)},
        "two",
    )
    release.assert_called_once_with(target, environ)


@pytest.mark.feature("front-door-expired-slot-moves-to-next-login")
@pytest.mark.parametrize("revoked", [False, True])
def test_front_login_moves_a_refused_claim_to_the_next_stored_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, revoked: bool
) -> None:
    from unittest.mock import Mock, call

    monkeypatch.chdir(tmp_path)
    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next", "PWD": str(tmp_path / "profile-home")}
    refused, kept = tmp_path / "one", tmp_path / "two"
    linked = {"one": tmp_path / "linked-one", "two": tmp_path / "linked-two"}
    bases = {"one": {"CLAUDE_CONFIG_DIR": str(linked["one"])}, "two": {"CLAUDE_CONFIG_DIR": str(linked["two"])}}
    children = {
        "one": {
            **bases["one"],
            claude_ai.STORE: str(refused),
            "PWD": str(tmp_path),
            "AGENTIHOOKS_CALLER_CWD": str(tmp_path),
        },
        "two": {
            **bases["two"],
            claude_ai.STORE: str(kept),
            "PWD": str(tmp_path),
            "AGENTIHOOKS_CALLER_CWD": str(tmp_path),
        },
    }

    def check(child: dict[str, str], found: str) -> dict[str, object]:
        if found == "one" and not revoked:
            raise native_login.LoginError(native_login.EXPIRED)
        return dict(native_login.PROOF)

    moved = Mock(return_value=(kept, "two"))
    build = Mock(side_effect=lambda environ, target, found: bases[found])
    release = Mock()
    monkeypatch.setattr(login, "prepare", lambda *_: (refused, "one"))
    monkeypatch.setattr(login, "child", build)
    monkeypatch.setattr(claude_ai, "_home", lambda environ, number: {1: linked["one"], 2: linked["two"]}[number])
    monkeypatch.setattr(native_login, "check", check)
    monkeypatch.setattr(native_login, "rejected", lambda child, found: revoked and found == "one")
    monkeypatch.setattr(login, "move", moved)
    monkeypatch.setattr(login, "release", release)
    monkeypatch.setattr(login, "numbers", lambda: [1, 2])
    monkeypatch.setattr(login, "home", lambda number: tmp_path / {1: "one", 2: "two"}[number])
    assert claude_ai._front(environ, tmp_path) == (children["two"], "two", 2)
    moved.assert_called_once_with(environ, tmp_path, refused)
    assert build.call_args_list == [call(environ, linked["one"], "one"), call(environ, linked["two"], "two")]
    release.assert_not_called()


@pytest.mark.feature("front-door-expired-slot-moves-to-next-login")
def test_front_login_keeps_an_unchecked_claim_off_the_failed_list_and_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    environ = {"AGENTIHOOKS_AGENT_NAME": "master@next"}
    target = tmp_path / "one"
    linked = tmp_path / "linked"
    moved, release = Mock(return_value=(tmp_path / "two", "two")), Mock()
    monkeypatch.setattr(login, "prepare", lambda *_: (target, "one"))
    monkeypatch.setattr(login, "child", lambda *_: {"CLAUDE_CONFIG_DIR": str(linked)})
    monkeypatch.setattr(claude_ai, "_home", lambda *_: linked)
    monkeypatch.setattr(login, "numbers", lambda: [1, 2])
    monkeypatch.setattr(login, "home", lambda number: tmp_path / {1: "one", 2: "two"}[number])
    monkeypatch.setattr(native_login, "check", Mock(side_effect=native_login.LoginError(native_login.UNAVAILABLE)))
    monkeypatch.setattr(login, "move", moved)
    monkeypatch.setattr(login, "release", release)
    with pytest.raises(login.LoginRefused) as refused:
        claude_ai._front(environ, tmp_path)
    assert str(refused.value) == native_login.UNAVAILABLE
    moved.assert_not_called()
    release.assert_called_once_with(target, environ)


@pytest.mark.parametrize("named", [False, True])
def test_front_launch_classifies_the_title_after_other_flags(monkeypatch, named):
    from unittest.mock import Mock

    from scripts import install

    environ = {"AGENTIHOOKS_PROFILE": "master", "AGENTIHOOKS_AGENT_NAME": "master@next"}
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
