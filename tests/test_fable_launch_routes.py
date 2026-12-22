import os
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import claude_quota_balancer as quota
from scripts import install
from scripts import master_claude_login as login
from scripts.hive import account_slots
from scripts.routing import claude_ai, interactive, native_default, native_login
from scripts.swarm import default_models
from scripts.swarm.store import RedisStore


@pytest.fixture
def launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[str, list[str]], list[str]]:
    account = "fixture"
    environment = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(tmp_path), "AGENTIHOOKS_SWARM": "fixture"}
    result = quota.ProbeResult(
        account,
        "allowed",
        "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(20, time.time() + 3600),
        quota.QuotaWindow(100, time.time() + 3600),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(time.time(), result)])
    monkeypatch.setattr(RedisStore, "config", lambda self, slug: SimpleNamespace(claude_model="sonnet"))
    monkeypatch.setattr("hooks._redis.get_redis", lambda: SimpleNamespace())
    monkeypatch.setattr(default_models, "model", lambda config, harness: "sonnet")
    monkeypatch.setattr(account_slots, "execute", lambda harness, found, env, invoke, **kw: invoke(dict(env)))
    monkeypatch.setattr(native_login, "check", lambda *args: {})
    monkeypatch.setattr(native_default, "prepare", lambda *args: dict(environment))
    monkeypatch.setattr(interactive, "account", lambda *args: SimpleNamespace(slug=account))
    monkeypatch.setattr(claude_ai, "prepare", lambda *args: (dict(environment), account, 1))
    monkeypatch.setattr(claude_ai, "_front", lambda *args: (dict(environment), account, 1))
    monkeypatch.setattr(claude_ai.front_door_route, "check", lambda *args: False)
    monkeypatch.setattr(login, "prepare_launch", lambda *args: (tmp_path, account))
    monkeypatch.setattr(login, "trust_launch_folder", lambda *args: None)
    monkeypatch.setattr(login, "_token_lock", lambda *args: nullcontext())
    monkeypatch.setattr(login, "token_home", lambda *args: tmp_path)
    monkeypatch.setattr("scripts.master_login_chain.notification", lambda *args: None)
    decision = quota.RouteDecision(quota.Credential("AH_CC_TOKEN_fixture", "fixture-value"), result, "cached")
    monkeypatch.setattr(quota, "select_master_credential", lambda *args, **kwargs: decision)
    monkeypatch.setattr(quota, "select_launch_credential", lambda *args, **kwargs: decision)
    monkeypatch.setattr(quota, "forced", lambda *args: decision)
    monkeypatch.setattr(quota, "launch_environment", lambda *args: dict(environment))
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: name)
    monkeypatch.setattr("scripts.routing.launch_preference.resolve", lambda *args: "")
    monkeypatch.setattr("scripts.routing.launch_preference.remember_if", lambda *args: None)
    monkeypatch.setattr(os, "environ", dict(environment))
    commands: list[list[str]] = []
    monkeypatch.setattr(os, "execvpe", lambda binary, argv, env: commands.append(argv))

    def run(route: str, args: list[str]) -> list[str]:
        if route in ("pool", "named", "bare"):
            if route == "bare":

                def unavailable(*args: Any, **kwargs: Any) -> Any:
                    raise quota.RoutingError("no pool account")

                monkeypatch.setattr(quota, "select_launch_credential", unavailable)
            try:
                install.cmd_claude([*(["--route", "fixture"] if route == "named" else []), *args])
            except SystemExit:
                if route != "bare" or not commands:
                    raise
        elif route in ("claude-ai", "slot", "front"):
            if route == "front":
                monkeypatch.setattr(claude_ai.front_door_route, "check", lambda *args: True)
            claude_ai.launch_claude("claude", [*(["--slot", "1"] if route == "slot" else []), *args], environment, "")
        else:
            target = {
                "interactive": interactive.launch_claude,
                "native": native_default.launch_claude,
                "master": login.launch_claude,
                "token": login.launch_token,
            }[route]
            target("claude", args, environment, "")
        return commands[-1]

    return run


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    "route", ["pool", "named", "bare", "claude-ai", "slot", "front", "interactive", "native", "master", "token"]
)
@pytest.mark.parametrize("arguments", [["--model", "fable"], ["--model=fable"]])
def test_exhausted_model_falls_back_at_every_launch_boundary(
    launch: Callable[[str, list[str]], list[str]], route: str, arguments: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    command = launch(route, arguments)
    assert quota.requested_model(command) == "sonnet"
    output = capsys.readouterr()
    reason = [line for line in (output.out + output.err).splitlines() if "Fable" in line]
    assert len(reason) == 1
    assert "reset" in reason[0] and "sonnet" in reason[0]


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    "route", ["pool", "named", "bare", "claude-ai", "slot", "front", "interactive", "native", "master", "token"]
)
def test_other_models_do_not_read_fable(
    launch: Callable[[str, list[str]], list[str]], route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(**kwargs: Any) -> Any:
        raise AssertionError("non Fable launch read Fable quota")

    monkeypatch.setattr(quota, "cached_observations", unread)
    assert quota.requested_model(launch(route, ["--model", "opus"])) == "opus"
