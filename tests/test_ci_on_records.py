"""The two scripts CI gates use: one runs a command on NATS records of its own, one installs what only the base needs."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".github/scripts"
SERVER = """#!/usr/bin/env bash
set -euo pipefail
while [[ "$1" != --ports_file_dir ]]; do shift; done
printf '{"nats":["nats://127.0.0.1:4999"]}' > "$2/nats-server_$$.ports"
echo "$$" > "$2/pid"
exec sleep 60
"""
SHOW = 'printf "%s\\n" "$AGENTIHOOKS_HOME" "$AGENTIHOOKS_SWARM_STORE" "$AGENTIHOOKS_SWARM_STORE_CREATE" "${REDIS_URL-none}"'


def _run(tmp_path: Path, *command: str) -> subprocess.CompletedProcess[str]:
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "nats-server").write_text(SERVER)
    (folder / "nats-server").chmod(0o755)
    environ = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "REDIS_URL": "redis://127.0.0.1:1/0"}
    script = [str(SCRIPTS / "on-records.sh"), str(tmp_path / "home"), *command]
    return subprocess.run(["bash", *script], env=environ, capture_output=True, text=True, timeout=30)


@pytest.mark.feature("ci-gates-on-records")
def test_a_command_gets_records_of_its_own_and_no_redis_and_its_server_ends_with_it(tmp_path: Path) -> None:
    found = _run(tmp_path, "bash", "-c", SHOW)
    assert found.returncode == 0, found.stderr
    assert found.stdout.split() == [str(tmp_path / "home"), "records", "1", "none"]
    saved = (tmp_path / "home/root-bus/bus.env").read_text()
    assert "AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=nats://127.0.0.1:4999\n" in saved
    assert not Path("/proc", (tmp_path / "home/nats/pid").read_text().strip()).exists()


@pytest.mark.feature("ci-gates-on-records")
def test_the_exit_of_the_command_is_the_exit_of_the_script(tmp_path: Path) -> None:
    assert _run(tmp_path, "bash", "-c", "exit 7").returncode == 7


@pytest.mark.feature("ci-gates-on-records")
def test_only_the_packages_the_head_dropped_are_installed_at_the_pin_of_the_base(tmp_path: Path) -> None:
    base, head = tmp_path / "base.lock", tmp_path / "head.lock"
    base.write_text("# a\nanyio==4.1.0\ngone==8.1.0 \\\n    --hash=sha256:aa\nold==2.0 ; sys_platform == 'win32'\n")
    head.write_text("anyio==4.2.0\n")
    script = ["bash", str(SCRIPTS / "base-only-deps.sh")]
    found = subprocess.run([*script, str(base), str(head), "echo", "install"], capture_output=True, text=True)
    assert found.returncode == 0, found.stderr
    assert found.stdout.splitlines()[-1] == "install --no-deps gone==8.1.0 old==2.0"
    same = subprocess.run([*script, str(head), str(head), "false"], capture_output=True, text=True)
    assert same.returncode == 0, same.stderr


@pytest.mark.feature("ci-gates-on-records")
@pytest.mark.parametrize("name", ["hierarchy-cpu", "ledger-load", "test", "tick-equivalence"])
def test_a_gate_that_runs_the_base_beside_the_head_installs_what_only_the_base_needs(name: str) -> None:
    jobs = yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())["jobs"]
    runs = [step.get("run", "") for job in jobs.values() for step in job.get("steps", [])]
    assert any("base-only-deps.sh" in run for run in runs)


@pytest.mark.feature("ci-gates-on-records")
@pytest.mark.parametrize("name", ["hierarchy-cpu", "ledger-load", "events-smoke", "feature-suite"])
def test_no_gate_starts_a_redis_and_each_that_opens_the_store_installs_the_pinned_nats_server(name: str) -> None:
    text = (ROOT / f".github/workflows/{name}.yml").read_text()
    assert "redis" not in text.lower()
    for job in yaml.safe_load(text)["jobs"].values():
        steps = job.get("steps", [])
        uses = [step.get("uses", "") for step in steps]
        opens = any("on-records.sh" in step.get("run", "") or "events_smoke" in step.get("run", "") for step in steps)
        assert not opens or any(use.endswith("/.github/actions/nats-server") for use in uses)
