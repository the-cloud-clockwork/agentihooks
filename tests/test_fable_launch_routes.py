import os
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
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


def _recorded(commands: list[list[str]], report: Path) -> Callable[[str, list[str], dict[str, str]], None]:
    """An exec that keeps the command and the route report as they stood when the launch replaced its process."""

    def replaced(binary: str, argv: list[str], env: dict[str, str]) -> None:
        commands.append(argv)
        report.with_name("ran.route").write_text(report.read_text())

    return replaced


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
        quota.QuotaWindow(20, int(time.time() + 3600)),
        quota.QuotaWindow(100, int(time.time() + 3600)),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(time.time(), result)])
    monkeypatch.setattr(RedisStore, "config", lambda self, slug: SimpleNamespace(claude_model="sonnet"))
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: SimpleNamespace())
    monkeypatch.setattr("scripts.swarm.store.connect", lambda env: RedisStore(SimpleNamespace()))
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
    report = tmp_path / "launch.route"
    monkeypatch.setattr(os, "execvpe", _recorded(commands, report))

    def run(route: str, args: list[str]) -> list[str]:
        environment.update(os.environ)
        found = {"native": "default", "bare": "unrouted"}.get(route, account)
        if not args or quota.route_requires_fable(args):
            monkeypatch.setattr(
                quota, "cached_observations", lambda **kwargs: [(time.time(), replace(result, account=found))]
            )
        if not any(flag.startswith("--model") for flag in args) and not (tmp_path / "settings.json").exists():
            (tmp_path / "settings.json").write_text('{"model":"fable"}')
        if route in ("pool", "named", "bare"):
            if route == "bare":

                def unavailable(*args: Any, **kwargs: Any) -> Any:
                    raise quota.RoutingError("no pool account")

                monkeypatch.setattr(quota, "select_launch_credential", unavailable)
            try:
                named = ["--route", "fixture"] if route == "named" else []
                install.cmd_claude(["--agentihooks-report", str(report), *named, *args])
            except SystemExit:
                if route != "bare" or not commands:
                    raise
        elif route in ("claude-ai", "slot", "front"):
            if route == "front":
                monkeypatch.setattr(claude_ai.front_door_route, "check", lambda *args: True)
            claude_ai.launch_claude(
                "claude", [*(["--slot", "1"] if route == "slot" else []), *args], environment, str(report)
            )
        elif route in ("subagent", "agent"):
            from hooks import hook_manager

            monkeypatch.setenv("AGENTIHOOKS_ROUTE_ACCOUNT", account)
            model = quota.requested_model(args, tmp_path / "settings.json")
            name = "Task" if route == "subagent" else "Agent"
            payload = {"tool_name": name, "tool_input": {"model": model}}
            patch = hook_manager._input_rewrite(payload, name)
            chosen = patch[0]["model"] if patch else model
            commands.append(["claude", "--model", chosen])
        else:
            target = {
                "interactive": interactive.launch_claude,
                "native": native_default.launch_claude,
                "master": login.launch_claude,
                "token": login.launch_token,
            }[route]
            target("claude", args, environment, str(report))
        return commands[-1]

    return run


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    "route",
    [
        "pool",
        "named",
        "bare",
        "claude-ai",
        "slot",
        "front",
        "interactive",
        "native",
        "master",
        "token",
        "subagent",
        "agent",
    ],
)
@pytest.mark.parametrize("arguments", [["--model", "fable"], ["--model=fable"], []])
def test_exhausted_model_falls_back_at_every_launch_boundary(
    launch: Callable[[str, list[str]], list[str]],
    route: str,
    arguments: list[str],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    command = launch(route, arguments)
    assert quota.requested_model(command) == "sonnet"
    if route not in ("subagent", "agent"):
        assert "model_swap=fable to sonnet: Fable week exhausted; reset " in (tmp_path / "ran.route").read_text()
    output = capsys.readouterr()
    reason = [line for line in (output.out + output.err).splitlines() if "Fable" in line]
    assert len(reason) == 1
    assert "exhausted" in reason[0] and "reset" in reason[0] and "sonnet" in reason[0]


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    "route",
    [
        "pool",
        "named",
        "bare",
        "claude-ai",
        "slot",
        "front",
        "interactive",
        "native",
        "master",
        "token",
        "subagent",
        "agent",
    ],
)
def test_other_models_do_not_read_fable(
    launch: Callable[[str, list[str]], list[str]], route: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unread(**kwargs: Any) -> Any:
        raise AssertionError("non Fable launch read Fable quota")

    monkeypatch.setattr(quota, "cached_observations", unread)
    assert quota.requested_model(launch(route, ["--model", "opus"])) == "opus"


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    ("used", "age", "reset", "account", "allowed", "reason"),
    [
        (20, 0, 3600, "fixture", True, ""),
        (100, 0, 3600, "fixture", False, "exhausted"),
        (None, 0, 3600, "fixture", False, "unknown"),
        (20, 901, 3600, "fixture", False, "stale"),
        (100, 901, 3600, "fixture", False, "exhausted"),
        (100, 0, -1, "fixture", True, ""),
        (20, 0, 3600, "other", False, "unknown"),
    ],
)
def test_model_eligibility_readings(
    monkeypatch: pytest.MonkeyPatch,
    used: float | None,
    age: int,
    reset: int,
    account: str,
    allowed: bool,
    reason: str,
) -> None:
    now = 2000.0
    result = quota.ProbeResult(
        account,
        "allowed",
        "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(20, 9000),
        quota.QuotaWindow(used, int(now + reset)),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(now - age, result)])
    decision, why = quota.model_eligibility("fixture", "fable", {}, now=now)
    assert decision is allowed
    assert reason in why


@pytest.mark.feature("fable-launch-boundaries")
def test_api_model_does_not_read_subscription_fable(monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(**kwargs: Any) -> Any:
        raise AssertionError("API route read subscription Fable quota")

    monkeypatch.setattr(quota, "cached_observations", unread)
    assert quota.model_eligibility(quota.API_ACCOUNT, "fable", {}) == (True, "")


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    "route",
    [
        "pool",
        "named",
        "bare",
        "claude-ai",
        "slot",
        "front",
        "interactive",
        "native",
        "master",
        "token",
        "subagent",
        "agent",
    ],
)
@pytest.mark.parametrize("source", ["environment", "inline", "file"])
@pytest.mark.parametrize("model", ["fable", "opus"])
def test_model_overrides_use_the_effective_model_at_each_boundary(
    launch: Callable[[str, list[str]], list[str]],
    route: str,
    source: str,
    model: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "settings.json").write_text('{"model":"' + ("opus" if model == "fable" else "fable") + '"}')
    if source == "environment":
        monkeypatch.setenv("ANTHROPIC_MODEL", model)
        args = []
    elif source == "inline":
        args = ["--settings", '{"model":"' + model + '"}']
    else:
        settings = tmp_path / "override.json"
        settings.write_text('{"model":"' + model + '"}')
        args = ["--settings", str(settings)]
    command = launch(route, args)
    assert quota.requested_model(command) == ("sonnet" if model == "fable" else "opus")
    text = capsys.readouterr()
    reasons = [line for line in (text.out + text.err).splitlines() if "Fable" in line]
    assert len(reasons) == (1 if model == "fable" else 0)


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize("tool", ["Task", "Agent"])
def test_unnamed_subagents_keep_parent_model_inheritance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tool: str,
) -> None:
    from hooks.context.quota_usage import model_tool_rewrite

    (tmp_path / "settings.json").write_text('{"model":"fable"}')
    env = {"CLAUDE_CONFIG_DIR": str(tmp_path), "ANTHROPIC_MODEL": "opus"}

    def unread(**kwargs: Any) -> Any:
        raise AssertionError("inheriting subagent read Fable quota")

    monkeypatch.setattr(quota, "cached_observations", unread)
    assert model_tool_rewrite({"tool_name": tool, "tool_input": {"prompt": "work"}}, env) is None


@pytest.mark.feature("fable-launch-boundaries")
@pytest.mark.parametrize(
    ("settings", "expected"),
    [("separate", "sonnet"), ("unavailable", "opus"), ("missing", "opus"), ("no-answer", "opus"), ("fable", "opus")],
)
def test_swarm_fallback_survives_separate_and_unavailable_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], settings: str, expected: str
) -> None:
    from scripts.storage.errors import StoreGone
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    general = StoreDouble()
    swarm = StoreDouble()
    environment = {"CLAUDE_CONFIG_DIR": str(tmp_path), "AGENTIHOOKS_SWARM": "fixture"}
    result = quota.ProbeResult(
        "fixture",
        "allowed",
        "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(),
        quota.QuotaWindow(100, int(time.time() + 3600)),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(time.time(), result)])
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: general)
    monkeypatch.setattr(store, "redis_client", lambda env: swarm)
    swarm.hset(
        RedisStore(swarm).key("fixture", "config"),
        mapping={
            "slug": "fixture",
            "repo": "/repo",
            "max_eng": "1",
            "max_ci": "1",
            "state": "open",
            "claude_model": "fable" if settings == "fable" else "sonnet",
        },
    )
    if settings == "unavailable":

        def unavailable(*args: Any) -> Any:
            raise StoreGone("store unavailable")

        monkeypatch.setattr(store, "redis_client", unavailable)
        monkeypatch.setattr("scripts.swarm.store.shared_client", unavailable)
    elif settings == "missing":
        swarm.flushall()
    elif settings == "no-answer":
        monkeypatch.setattr(RedisStore, "config", lambda self, slug: None)
    assert quota.model_launch_args(["--model=fable", "--resume"], "fixture", environment) == [
        "--resume",
        "--model",
        expected,
    ]
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "Fable" in lines[0] and f"launching {expected}" in lines[0]


@pytest.mark.feature("fable-launch-boundaries")
def test_eligible_fable_never_needs_swarm_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from scripts.swarm import store

    result = quota.ProbeResult(
        "fixture",
        "allowed",
        "NORMAL",
        80,
        quota.QuotaWindow(),
        quota.QuotaWindow(20, int(time.time() + 3600)),
        quota.QuotaWindow(20, int(time.time() + 3600)),
    )
    monkeypatch.setattr(quota, "cached_observations", lambda **kwargs: [(time.time(), result)])

    def unavailable(*args: Any) -> Any:
        raise AssertionError("eligible launch read settings")

    monkeypatch.setattr(store, "redis_client", unavailable)
    monkeypatch.setattr("scripts.swarm.store.shared_client", unavailable)
    args = ["--model", "fable", "--resume"]
    assert (
        quota.model_launch_args(args, "fixture", {"CLAUDE_CONFIG_DIR": str(tmp_path), "AGENTIHOOKS_SWARM": "fixture"})
        is args
    )
