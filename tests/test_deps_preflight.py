from __future__ import annotations

import argparse
import contextlib
import inspect
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import deps_kick
from scripts import deps_preflight, install, tool_deps


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "ah-home"
    home.mkdir()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    manifest = tmp_path / "deps.json"
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: manifest)
    monkeypatch.setattr(tool_deps, "SOURCE", tmp_path)
    marker = tmp_path / "installed"
    calls = tmp_path / "check-calls"

    def write(deps: list[dict]) -> None:
        manifest.write_text(json.dumps({"deps": deps}))

    return {"home": home, "manifest": manifest, "marker": marker, "calls": calls, "write": write}


def _tool(env) -> dict:
    marker, calls = env["marker"], env["calls"]
    return {
        "id": "tool",
        "kind": "uv-tool",
        "check": ["sh", "-c", f"echo x >> {calls}; test -e {marker}"],
        "install": ["touch", str(marker)],
    }


def test_npm_dep_with_several_packages_reports_missing_one_as_unsatisfied(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"js-yaml"}
    dep = deps_preflight.Dep(
        id="dual-npm",
        kind="npm",
        check=("npm", "ls", "--global", "js-yaml", "playwright-core"),
        install=("npm", "install", "--global", "js-yaml@^4.1.0", "playwright-core@^1.52.0"),
    )

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        packages = set(argv[3:])
        code = 0 if installed & packages else 1
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert deps_preflight.satisfied(dep) is False


def test_npm_multi_package_check_runs_each_package_with_the_check_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"js-yaml", "playwright-core"}
    dep = deps_preflight.Dep(
        id="dual-npm",
        kind="npm",
        check=("npm", "ls", "--global", "js-yaml", "playwright-core"),
        install=("npm", "install", "--global", "js-yaml@^4.1.0", "playwright-core@^1.52.0"),
    )
    seen_timeouts: list[object] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen_timeouts.append(kwargs.get("timeout"))
        packages = set(argv[3:])
        code = 0 if installed >= packages else 1
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert deps_preflight.satisfied(dep) is True
    assert seen_timeouts
    assert all(timeout == deps_preflight.CHECK_TIMEOUT_SECONDS for timeout in seen_timeouts)


def test_absent_npm_dep_with_one_package_still_installed_is_unsatisfied(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"js-yaml"}
    dep = deps_preflight.Dep(
        id="dual-npm-absent",
        kind="npm",
        check=("npm", "ls", "--global", "js-yaml", "playwright-core"),
        install=("npm", "uninstall", "--global", "js-yaml", "playwright-core"),
        present=False,
    )

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        packages = set(argv[3:])
        code = 0 if installed & packages else 1
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert deps_preflight.satisfied(dep) is False


def test_npm_check_flag_token_is_not_run_as_its_own_package(monkeypatch: pytest.MonkeyPatch) -> None:
    installed = {"js-yaml", "playwright-core"}
    dep = deps_preflight.Dep(
        id="dual-npm-flagged",
        kind="npm",
        check=("npm", "ls", "--global", "--depth=0", "js-yaml", "playwright-core"),
        install=("npm", "install", "--global", "js-yaml@^4.1.0", "playwright-core@^1.52.0"),
    )
    seen_argvs: list[tuple[str, ...]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        seen_argvs.append(tuple(argv))
        packages = {token for token in argv[3:] if not token.startswith("-")}
        code = 0 if packages and installed >= packages else 1
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert deps_preflight.satisfied(dep) is True
    assert len(seen_argvs) == 2
    assert all("--depth=0" in argv[3:-1] for argv in seen_argvs)
    assert {argv[-1] for argv in seen_argvs} == {"js-yaml", "playwright-core"}


def test_missing_installable_dep_is_installed_and_logged(env):
    env["write"]([_tool(env)])
    assert deps_preflight.ensure(quiet=True) == 0
    assert env["marker"].exists()
    logged = [json.loads(line) for line in deps_preflight.installs_log().read_text().splitlines()]
    assert logged[-1]["id"] == "tool" and logged[-1]["ok"] is True


def test_fresh_stamp_skips_the_checks(env):
    env["write"]([_tool(env)])
    deps_preflight.ensure(quiet=True)
    before = env["calls"].read_text().count("x")
    assert deps_preflight.ensure(quiet=True) == 0
    assert env["calls"].read_text().count("x") == before


def test_manifest_change_invalidates_the_stamp(env):
    env["write"]([_tool(env)])
    deps_preflight.ensure(quiet=True)
    before = env["calls"].read_text().count("x")
    env["write"]([{**_tool(env), "hint": "changed"}])
    deps_preflight.ensure(quiet=True)
    assert env["calls"].read_text().count("x") > before


@pytest.mark.feature("system-dependency-in-a-pane-message")
def test_system_dep_is_reported_never_installed(env: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    env["write"]([{"id": "gh", "kind": "system", "check": ["false"], "hint": "sudo apt install gh"}])
    assert deps_preflight.ensure(quiet=True) == deps_preflight.EXIT_MISSING_SYSTEM
    err = " ".join(capsys.readouterr().err.split())
    assert "gh is missing: install it in a pane you open, the operator only types the sudo password" in err
    assert "sudo apt install gh" in err
    assert "needs the operator" not in err
    assert not deps_preflight.installs_log().exists()


def test_absent_dep_is_removed(env):
    env["marker"].touch()
    env["write"]([{**_tool(env), "state": "absent", "install": ["rm", "-f", str(env["marker"])]}])
    assert deps_preflight.ensure(quiet=True) == 0
    assert not env["marker"].exists()


def test_unknown_kind_is_rejected():
    with pytest.raises(ValueError, match="apt"):
        deps_preflight.parse({"deps": [{"id": "x", "kind": "apt", "check": ["true"]}]})


def test_check_names_a_declared_dependency_missing_from_the_tool_environment(env, tmp_path, capsys):
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["pytest>=7", "agentihooks-absent-dist-for-test>=1"]\n'
    )
    assert deps_preflight.main(["check"]) == 1
    assert capsys.readouterr().out == (
        "missing: agentihooks-absent-dist-for-test>=1 (python) — declared in pyproject.toml but missing from the "
        f"agentihooks tool environment; install it with uv pip install --python {sys.executable} "
        "'agentihooks-absent-dist-for-test>=1'\ndeps: 1 unsatisfied\n"
    )


def test_check_passes_when_every_declared_dependency_is_installed(env, tmp_path, capsys):
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["pytest>=7"]\n')
    assert deps_preflight.main(["check"]) == 0
    assert capsys.readouterr().out == "deps: all satisfied\n"


def test_ensure_installs_a_declared_dependency_missing_from_the_tool_environment(env, tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(tool_deps, "call", lambda argv: calls.append(argv) or "")
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["pytest>=7", "agentihooks-absent-dist-for-test>=1", "agentihooks-absent-b"]\n'
    )
    assert deps_preflight.ensure() == 0
    assert calls == [
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "agentihooks-absent-dist-for-test>=1",
            "agentihooks-absent-b",
        ]
    ]
    assert capsys.readouterr().err == (
        "[agentihooks] deps: installing agentihooks-absent-dist-for-test>=1, agentihooks-absent-b "
        "into the agentihooks tool environment\n"
    )


def test_ensure_reports_a_failed_declared_install_and_keeps_going(env, tmp_path, monkeypatch, capsys):
    def fail(argv):
        raise RuntimeError("uv pip install failed: no network")

    monkeypatch.setattr(tool_deps, "call", fail)
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["agentihooks-absent-dist-for-test>=1"]\n')
    env["write"]([_tool(env)])
    assert deps_preflight.ensure() == 0
    assert env["marker"].exists()
    assert "[agentihooks] deps: uv pip install failed: no network\n" in capsys.readouterr().err


def test_ensure_quiet_hides_a_failed_declared_install(env, tmp_path, monkeypatch, capsys):
    def fail(argv):
        raise RuntimeError("uv pip install failed: no network")

    monkeypatch.setattr(tool_deps, "call", fail)
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["agentihooks-absent-dist-for-test>=1"]\n')
    assert deps_preflight.ensure(quiet=True) == 0
    assert capsys.readouterr().err == ""


def test_ensure_with_every_declared_dependency_installed_runs_no_install(env, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_deps, "call", lambda argv: pytest.fail(f"ran {argv}"))
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["pytest>=7"]\n')
    assert deps_preflight.ensure(quiet=True) == 0


def _failing_tool(env) -> dict:
    marker, calls = env["marker"], env["calls"]
    script = env["manifest"].parent / "fail-install.sh"
    lines = "\n".join(f'echo "line-{n:02d}" >&2' for n in range(1, 13))
    script.write_text(f"#!/bin/sh\n{lines}\nexit 7\n")
    script.chmod(0o755)
    return {
        "id": "flaky-tool",
        "kind": "uv-tool",
        "check": ["sh", "-c", f"echo x >> {calls}; test -e {marker}"],
        "install": ["sh", str(script)],
    }


def test_ensure_reports_a_failed_install_with_argv_exit_code_and_stderr_tail(env, capsys):
    env["write"]([_failing_tool(env)])
    assert deps_preflight.ensure() == 0
    err = capsys.readouterr().err
    assert "flaky-tool" in err
    assert "fail-install.sh" in err
    assert "exit=7" in err
    assert "line-12" in err
    assert "line-02" not in err
    assert "line-01" not in err
    script = env["manifest"].parent / "fail-install.sh"
    assert repr(f"sh {script}") in err
    logged = [json.loads(line) for line in deps_preflight.installs_log().read_text().splitlines()]
    assert logged[-1]["id"] == "flaky-tool"
    assert logged[-1]["ok"] is False
    assert logged[-1]["exit_code"] == 7
    assert "line-12" in logged[-1]["stderr_tail"]
    assert "line-01" not in logged[-1]["stderr_tail"]


def test_ensure_quiet_hides_a_failed_tool_install(env, capsys):
    env["write"]([_failing_tool(env)])
    assert deps_preflight.ensure(quiet=True) == 0
    assert capsys.readouterr().err == ""


def test_tail_keeps_the_last_n_lines_joined_by_a_single_newline():
    text = "\n".join(f"line{n}" for n in range(1, 15))
    assert deps_preflight._tail(text) == "\n".join(f"line{n}" for n in range(5, 15))
    assert deps_preflight._tail(text, lines=3) == "line12\nline13\nline14"


def test_run_install_calls_subprocess_with_capture_timeout_and_no_check(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_run(argv: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        captured.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    deps_preflight._run_install(("true",), 42)
    child = captured.pop("env")
    assert child["PATH"]
    assert captured == {"capture_output": True, "timeout": 42, "check": False}


@pytest.mark.feature("dependency-executable-resolution")
def test_dependency_check_keeps_child_output_out_of_the_installer(
    capfd: pytest.CaptureFixture[str],
) -> None:
    dep = deps_preflight.Dep(
        "quiet-check",
        "system",
        (sys.executable, "-c", "import sys; print('probe stdout'); print('probe stderr', file=sys.stderr)"),
    )
    assert deps_preflight.satisfied(dep)
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_run_install_decodes_invalid_stderr_bytes_with_replace(monkeypatch):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 3, stdout=b"", stderr=b"bad \xff byte")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, tail = deps_preflight._run_install(("x",), 1)
    assert code == 3
    assert "bad" in tail and "byte" in tail


def test_run_install_reports_a_timeout_with_its_stderr_tail(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr=b"stuck\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, tail = deps_preflight._run_install(("x",), 5)
    assert code == -1
    assert tail == "stuck"


def test_run_install_decodes_invalid_timeout_stderr_bytes_with_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr=b"bad \xff byte\nlast line")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, tail = deps_preflight._run_install(("x",), 5)
    assert code == -1
    assert "�" in tail
    assert "last line" in tail


def test_run_install_reports_a_timeout_with_no_stderr(monkeypatch):
    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, tail = deps_preflight._run_install(("x",), 5)
    assert code == -1
    assert tail == "timed out after 5s"


def test_run_install_reports_an_os_error(monkeypatch):
    def fake_run(argv, **kwargs):
        raise FileNotFoundError("no such file: ghost-binary")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, tail = deps_preflight._run_install(("ghost-binary",), 1)
    assert code == -1
    assert tail == "no such file: ghost-binary"


def test_record_defaults_exit_code_and_stderr_tail_when_omitted(env):
    dep = deps_preflight.Dep(id="t", kind="uv-tool", check=("true",), install=("true",))
    deps_preflight._record(dep, False)
    logged = json.loads(deps_preflight.installs_log().read_text().splitlines()[-1])
    assert logged["exit_code"] == 0
    assert logged["stderr_tail"] == ""


def test_fix_runs_the_install_with_the_install_timeout(env, monkeypatch):
    captured = {}

    def fake_run_install(argv, timeout):
        captured["argv"] = argv
        captured["timeout"] = timeout
        return 0, ""

    monkeypatch.setattr(deps_preflight, "_run_install", fake_run_install)
    monkeypatch.setattr(deps_preflight, "satisfied", lambda dep: True)
    dep = deps_preflight.Dep(id="t", kind="uv-tool", check=("true",), install=("true",))
    deps_preflight._fix(dep)
    assert captured["timeout"] == deps_preflight.INSTALL_TIMEOUT_SECONDS


def test_fix_is_not_ok_when_the_install_exits_nonzero_even_if_already_satisfied(env):
    env["marker"].touch()
    env["write"]([{**_tool(env), "install": ["sh", "-c", "exit 3"]}])
    dep = deps_preflight.declared()[0]
    ok, exit_code, _ = deps_preflight._fix(dep)
    assert ok is False
    assert exit_code == 3


def test_sync_pulls_the_tool_source_and_reports_what_it_installed(env, monkeypatch, capsys):
    pulled = []
    monkeypatch.setattr(tool_deps, "call", lambda argv: "dev" if "rev-parse" in argv else "")
    monkeypatch.setattr(
        tool_deps, "pull", lambda repo, call, python: pulled.append((repo, call, python)) or ["croniter>=6", "rich"]
    )
    assert deps_preflight.main(["sync"]) == 0
    assert pulled == [(str(tool_deps.SOURCE), tool_deps.call, sys.executable)]
    assert capsys.readouterr().out == "deps sync: installed croniter>=6, rich into the agentihooks tool environment\n"


def test_an_unknown_deps_action_is_refused():
    with pytest.raises(SystemExit):
        deps_preflight.main(["bogus"])


def test_a_missing_declared_dependency_carries_no_check_command(env, tmp_path):
    env["write"]([])
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["agentihooks-absent-dist-for-test>=1"]\n')
    assert [(dep.id, dep.check) for dep in deps_preflight.unsatisfied()] == [
        ("agentihooks-absent-dist-for-test>=1", ())
    ]


def test_sync_with_unchanged_dependencies_says_so(env, monkeypatch, capsys):
    monkeypatch.setattr(tool_deps, "call", lambda argv: "dev")
    monkeypatch.setattr(tool_deps, "pull", lambda repo, call, python: [])
    assert deps_preflight.main(["sync"]) == 0
    assert capsys.readouterr().out == "deps sync: pulled dev; declared dependencies unchanged\n"


def test_sync_refuses_a_source_checkout_that_is_not_on_dev(env, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(tool_deps, "call", lambda argv: calls.append(argv) or "feature")
    monkeypatch.setattr(tool_deps, "pull", lambda *a: pytest.fail("pulled a checkout off dev"))
    assert deps_preflight.main(["sync"]) == 1
    assert calls == [["git", "-C", str(tool_deps.SOURCE), "rev-parse", "--abbrev-ref", "HEAD"]]
    assert capsys.readouterr().err == f"deps sync: {tool_deps.SOURCE} is on feature, not dev\n"


def test_sync_reports_a_failed_pull(env, monkeypatch, capsys):
    def fail(argv):
        if "rev-parse" in argv:
            return "dev"
        raise RuntimeError("not a fast forward")

    monkeypatch.setattr(tool_deps, "call", fail)
    assert deps_preflight.main(["sync"]) == 1
    assert capsys.readouterr().err == "deps sync: not a fast forward\n"


def test_fleet_plugins_are_the_present_claude_plugins(env, tmp_path):
    plugin = {"kind": "claude-plugin", "check": ["true"], "install": ["true"]}
    env["write"](
        [
            {**plugin, "id": "kept@m"},
            {**plugin, "id": "gone@m", "state": "absent"},
            {**_tool(env), "id": "kept-tool"},
            {**plugin, "id": "also@m"},
        ]
    )
    assert deps_preflight.fleet_plugins(tmp_path) == ["kept@m", "also@m"]
    assert deps_preflight.fleet_plugins(tmp_path / "no-bundle") == []
    assert deps_preflight.fleet_plugins(None) == []


def test_launch_does_not_run_the_preflight():
    source = inspect.getsource(install.cmd_claude)
    assert "deps_preflight" not in source
    assert "deps_ensure" not in source


@pytest.mark.feature("init-rechecks-dependencies-past-the-stamp")
def test_init_runs_the_forced_preflight_once_after_installing_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = Mock()
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    monkeypatch.setattr(
        install, "_load_state", lambda: {"targets": {"global": {"path": "/home/test/.claude", "profile": "anton"}}}
    )
    monkeypatch.setattr(install, "_get_bundle_path", lambda: None)
    monkeypatch.setattr(install, "install_global", calls.install_global)
    monkeypatch.setattr(deps_preflight, "ensure", calls.ensure)
    args = argparse.Namespace(
        profile=None, init_settings_profile=None, bundle=None, repo=None, query=False, list_profiles=False
    )
    install.cmd_init_unified(args)
    order = [name for name, _, _ in calls.mock_calls if name in {"install_global", "ensure"}]
    assert order == ["install_global", "ensure"]
    calls.ensure.assert_called_once_with(force=True)


@pytest.mark.feature("init-rechecks-dependencies-past-the-stamp")
def test_forced_ensure_installs_a_dependency_a_fresh_stamp_would_skip(env: dict[str, Any]) -> None:
    env["write"]([_tool(env)])
    deps_preflight.ensure(quiet=True)
    env["marker"].unlink()
    assert deps_preflight.ensure(quiet=True) == 0
    assert not env["marker"].exists()
    assert deps_preflight.ensure(quiet=True, force=True) == 0
    assert env["marker"].exists()


@pytest.mark.feature("init-rechecks-dependencies-past-the-stamp")
def test_forced_ensure_records_a_fresh_stamp_for_later_runs(env: dict[str, Any]) -> None:
    env["write"]([_tool(env)])
    assert deps_preflight.ensure(quiet=True, force=True) == 0
    after = env["calls"].read_text().count("x")
    assert deps_preflight.stamp_fresh(env["manifest"]) is True
    assert deps_preflight.ensure(quiet=True) == 0
    assert env["calls"].read_text().count("x") == after


@pytest.mark.feature("init-rechecks-dependencies-past-the-stamp")
def test_forced_ensure_without_a_manifest_installs_nothing(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    install_declared = Mock()
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [])
    monkeypatch.setattr(deps_preflight, "install_declared", install_declared)
    assert deps_preflight.ensure(quiet=True, force=True) == 0
    install_declared.assert_not_called()
    assert not deps_preflight._stamp().exists()


def test_session_start_kick_spawns_only_when_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spawned = []
    monkeypatch.setattr(deps_kick.shutil, "which", lambda name: "/usr/bin/agentihooks")
    monkeypatch.setattr(deps_kick.subprocess, "Popen", lambda argv, **kw: spawned.append(argv) or Mock())
    monkeypatch.setattr(deps_kick.os, "killpg", lambda pid, sig: None)
    assert deps_kick.kick(home=tmp_path) is True
    (tmp_path / "deps.stamp").write_text(json.dumps({"ok_at": time.time()}))
    assert deps_kick.kick(home=Path(tmp_path)) is False
    assert spawned == [
        (
            sys.executable,
            "-m",
            "scripts.owned_exec",
            "--no-stdio",
            "--",
            "/usr/bin/agentihooks",
            "deps",
            "ensure",
            "--quiet",
        )
    ]


def _live_group_members(pgid: int) -> list[str]:
    members = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            fields = stat.read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == pgid and fields[0] != "Z":
                members.append(stat.parent.name)
    return members


@pytest.mark.wall_clock
@pytest.mark.parametrize("script", ["sleep 30 &\nwait\n", "sleep 30 &\nexit 0\n"], ids=["slow", "leaves-a-child"])
def test_session_start_kick_leaves_no_check_process_behind(tmp_path, monkeypatch, script):
    exe = tmp_path / "agentihooks"
    exe.write_text(f"#!/bin/sh\n{script}")
    exe.chmod(0o755)
    started = []
    popen = subprocess.Popen
    monkeypatch.setattr(deps_kick.shutil, "which", lambda name: str(exe))
    monkeypatch.setattr(deps_kick.subprocess, "Popen", lambda *a, **kw: started.append(popen(*a, **kw)) or started[-1])
    began = time.monotonic()
    try:
        assert deps_kick.kick(home=tmp_path) is True
        elapsed = time.monotonic() - began
        deadline = time.monotonic() + 2
        while (survivors := _live_group_members(started[0].pid)) and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        if started:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(started[0].pid, signal.SIGKILL)
            started[0].wait()
    assert elapsed < 5
    assert survivors == [], "the dependency check's process group outlived the session start kick"


def test_session_start_kick_waits_for_a_fast_check(tmp_path, monkeypatch):
    exe = tmp_path / "agentihooks"
    exe.write_text("#!/bin/sh\nsleep 0.1\nexit 3\n")
    exe.chmod(0o755)
    started = []
    popen = subprocess.Popen
    monkeypatch.setattr(deps_kick.shutil, "which", lambda name: str(exe))
    monkeypatch.setattr(deps_kick.subprocess, "Popen", lambda *a, **kw: started.append(popen(*a, **kw)) or started[-1])
    assert deps_kick.kick(home=tmp_path) is True
    assert started[0].returncode == 3


class _OutlivingCheck:
    pid = 4242
    returncode = None

    def __init__(self):
        self.waits = []

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if len(self.waits) == 1:
            raise subprocess.TimeoutExpired("agentihooks", timeout)
        self.returncode = -signal.SIGKILL
        return self.returncode


def test_session_start_kick_reaps_a_check_that_outlives_the_bounded_wait(tmp_path, monkeypatch):
    check = _OutlivingCheck()
    killed = []
    monkeypatch.setattr(deps_kick.shutil, "which", lambda name: "/usr/bin/agentihooks")
    monkeypatch.setattr(deps_kick.subprocess, "Popen", lambda argv, **kw: check)
    monkeypatch.setattr(deps_kick.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    assert deps_kick.kick(home=tmp_path) is True
    assert check.waits == [deps_kick.WAIT_SECONDS, None]
    assert deps_kick.WAIT_SECONDS == 1.0
    assert killed == [(4242, signal.SIGKILL)]


def _install_succeeds_next(env: dict[str, Any]) -> None:
    (env["manifest"].parent / "fail-install.sh").write_text(f"#!/bin/sh\ntouch {env['marker']}\n")


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_ensure_after_a_failed_install_on_the_same_manifest_retries(env: dict[str, Any]) -> None:
    env["write"]([_failing_tool(env)])
    deps_preflight.ensure(quiet=True)
    before = env["calls"].read_text().count("x")
    _install_succeeds_next(env)
    assert deps_preflight.ensure(quiet=True) == 0
    assert env["calls"].read_text().count("x") > before
    assert env["marker"].exists()


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_ensure_skips_the_checks_once_the_retried_install_succeeded(env: dict[str, Any]) -> None:
    env["write"]([_failing_tool(env)])
    deps_preflight.ensure(quiet=True)
    _install_succeeds_next(env)
    deps_preflight.ensure(quiet=True)
    after = env["calls"].read_text().count("x")
    assert deps_preflight.ensure(quiet=True) == 0
    assert env["calls"].read_text().count("x") == after


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_failed_ensure_still_records_ok_at_so_the_session_start_kick_waits(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    env["write"]([_failing_tool(env)])
    deps_preflight.ensure(quiet=True)
    stamp = json.loads(deps_preflight._stamp().read_text())
    assert stamp["failed"] == ["flaky-tool"]
    assert time.time() - stamp["ok_at"] < 60
    monkeypatch.setattr(deps_kick.subprocess, "Popen", Mock(side_effect=AssertionError("kick launched ensure")))
    assert deps_kick.kick(deps_preflight._stamp().parent) is False


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_stamp_written_before_the_failed_list_is_stale(env: dict[str, Any]) -> None:
    env["write"]([_tool(env)])
    deps_preflight._stamp().parent.mkdir(parents=True, exist_ok=True)
    deps_preflight._stamp().write_text(
        json.dumps({"manifest_sha": deps_preflight._sha(env["manifest"]), "ok_at": time.time()})
    )
    assert deps_preflight.stamp_fresh(env["manifest"]) is False


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_stamp_with_a_failed_dependency_remains_fresh(env: dict[str, Any]) -> None:
    env["write"]([_tool(env)])
    _write_stamp(env, ok_at=time.time(), failed=["tool"])
    assert deps_preflight.stamp_fresh(env["manifest"]) is True


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_dependency_that_keeps_failing_waits_between_retries(env: dict[str, Any]) -> None:
    env["write"]([_failing_tool(env)])
    counts = []
    for _ in range(3):
        assert deps_preflight.ensure(quiet=True) == 0
        counts.append(env["calls"].read_text().count("x"))
    assert counts[0] == counts[1] == counts[2]
    logged = [json.loads(line) for line in deps_preflight.installs_log().read_text().splitlines()]
    assert [entry["ok"] for entry in logged] == [False]


def _write_stamp(env: dict[str, Any], **fields: object) -> None:
    deps_preflight._stamp().parent.mkdir(parents=True, exist_ok=True)
    deps_preflight._stamp().write_text(
        json.dumps({"manifest_sha": deps_preflight._sha(env["manifest"]), "failed": [], **fields})
    )


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_stamp_without_a_run_time_is_stale(env: dict[str, Any]) -> None:
    env["write"]([_tool(env)])
    _write_stamp(env)
    assert deps_preflight.stamp_fresh(env["manifest"]) is False


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_stamp_without_a_run_time_counts_from_the_epoch(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    env["write"]([_tool(env)])
    _write_stamp(env)
    monkeypatch.setattr(deps_preflight.time, "time", lambda: deps_preflight.STAMP_TTL_SECONDS)
    assert deps_preflight.stamp_fresh(env["manifest"]) is False


@pytest.mark.feature("deps-ensure-retries-failed-installs")
@pytest.mark.parametrize(
    ("ok_at", "now", "fresh"),
    [
        (0, deps_preflight.STAMP_TTL_SECONDS + 0.5, False),
        (0, deps_preflight.STAMP_TTL_SECONDS - 0.5, True),
        (1000, 1000 + deps_preflight.STAMP_TTL_SECONDS, False),
    ],
)
def test_a_stamp_is_fresh_only_strictly_inside_its_ttl(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, ok_at: float, now: float, fresh: bool
) -> None:
    env["write"]([_tool(env)])
    _write_stamp(env, ok_at=ok_at)
    monkeypatch.setattr(deps_preflight.time, "time", lambda: now)
    assert deps_preflight.stamp_fresh(env["manifest"]) is fresh


@pytest.mark.feature("deps-ensure-retries-failed-installs")
def test_a_failed_install_report_names_the_action_and_the_dependency(
    env: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    env["write"]([_failing_tool(env)])
    deps_preflight.ensure()
    assert "[agentihooks] deps: installing flaky-tool failed (argv=" in capsys.readouterr().err


@pytest.fixture
def cached_deps(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    tool = env["manifest"].parent / "cache-tool"
    tool.write_text("first tool")
    tool.chmod(0o755)
    env["write"]([{"id": f"dep-{i}", "kind": "system", "check": [str(tool)], "required": False} for i in range(25)])
    now = [100_000.0]
    calls: list[str] = []
    failed = {"dep-24"}

    def check(dep: deps_preflight.Dep) -> bool:
        calls.append(dep.id)
        return dep.id not in failed

    monkeypatch.setattr(deps_preflight.time, "time", lambda: now[0])
    monkeypatch.setattr(deps_preflight, "satisfied", check)
    monkeypatch.setattr(deps_preflight, "manifest_paths", lambda: [env["manifest"]])
    monkeypatch.delenv("AGENTIHOOKS_HIVE_ID", raising=False)
    return {**env, "tool": tool, "now": now, "checked": calls, "failed": failed}


@pytest.mark.feature("hive-deps-check-reuse")
def test_hive_many_passes_with_one_failure_run_the_full_checks_once(cached_deps: dict[str, Any]) -> None:
    from scripts.hive import config

    expected = sorted(f"dep-{i}" for i in range(24))
    for minute in range(60):
        cached_deps["now"][0] = 100_000.0 + minute * 60
        assert config._deps() == expected
        assert deps_preflight.ensure(quiet=True) == 0
    assert cached_deps["checked"].count("dep-0") == 1
    assert cached_deps["checked"].count("dep-24") == 2
    assert len(cached_deps["checked"]) == 26
    stamp = json.loads(deps_preflight._stamp().read_text())
    assert stamp["ok_at"] == 100_000.0
    assert deps_preflight.stamp_fresh(cached_deps["manifest"])


@pytest.mark.feature("hive-deps-check-reuse")
def test_hive_failed_only_retry_recovers_and_preserves_full_run_age(cached_deps: dict[str, Any]) -> None:
    from scripts.hive import config

    assert len(config._deps()) == 24
    cached_deps["failed"].clear()
    cached_deps["now"][0] += 1799
    assert len(config._deps()) == 24
    assert len(cached_deps["checked"]) == 25
    cached_deps["now"][0] += 1
    assert len(config._deps()) == 25
    assert cached_deps["checked"][-1] == "dep-24"
    assert len(cached_deps["checked"]) == 26
    stamp = json.loads(deps_preflight._stamp().read_text())
    assert stamp["ok_at"] == 100_000.0
    assert stamp["failed"] == []
    cached_deps["now"][0] = 100_000.0 + deps_preflight.STAMP_TTL_SECONDS
    assert len(config._deps()) == 25
    assert len(cached_deps["checked"]) == 51


@pytest.mark.feature("hive-deps-check-reuse")
@pytest.mark.parametrize("changed", ["manifest", "tool", "hostname", "corrupt"])
def test_hive_dependency_change_starts_a_full_run_at_once(
    cached_deps: dict[str, Any], monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    from scripts.hive import config

    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "cache-proof")
    monkeypatch.setattr(deps_preflight.socket, "gethostname", lambda: "first-pod")
    config._deps()
    if changed == "manifest":
        cached_deps["manifest"].write_text(cached_deps["manifest"].read_text() + "\n")
    elif changed == "tool":
        cached_deps["tool"].write_text("newer tool")
    elif changed == "hostname":
        monkeypatch.setattr(deps_preflight.socket, "gethostname", lambda: "second-pod")
    else:
        deps_preflight._stamp().write_text("{")
    config._deps()
    assert len(cached_deps["checked"]) == 50


@pytest.mark.feature("hive-deps-check-reuse")
def test_required_missing_system_result_is_cached_but_ensure_still_fails(cached_deps: dict[str, Any]) -> None:
    cached_deps["write"]([{"id": "dep-24", "kind": "system", "check": [str(cached_deps["tool"])], "required": True}])
    for _ in range(5):
        assert deps_preflight.ensure(quiet=True) == deps_preflight.EXIT_MISSING_SYSTEM
    assert cached_deps["checked"] == ["dep-24"]


@pytest.mark.feature("hive-deps-check-reuse")
@pytest.mark.parametrize("failure", ["timeout", "exit", "exec"])
def test_dependency_check_records_the_observed_failure_without_child_output(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired(("proof-tool",), 10, stderr=b"private child output")
        if failure == "exec":
            raise FileNotFoundError("private child output")
        return subprocess.CompletedProcess(("proof-tool",), 7, stderr=b"private child output")

    monkeypatch.setattr(deps_preflight.subprocess, "run", run)
    assert deps_preflight._run(("proof-tool",), 10) is False
    record = json.loads(deps_preflight.checks_log().read_text().splitlines()[-1])
    assert record["reason"] == failure
    assert record["command"] == "proof-tool"
    if failure == "exit":
        assert record["exit_code"] == 7
    assert "private child output" not in deps_preflight.checks_log().read_text()


@pytest.mark.feature("hive-deps-check-reuse")
def test_hive_dependency_cache_fresh_check_uses_only_isolated_state() -> None:
    from scripts.feature_checks import hive_deps_check_reuse

    assert hive_deps_check_reuse.holds()


@pytest.mark.feature("hive-deps-check-reuse")
def test_hive_dependency_cache_fresh_check_rejects_repeated_full_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_deps_check_reuse

    monkeypatch.setattr(deps_preflight, "stamp_fresh", lambda *paths: False)

    assert not hive_deps_check_reuse.holds()
