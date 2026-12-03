from pathlib import Path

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
