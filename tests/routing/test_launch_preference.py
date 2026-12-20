from pathlib import Path
from typing import Any

import pytest

from scripts.routing import launch_preference


@pytest.mark.feature("bare-login-fallback-preference")
def test_an_unset_preference_tries_the_pool_first(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    assert launch_preference.preferred("claude", environ) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_a_failure_is_remembered_and_read_back_fresh(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert launch_preference.preferred("claude", environ, now=1000.0 + 60) == "bare"


@pytest.mark.feature("bare-login-fallback-preference")
def test_a_stale_bare_preference_is_ignored(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    stale = 1000.0 + launch_preference.session_bands.FRESH_SECONDS + 1
    assert launch_preference.preferred("claude", environ, now=stale) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_a_successful_pool_route_clears_a_stale_bare_preference(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    launch_preference.remember("claude", "pool", environ, now=1001.0)
    assert launch_preference.preferred("claude", environ, now=1001.0 + 60) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_each_harness_keeps_its_own_preference(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert launch_preference.preferred("codex", environ, now=1000.0) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_a_corrupt_preference_file_fails_open_to_the_pool(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.path(environ).parent.mkdir(parents=True, exist_ok=True)
    launch_preference.path(environ).write_text("not json", encoding="utf-8")
    assert launch_preference.preferred("claude", environ) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_cmd_claude_falls_back_to_bare_without_capacity(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        balancer,
        "select_credential",
        lambda *args, **kwargs: (_ for _ in ()).throw(balancer.RoutingError("no capacity")),
    )

    def execvpe(executable: str, command: list[str], environ: dict[str, str]) -> None:
        raise RuntimeError("exec intercepted")

    monkeypatch.setattr(install.os, "execvpe", execvpe)

    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])

    assert "launching bare Claude" in capsys.readouterr().err


@pytest.mark.feature("bare-login-fallback-preference")
def test_cmd_claude_fails_closed_without_capacity_on_a_forced_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        balancer, "forced", lambda *args, **kwargs: (_ for _ in ()).throw(balancer.RoutingError("no capacity"))
    )

    with pytest.raises(SystemExit) as exc:
        install.cmd_claude(["--route", "pinned"])

    assert exc.value.code == 3
    assert "no capacity" in capsys.readouterr().err


@pytest.mark.feature("bare-login-fallback-preference")
def test_path_resolves_under_the_agentihooks_home_env_var(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    assert launch_preference.path(environ) == tmp_path / "launch-preference.json"


@pytest.mark.feature("bare-login-fallback-preference")
def test_path_falls_back_to_the_dot_agentihooks_dir_under_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_preference.Path, "home", lambda: Path("/fake-home"))
    assert launch_preference.path({}) == Path("/fake-home") / ".agentihooks" / "launch-preference.json"


@pytest.mark.feature("bare-login-fallback-preference")
def test_preferred_reads_the_preference_file_with_the_exact_utf8_codec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    target = launch_preference.path(environ)
    seen: dict[str, object] = {}
    original = Path.read_text

    def spy(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == target:
            seen["encoding"] = kwargs.get("encoding")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    assert launch_preference.preferred("claude", environ, now=1000.0) == "bare"
    assert seen["encoding"] == "utf-8"


@pytest.mark.feature("bare-login-fallback-preference")
def test_remember_writes_the_preference_file_with_the_exact_utf8_codec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    seen: dict[str, object] = {}
    original = Path.write_text

    def spy(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name.endswith(".tmp"):
            seen["encoding"] = kwargs.get("encoding")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy)
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert seen["encoding"] == "utf-8"


@pytest.mark.feature("bare-login-fallback-preference")
def test_remember_creates_every_missing_parent_directory(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path / "a" / "b" / "c")}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    assert launch_preference.preferred("claude", environ, now=1000.0) == "bare"


@pytest.mark.feature("bare-login-fallback-preference")
def test_remember_if_remembers_the_exact_harness_and_mode(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember_if(True, "codex", "bare", environ)
    assert launch_preference.preferred("codex", environ) == "bare"
    assert launch_preference.preferred("claude", environ) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_preferred_returns_the_pool_for_a_non_numeric_stored_timestamp(tmp_path: Path) -> None:
    import json

    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    target = launch_preference.path(environ)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"claude": {"mode": "bare", "at": "not-a-number"}}), encoding="utf-8")
    assert launch_preference.preferred("claude", environ) == "pool"


@pytest.mark.feature("bare-login-fallback-preference")
def test_a_preference_exactly_at_the_freshness_window_still_reads_bare(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("claude", "bare", environ, now=1000.0)
    boundary = 1000.0 + launch_preference.session_bands.FRESH_SECONDS
    assert launch_preference.preferred("claude", environ, now=boundary) == "bare"


@pytest.mark.feature("bare-login-fallback-preference")
def test_resolve_is_native_default_whenever_the_pool_is_off(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), "AGENTIHOOKS_QUOTA_POOL": "false"}
    assert launch_preference.resolve("claude", environ) == "native-default"


@pytest.mark.feature("bare-login-fallback-preference")
def test_resolve_is_native_default_on_a_fresh_bare_preference(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("codex", "bare", environ)
    assert launch_preference.resolve("codex", environ) == "native-default"


@pytest.mark.feature("bare-login-fallback-preference")
def test_resolve_is_empty_when_the_pool_is_on_and_no_bare_preference_stands(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path)}
    launch_preference.remember("codex", "bare", environ)
    assert launch_preference.resolve("claude", environ) == ""


@pytest.mark.feature("bare-login-fallback-preference")
def test_cmd_claude_remembers_the_claude_bare_fallback_with_the_automatic_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    remember_calls: list[tuple[object, ...]] = []

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        balancer,
        "select_credential",
        lambda *args, **kwargs: (_ for _ in ()).throw(balancer.RoutingError("no capacity")),
    )
    monkeypatch.setattr(launch_preference, "remember_if", lambda *args: remember_calls.append(args))

    def execvpe(executable: str, command: list[str], environ: dict[str, str]) -> None:
        raise RuntimeError("exec intercepted")

    monkeypatch.setattr(install.os, "execvpe", execvpe)

    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])

    assert remember_calls == [(True, "claude", "bare", install.os.environ)]


@pytest.mark.feature("bare-login-fallback-preference")
def test_cmd_claude_resolves_and_remembers_claude_on_an_automatic_pool_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    decision = balancer.RouteDecision(
        balancer.Credential("AH_CC_TOKEN_WINNER", "winner-secret"),
        balancer.ProbeResult(
            account="WINNER",
            provider_status="allowed",
            state="NORMAL",
            margin=70,
            five_hour=balancer.QuotaWindow(used=20),
            seven_day=balancer.QuotaWindow(used=30),
        ),
        "cached",
    )
    resolve_calls: list[tuple[object, object]] = []
    remember_calls: list[tuple[object, ...]] = []

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "select_credential", lambda *args, **kwargs: decision)
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(
        launch_preference, "resolve", lambda harness, environ: (resolve_calls.append((harness, environ)), "")[1]
    )
    monkeypatch.setattr(launch_preference, "remember_if", lambda *args: remember_calls.append(args))

    def execvpe(executable: str, command: list[str], environ: dict[str, str]) -> None:
        raise RuntimeError("exec intercepted")

    monkeypatch.setattr(install.os, "execvpe", execvpe)

    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])

    assert resolve_calls == [("claude", install.os.environ)]
    assert remember_calls == [(True, "claude", "pool", install.os.environ)]


def _fall_back_to_bare(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pool: str | None
) -> tuple[dict[str, str], list[str]]:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    probes: list[str] = []

    def refuse(*args: object, **kwargs: object) -> None:
        probes.append("pool")
        raise balancer.RoutingError("no capacity")

    def execvpe(executable: str, command: list[str], environ: dict[str, str]) -> None:
        raise RuntimeError("exec intercepted")

    environ = {"AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks")}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HOME", environ["AGENTIHOOKS_HOME"])
    monkeypatch.delenv("AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC", raising=False)
    if pool is None:
        monkeypatch.delenv("AGENTIHOOKS_QUOTA_POOL", raising=False)
    else:
        monkeypatch.setenv("AGENTIHOOKS_QUOTA_POOL", pool)
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(balancer, "select_launch_credential", refuse)
    monkeypatch.setattr(install.os, "execvpe", execvpe)
    return environ, probes


def _stored_at(environ: dict[str, str]) -> object:
    import json

    return json.loads(launch_preference.path(environ).read_text(encoding="utf-8"))["claude"]["at"]


@pytest.mark.feature("bare-fallback-keeps-its-first-timestamp")
def test_a_bare_fallback_with_the_pool_off_writes_no_preference(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import install

    environ, probes = _fall_back_to_bare(monkeypatch, tmp_path, "false")
    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])
    assert probes == []
    assert not launch_preference.path(environ).exists()


@pytest.mark.feature("bare-fallback-keeps-its-first-timestamp")
def test_a_native_default_failure_keeps_the_first_bare_timestamp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time

    from scripts import install

    environ, probes = _fall_back_to_bare(monkeypatch, tmp_path, None)
    first = time.time() - 60
    launch_preference.remember("claude", "bare", environ, now=first)
    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])
    assert probes == []
    assert _stored_at(environ) == first


@pytest.mark.feature("bare-fallback-keeps-its-first-timestamp")
def test_a_lapsed_bare_preference_probes_the_pool_and_restarts_the_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import time

    from scripts import install

    environ, probes = _fall_back_to_bare(monkeypatch, tmp_path, None)
    lapsed = time.time() - launch_preference.session_bands.FRESH_SECONDS - 60
    launch_preference.remember("claude", "bare", environ, now=lapsed)
    started = time.time()
    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude([])
    assert probes == ["pool"]
    stored = _stored_at(environ)
    assert isinstance(stored, float) and stored >= started
    assert launch_preference.preferred("claude", environ) == "bare"


@pytest.mark.feature("bare-fallback-keeps-its-first-timestamp")
def test_remember_if_writes_nothing_with_the_pool_off(tmp_path: Path) -> None:
    environ = {"AGENTIHOOKS_HOME": str(tmp_path), "AGENTIHOOKS_QUOTA_POOL": "false"}
    launch_preference.remember_if(True, "claude", "bare", environ)
    launch_preference.remember_if(True, "claude", "pool", environ)
    assert not launch_preference.path(environ).exists()
