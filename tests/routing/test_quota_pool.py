from pathlib import Path

import pytest

from scripts.routing import quota_pool


@pytest.mark.feature("quota-pool-toggle")
@pytest.mark.parametrize("environ", [{}, {quota_pool.ENV: "true"}, {quota_pool.ENV: "1"}, {quota_pool.ENV: "yes"}])
def test_the_pool_is_on_by_default_and_on_any_other_value(environ: dict[str, str]) -> None:
    assert quota_pool.enabled(environ) is True


@pytest.mark.feature("quota-pool-toggle")
@pytest.mark.parametrize("value", ["false", "FALSE", "0", "no", " false "])
def test_the_pool_is_off_only_on_a_recognised_falsy_value(value: str) -> None:
    assert quota_pool.enabled({quota_pool.ENV: value}) is False


def _refuse(*args: object, **kwargs: object) -> None:
    raise AssertionError("a refused launch path ran")


def _launch_claude(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: list[str]
) -> tuple[list[str], dict[str, str]]:
    from scripts import claude_quota_balancer as balancer
    from scripts import install

    launched: list[tuple[list[str], dict[str, str]]] = []

    def execvpe(executable: str, command: list[str], environ: dict[str, str]) -> None:
        launched.append((command, dict(environ)))
        raise RuntimeError("exec intercepted")

    monkeypatch.setenv(quota_pool.ENV, "false")
    monkeypatch.setenv("AH_CC_TOKEN_0", "pool-account-zero")
    monkeypatch.setenv("AH_CC_TOKEN_3", "pool-account-three")
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setattr(balancer, "route_requires_fable", lambda *args, **kwargs: False)
    monkeypatch.setattr(balancer, "select_launch_credential", _refuse)
    monkeypatch.setattr(balancer, "select_credential", _refuse)
    monkeypatch.setattr(install.os, "execvpe", execvpe)
    with pytest.raises(RuntimeError, match="exec intercepted"):
        install.cmd_claude(["--agentihooks-report", str(tmp_path / "route.report"), *argv])
    return launched[0]


@pytest.mark.feature("quota-pool-toggle")
def test_a_claude_launch_with_the_pool_off_uses_the_bare_login_without_probing_the_pool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts.routing import launch_preference, native_default

    ordinary = tmp_path / ".claude"
    ordinary.mkdir()
    (ordinary / ".credentials.json").write_bytes(b"local-login-fixture")
    checked: list[str] = []

    def check(environ: dict[str, str], account: str) -> dict[str, str]:
        checked.append(account)
        return {}

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / ".agentihooks"))
    monkeypatch.setattr(balancer, "forced", _refuse)
    monkeypatch.setattr(native_default.native_login, "check", check)
    command, environ = _launch_claude(monkeypatch, tmp_path, ["--model", "sonnet"])
    assert checked == ["default"]
    assert command == ["/usr/bin/claude", "--dangerously-skip-permissions", "--model", "sonnet"]
    assert not [name for name in environ if name.startswith("AH_CC_TOKEN_")]
    assert "AGENTIHOOKS_ROUTE_ACCOUNT" not in environ
    assert (tmp_path / "route.report").read_text() == "status=routed\naccount=default\nplacement=forced\n"
    assert capsys.readouterr().out == "[agenti] account=default route=default\n"
    assert not launch_preference.path({"AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks")}).exists()


@pytest.mark.feature("quota-pool-toggle")
def test_an_explicit_claude_route_wins_over_the_pool_off_toggle(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    from scripts.routing import native_default

    monkeypatch.setattr(native_default, "launch_claude", _refuse)
    _, environ = _launch_claude(monkeypatch, tmp_path, ["--route", "0"])
    assert environ["AGENTIHOOKS_ROUTE_ACCOUNT"] == "0"
    assert environ["AH_CC_TOKEN_0"] == "pool-account-zero"
    assert "AH_CC_TOKEN_3" not in environ
    assert (tmp_path / "route.report").read_text() == "status=routed\naccount=0\nplacement=forced\n"
    assert capsys.readouterr().out == "[agenti] account=0 route=forced\n"
