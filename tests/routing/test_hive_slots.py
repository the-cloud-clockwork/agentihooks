from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hive import account_slots


@pytest.mark.parametrize("route", ["subscription", "interactive", "master-login", "codex"])
def test_hive_admission_happens_after_the_route_resolves_and_before_exec(tmp_path, monkeypatch, route):
    from scripts import codex_router, install, master_claude_login
    from scripts.routing import interactive

    calls = []

    def admitted(harness, account, environ, invoke):
        assert account == "resolved"
        assert harness == ("codex" if route == "codex" else "claude")
        calls.append("slot")
        return invoke(dict(environ))

    monkeypatch.setattr(account_slots, "execute", admitted)
    monkeypatch.setattr(install.os, "execvpe", lambda *args: calls.append("exec"))
    monkeypatch.setattr(install, "_claude_command", lambda binary, args: [binary, *args])
    monkeypatch.setattr(master_claude_login, "prepare_launch", lambda *args: (tmp_path, "resolved"))
    monkeypatch.setattr(master_claude_login, "child", lambda *args: {})
    monkeypatch.setattr(interactive, "account", lambda *args: SimpleNamespace(slug="resolved"))
    if route == "master-login":
        master_claude_login.launch_claude("claude", [], {}, "")
    elif route == "interactive":
        interactive.launch_claude("claude", [], {}, "")
    elif route == "codex":
        monkeypatch.setattr(
            codex_router, "_route", lambda *args: (codex_router.CodexAccount("resolved"), "forced", 0, "1")
        )
        monkeypatch.setattr(codex_router, "credential", lambda account, env: account)
        monkeypatch.setattr(codex_router, "identity_warnings", lambda env: [])
        monkeypatch.setattr(codex_router, "command", lambda *args: ["codex"])
        monkeypatch.setattr(codex_router, "child_environment", lambda *args: {})
        monkeypatch.setattr("scripts.deps_preflight.refresh_codex_wrapper", lambda *args: None)
        codex_router.main([], {"HOME": str(tmp_path)}, lambda *args: calls.append("exec"))
    else:
        monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
        monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
        monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda env: tmp_path / "quota.json")
        monkeypatch.setattr("scripts.claude_quota_balancer.route_requires_fable", lambda *args: False)
        decision = SimpleNamespace(account="resolved")
        monkeypatch.setattr("scripts.claude_quota_balancer.forced", lambda *args: decision)
        monkeypatch.setattr("scripts.claude_quota_balancer.launch_environment", lambda *args: {})
        install.cmd_claude(["--route", "resolved"])
    assert calls == ["slot", "exec"]


def test_a_bare_claude_fallback_still_takes_the_unrouted_hive_slot(tmp_path, monkeypatch):
    from scripts import install
    from scripts.claude_quota_balancer import RoutingError

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda env: tmp_path / "quota.json")
    monkeypatch.setattr("scripts.claude_quota_balancer.route_requires_fable", lambda *args: False)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/opt/claude")

    def refused(*args, **kwargs):
        raise RoutingError("refused")

    def admitted(harness, account, env, invoke):
        assert (harness, account) == ("claude", "unrouted")
        return invoke({"KEPT": "yes"})

    def executed(binary, argv, env):
        assert binary == "/opt/claude"
        assert argv[0] == binary
        assert env == {"KEPT": "yes"}
        raise RuntimeError("exec reached")

    monkeypatch.setattr("scripts.claude_quota_balancer.select_credential", refused)
    monkeypatch.setattr(account_slots, "execute", admitted)
    monkeypatch.setattr(install.os, "execvpe", executed)
    with pytest.raises(RuntimeError, match="^exec reached$"):
        install.cmd_claude(["--agentihooks-fallback-bare"])


CUSTOM = {
    "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC": "claude-api",
    "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX": "codex-api",
    "SHELL": "/bin/sh",
}


@pytest.mark.feature("custom-launch-command")
@pytest.mark.parametrize(
    "route", ["subscription", "interactive", "claude-ai", "master-login", "master-login-token", "codex"]
)
def test_the_custom_launch_command_wins_on_every_launch_path_under_hive_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from scripts import codex_router, install, master_claude_login
    from scripts.routing import claude_ai, interactive

    executed: list[tuple[str, list[str]]] = []

    def admitted(harness: str, account: str, environ: dict[str, str], invoke: Any, **_: Any) -> Any:
        return invoke(dict(environ))

    def execvpe(binary: str, argv: list[str], environ: dict[str, str]) -> None:
        executed.append((binary, argv))

    monkeypatch.setattr(account_slots, "execute", admitted)
    monkeypatch.setattr(install.os, "execvpe", execvpe)
    monkeypatch.setattr(install, "_claude_command", lambda binary, args: [binary, *args])
    monkeypatch.setattr(master_claude_login, "prepare_launch", lambda *args: (tmp_path, "resolved"))
    monkeypatch.setattr(master_claude_login, "child", lambda environ, *rest: dict(environ))
    monkeypatch.setattr(interactive, "account", lambda *args: SimpleNamespace(slug="resolved"))
    monkeypatch.setattr(claude_ai, "prepare", lambda environ, cwd: (dict(environ), "resolved", 1))
    if route == "master-login":
        master_claude_login.launch_claude("claude", [], dict(CUSTOM), "")
    elif route == "master-login-token":
        decision = SimpleNamespace(account="resolved")
        monkeypatch.setattr(master_claude_login, "prepare_launch", lambda *args: None)
        monkeypatch.setattr(master_claude_login, "token_home", lambda env: tmp_path / "token")
        monkeypatch.setattr(master_claude_login, "trust_launch_folder", lambda *args: None)
        monkeypatch.setattr("scripts.master_login_chain.notification", lambda *args, **kwargs: None)
        monkeypatch.setattr("hooks.context.account_sessions.sessions_by_account", lambda: {})
        monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda env: tmp_path / "quota.json")
        monkeypatch.setattr("scripts.claude_quota_balancer.select_master_credential", lambda *a, **k: decision)
        monkeypatch.setattr("scripts.claude_quota_balancer.launch_environment", lambda decision, env: dict(env))
        master_claude_login.launch_claude("claude", [], dict(CUSTOM), "")
    elif route == "interactive":
        interactive.launch_claude("claude", [], dict(CUSTOM), "")
    elif route == "claude-ai":
        claude_ai.launch_claude("claude", [], dict(CUSTOM), "")
    elif route == "codex":
        monkeypatch.setattr(
            codex_router, "_route", lambda *args: (codex_router.CodexAccount("resolved"), "forced", 0, "1")
        )
        monkeypatch.setattr(codex_router, "credential", lambda account, env: account)
        monkeypatch.setattr(codex_router, "identity_warnings", lambda env: [])
        monkeypatch.setattr(codex_router, "command", lambda *args: ["codex"])
        monkeypatch.setattr(codex_router, "child_environment", lambda account, env: dict(env))
        monkeypatch.setattr("scripts.deps_preflight.refresh_codex_wrapper", lambda *args: None)
        codex_router.main([], {"HOME": str(tmp_path), **CUSTOM}, execvpe)
    else:
        for name, value in CUSTOM.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
        monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
        monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda env: tmp_path / "quota.json")
        monkeypatch.setattr("scripts.claude_quota_balancer.route_requires_fable", lambda *args: False)
        decision = SimpleNamespace(account="resolved")
        monkeypatch.setattr("scripts.claude_quota_balancer.forced", lambda *args: decision)
        monkeypatch.setattr("scripts.claude_quota_balancer.launch_environment", lambda decision, env: dict(env))
        install.cmd_claude(["--route", "resolved"])
    command = "codex-api" if route == "codex" else "claude-api"
    [(binary, argv)] = executed
    assert binary == "/bin/sh"
    assert argv[:4] == ["/bin/sh", "-lic", f'{command} "$@"', "agentihooks-custom"]
