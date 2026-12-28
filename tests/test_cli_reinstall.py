import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from uv import find_uv_bin

REPO = Path(__file__).resolve().parents[1]
GH_CONFIG = os.environ.get("GH_CONFIG_DIR", str(Path.home() / ".config" / "gh"))


def _environment(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GH_CONFIG_DIR": GH_CONFIG,
        "PATH": f"{tmp_path / 'bin'}:{Path(find_uv_bin()).parent}:{Path(sys.executable).parent}:/usr/bin:/bin",
        "TERM": "dumb",
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_CACHE_DIR": str(tmp_path / "cache"),
        "SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AGENTIHOOKS": "0.dev3067",
        "AGENTIHOOKS_MCP_SUPERVISOR": "none",
        "LIFECYCLE_GC_ENABLED": "false",
    }


def _run(argv: list[str], env: dict[str, str], cwd: Path = REPO) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=600)


def _sample(command: Path, env: dict[str, str]) -> dict[str, object]:
    sample: dict[str, object] = {"at_ns": time.time_ns()}
    try:
        target = command.resolve(strict=True)
        python = target.parent / "python"
        command_result = _run([str(command), "--version"], env, Path(env["HOME"]))
        dependency_result = _run(
            [
                str(python),
                "-c",
                "import json, nats, scripts.entry; from pathlib import Path; "
                "from importlib.metadata import distribution; p = Path(nats.__file__); "
                "print(json.dumps({'dependency': str(p), 'mtime_ns': p.stat().st_mtime_ns, "
                "'source': scripts.entry.__file__, "
                "'editable': json.loads(distribution('agentihooks').read_text('direct_url.json') or '{}')}))",
            ],
            env,
            Path(env["HOME"]),
        )
        receipt = target.parent.parent / "uv-receipt.toml"
        sample.update(
            target=str(target),
            command_rc=command_result.returncode,
            command_error=command_result.stderr[-1500:],
            dependency_rc=dependency_result.returncode,
            dependency=dependency_result.stdout.strip(),
            dependency_error=dependency_result.stderr[-1500:],
            receipt_ns=receipt.stat().st_mtime_ns if receipt.exists() else None,
        )
    except OSError as exc:
        sample.update(command_rc=1, dependency_rc=1, command_error=str(exc))
    return sample


@pytest.mark.network
@pytest.mark.timeout(600)
@pytest.mark.feature("cli-survives-reinstall")
def test_command_stays_available_during_real_init(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    first = _run([find_uv_bin(), "tool", "install", "--editable", ".[nats]"], env)
    assert first.returncode == 0, first.stderr
    command = tmp_path / "bin" / "agentihooks"
    before = _sample(command, env)
    assert before["command_rc"] == before["dependency_rc"] == 0, before

    samples = [before]
    with tempfile.TemporaryFile(mode="w+") as log:
        with subprocess.Popen(
            [str(command), "init", "--target", "codex", "--profile", "default", "--herdr", "no", "--verbose"],
            cwd=REPO,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        ) as process:
            deadline = time.monotonic() + 540
            while process.poll() is None and time.monotonic() < deadline:
                samples.append(_sample(command, env))
                time.sleep(0.02)
            if process.poll() is None:
                process.kill()
            returncode = process.wait(timeout=15)
        log.seek(0)
        output = log.read()
    samples.append(_sample(command, env))
    failures = [item for item in samples if item["command_rc"] or item["dependency_rc"]]
    report = json.dumps({"before": before, "after": samples[-1], "samples": len(samples), "failures": failures})
    assert not failures, report
    assert returncode == 0, output + report
    assert "CLI installed via:" in output, output + report
    assert len(samples) > 2, report
    installed = json.loads(str(samples[-1]["dependency"]))
    assert installed["source"] == str(REPO / "scripts" / "entry.py"), report
    assert installed["editable"]["dir_info"]["editable"] is True, report
    print(report)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["", "install", "validation"])
@pytest.mark.feature("cli-survives-reinstall")
def test_replacement_publishes_only_a_complete_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool, failure: str
) -> None:
    from scripts import updater

    tools = tmp_path / "tools"
    binary = tmp_path / "bin"
    binary.mkdir()
    old = tmp_path / "old" / "agentihooks"
    old.parent.mkdir()
    old.write_text("#!/bin/sh\necho old\n")
    old.chmod(0o755)
    command = binary / "agentihooks"
    if existing:
        command.symlink_to(old)
    stages: list[Path] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if argv[1:3] == ["tool", "dir"]:
            path = binary if "--bin" in argv else tools
            return subprocess.CompletedProcess(argv, 0, str(path) + "\n", "")
        if argv[1:3] == ["tool", "install"]:
            environment = kwargs["env"]
            assert isinstance(environment, dict)
            stage = Path(environment["UV_TOOL_DIR"])
            assert stage != tools
            assert not command.exists() or command.resolve() == old
            stages.append(stage)
            if failure == "install":
                return subprocess.CompletedProcess(argv, 1, "", "install failed")
            scripts = stage / "agentihooks" / "bin"
            scripts.mkdir(parents=True)
            (scripts / "python").symlink_to(sys.executable)
            entries = Path(environment["UV_TOOL_BIN_DIR"])
            entries.mkdir(parents=True, exist_ok=True)
            for name in ("agentihooks", "agentihooks-pr-body"):
                target = scripts / name
                target.write_text("#!/bin/sh\necho new\n")
                target.chmod(0o755)
                (entries / name).symlink_to(target)
            return subprocess.CompletedProcess(argv, 0, "", "")
        assert not command.exists() or command.resolve() == old
        return subprocess.CompletedProcess(argv, int(failure == "validation"), "", failure)

    monkeypatch.setattr(updater.subprocess, "run", run)
    result = updater.install_uv_tool(["uv", "tool", "install", "--force", "agentihooks[nats]"])

    assert bool(result.returncode) == bool(failure)
    assert old.read_text() == "#!/bin/sh\necho old\n"
    if failure:
        assert command.exists() == existing
        if existing:
            assert command.resolve() == old
    else:
        assert command.read_text() == "#!/bin/sh\necho new\n"
        assert (binary / "agentihooks-pr-body").read_text() == "#!/bin/sh\necho new\n"
        assert command.resolve().is_relative_to(stages[0])


@pytest.mark.parametrize("listed", [True, False], ids=["processes listed", "no process table"])
@pytest.mark.feature("cli-reinstall-ends")
def test_a_replacement_retires_only_old_environments_no_process_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    from hooks import proc
    from scripts import updater

    tools = tmp_path / "tools"
    binary = tmp_path / "bin"
    hour = 3600
    ages = {".agentihooks-idle": 2, ".agentihooks-used": 2, ".agentihooks-young": 0.5, "agentihooks": 2, "semgrep": 2}
    for name, hours in ages.items():
        (tools / name / "tools").mkdir(parents=True)
        at = time.time() - hours * hour
        os.utime(tools / name, (at, at))
    for name, days in {".agentihooks-forgotten": 60, ".agentihooks-linked": 1}.items():
        (tools / name).symlink_to("semgrep")
        at = time.time() - days * 24 * hour
        os.utime(tools / name, (at, at), follow_symlinks=False)
    argv = (f"{tools}/.agentihooks-used/tools/agentihooks/bin/python", f"{binary}/agentihooks", "hive", "run")
    table = {7: proc.Process(7, 1, 7, 7, 1, "S", "python", argv)} if listed else {}
    monkeypatch.setattr(proc, "processes", lambda: table)
    commands: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        if argv[1:3] == ["tool", "dir"]:
            return subprocess.CompletedProcess(argv, 0, f"{binary if '--bin' in argv else tools}\n", "")
        if argv[1:3] == ["tool", "install"]:
            environment = kwargs["env"]
            assert isinstance(environment, dict)
            scripts = Path(environment["UV_TOOL_DIR"]) / "agentihooks" / "bin"
            scripts.mkdir(parents=True)
            (scripts / "agentihooks").touch()
            entries = Path(environment["UV_TOOL_BIN_DIR"])
            entries.mkdir()
            (entries / "agentihooks").symlink_to(scripts / "agentihooks")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(updater.subprocess, "run", run)
    assert updater.install_uv_tool(["uv", "tool", "install", "--force", "agentihooks[nats]"]).returncode == 0

    install = next(argv for argv in commands if argv[1:3] == ["tool", "install"])
    assert install[install.index("--refresh-package") + 1] == "agentihooks"
    current = (binary / "agentihooks").resolve(strict=True)
    folders = {name for name in ages if (tools / name).is_dir() and not (tools / name).is_symlink()}
    assert folders == (ages.keys() - {".agentihooks-idle"} if listed else ages.keys())
    if listed:
        stored = tools / ".agentihooks-idle" / "tools" / "agentihooks" / "bin" / "agentihooks"
        assert stored.resolve(strict=True) == current
        assert updater.install_uv_tool(["uv", "tool", "install", "--force", "agentihooks[nats]"]).returncode == 0
        assert stored.resolve(strict=True) == (binary / "agentihooks").resolve(strict=True) != current
    assert (tools / ".agentihooks-linked").is_symlink()
    assert (tools / ".agentihooks-forgotten").is_symlink() is not listed
    assert not list(tools.glob(".retired-*"))


@pytest.mark.feature("cli-survives-reinstall")
def test_update_uses_the_safe_replacement_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import updater

    monkeypatch.setattr(updater, "install_mode", lambda source_checkout: "uv-tool")
    monkeypatch.setattr(updater, "installed_version", lambda: "1.0")
    monkeypatch.setattr(updater, "latest_version", lambda: "2.0")
    monkeypatch.setattr(updater, "version_after_upgrade", lambda: "2.0")
    calls: list[list[str]] = []

    def install(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(updater, "install_uv_tool", install, raising=False)
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: pytest.fail("live reinstall"))
    assert updater.run_update(echo=lambda text: None) == 0
    assert calls == [updater.upgrade_command("uv-tool")]


@pytest.mark.feature("cli-survives-reinstall")
def test_update_reads_the_version_from_the_published_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import updater

    tools = tmp_path / "tools"
    old = tools / "old" / "bin" / "python"
    new = tools / "new" / "bin" / "agentihooks"
    new.parent.mkdir(parents=True)
    new.touch()
    command = tmp_path / "agentihooks"
    command.symlink_to(new)
    monkeypatch.setattr(updater, "_uv_tools_dir", lambda: tools)
    monkeypatch.setattr(updater.sys, "prefix", str(old.parent.parent))
    monkeypatch.setattr(updater.sys, "executable", str(old))
    monkeypatch.setattr(updater.shutil, "which", lambda name: str(command))
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "2.0\n", "")

    monkeypatch.setattr(updater.subprocess, "run", run)
    assert updater.version_after_upgrade() == "2.0"
    assert calls[0][0] == str(new.parent / "python")
