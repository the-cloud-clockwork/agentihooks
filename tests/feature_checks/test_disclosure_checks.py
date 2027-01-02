from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import owned_launches, tool_deps
from scripts.feature_checks import (
    fastmcp_lint_refuses_fault,
    http_daemon_lifecycle,
    installed_home_templates,
    mcp_template_resources,
    skills_provider_transforms,
)

pytestmark = [pytest.mark.unit, pytest.mark.feature("disclosure-session-checks")]

CHECKS = {
    "installed_home_templates": (
        "from hooks.context import profile_chain; from scripts.profiles import doctrine_check; "
        "doctrine_check.home_chain = profile_chain.rendered_chain"
    ),
    "mcp_template_resources": "from hooks.mcp.providers import templates; templates.register = lambda *args: None",
    "fastmcp_lint_refuses_fault": "from scripts import fastmcp_lint; fastmcp_lint.main = lambda *args: 0",
    "http_daemon_lifecycle": (
        "from scripts import mcp_daemon; from types import SimpleNamespace; "
        "mcp_daemon.ensure_running = lambda *args, **kwargs: SimpleNamespace(running=False, pid=None, detail='removed')"
    ),
    "skills_provider_transforms": (
        "from fastmcp import FastMCP; original = FastMCP.add_transform; "
        "FastMCP.add_transform = lambda self, transform: None if type(transform).__name__ "
        "in {'ResourcesAsTools', 'PromptsAsTools'} else original(self, transform)"
    ),
}


def _private_env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(owned_launches.state_home()),
        "PATH": os.defpath,
    }


@pytest.mark.feature("disclosure-session-checks")
@pytest.mark.parametrize("name", CHECKS)
def test_registered_checks_exercise_the_installed_build(name: str) -> None:
    from scripts.swarm import fresh_proof

    module = {
        "installed_home_templates": installed_home_templates,
        "mcp_template_resources": mcp_template_resources,
        "fastmcp_lint_refuses_fault": fastmcp_lint_refuses_fault,
        "http_daemon_lifecycle": http_daemon_lifecycle,
        "skills_provider_transforms": skills_provider_transforms,
    }[name]
    assert fresh_proof.CHECKS[name.replace("_", "-")] is module.read
    assert module.read() is True


@pytest.mark.feature("disclosure-session-checks")
@pytest.mark.parametrize("name", CHECKS)
def test_checks_refuse_their_removed_capability(name: str, tmp_path: Path) -> None:
    source = (
        f"{CHECKS[name]}; import sys; from pathlib import Path; "
        f"from scripts.feature_checks.{name} import probe; "
        "sys.exit(0 if probe(Path(sys.argv[1])) else 1)"
    )
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), "-c", source, str(tmp_path / "profile")],
        cwd=Path(__file__).resolve().parents[2],
        env=_private_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr, done.stderr


@pytest.mark.feature("disclosure-session-checks")
def test_daemon_cleanup_kills_a_daemon_that_misses_the_port_wait(tmp_path: Path) -> None:
    import json
    import time

    source = (
        "from scripts import mcp_daemon; mcp_daemon.PORT_WAIT_SECONDS = 0.01; "
        "import sys; from pathlib import Path; "
        "from scripts.feature_checks import http_daemon_lifecycle as check; check.START_SECONDS = 0; "
        "sys.exit(0 if check.probe(Path(sys.argv[1])) else 1)"
    )
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), "-c", source, str(tmp_path / "profile")],
        cwd=Path(__file__).resolve().parents[2],
        env=_private_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    record = json.loads((tmp_path / "mcp-daemon.pid").read_text())
    assert record["pid"] in _recorded_servers()
    for _ in range(50):
        try:
            os.kill(record["pid"], 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(record["pid"], 0)


@pytest.mark.feature("disclosure-session-checks")
def test_daemon_cleanup_kills_concurrent_daemons_under_load(tmp_path: Path) -> None:
    import json
    import time
    from concurrent.futures import ThreadPoolExecutor

    source = (
        "from scripts import mcp_daemon; mcp_daemon.PORT_WAIT_SECONDS = 0.01; "
        "import sys; from pathlib import Path; "
        "from scripts.feature_checks import http_daemon_lifecycle as check; check.START_SECONDS = 0; "
        "sys.exit(0 if check.probe(Path(sys.argv[1])) else 1)"
    )
    root = Path(__file__).resolve().parents[2]
    python = str(tool_deps.command_python() or sys.executable)

    def run_one(index: int) -> tuple[subprocess.CompletedProcess[str], Path]:
        home = tmp_path / f"home-{index}"
        home.mkdir()
        done = subprocess.run(
            [python, "-c", source, str(home / "profile")],
            cwd=root,
            env=_private_env(home),
            capture_output=True,
            text=True,
            timeout=30,
        )
        return done, home

    with ThreadPoolExecutor(max_workers=24) as pool:
        results = list(pool.map(run_one, range(24)))

    pids: list[int] = []
    for done, home in results:
        assert done.returncode == 1, done.stderr
        assert "Traceback" not in done.stderr, done.stderr
        record = json.loads((home / "mcp-daemon.pid").read_text())
        pids.append(int(record["pid"]))
    assert set(pids) <= _recorded_servers()

    for _ in range(50):
        if all(_dead(pid) for pid in pids):
            break
        time.sleep(0.1)
    survivors = [pid for pid in pids if not _dead(pid)]
    assert not survivors, f"daemons still alive after their probes exited: {survivors}"


def _dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _recorded_servers() -> set[int]:
    records = owned_launches.read_records(owned_launches.state_home())
    return {record["identity"]["pid"] for record in records if record["kind"] == "tool-server"}


@pytest.mark.feature("disclosure-session-checks")
def test_daemon_cleanup_survives_an_ineffective_stop(tmp_path: Path) -> None:
    import json

    source = (
        "from scripts import mcp_daemon; mcp_daemon.stop = lambda: True; "
        "import sys; from pathlib import Path; "
        "from scripts.feature_checks.http_daemon_lifecycle import probe; "
        "sys.exit(0 if probe(Path(sys.argv[1])) else 1)"
    )
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), "-c", source, str(tmp_path / "profile")],
        cwd=Path(__file__).resolve().parents[2],
        env=_private_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    record = json.loads((tmp_path / "mcp-daemon.pid").read_text())
    assert record["pid"] in _recorded_servers()
    with pytest.raises(ProcessLookupError):
        os.kill(record["pid"], 0)
