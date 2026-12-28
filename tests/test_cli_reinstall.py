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
        command_result = _run([str(command), "--version"], env)
        dependency_result = _run(
            [
                str(python),
                "-c",
                "import json, nats; from pathlib import Path; from scripts.entry import main; "
                "p = Path(nats.__file__); "
                "print(json.dumps({'dependency': str(p), 'mtime_ns': p.stat().st_mtime_ns}))",
            ],
            env,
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
            [str(command), "init", "--target", "codex", "--profile", "default", "--herdr", "no"],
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
    assert returncode == 0, output
    assert "CLI installed via:" in output, output
    assert len(samples) > 2, report
    assert not failures, report
