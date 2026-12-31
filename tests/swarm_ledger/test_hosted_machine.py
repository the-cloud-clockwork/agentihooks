import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from hooks.lifecycle import ledger_servers
from scripts.doctor import interventions
from scripts.swarm import ledger_watchdog
from scripts.swarm_ledger import hosted_probe, ledger_hook, ledger_link, ledger_server, server_compose

pytestmark = pytest.mark.unit
HOSTED = "https://ledger.example.test"


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for key in (
        hosted_probe.HOSTED_ENV,
        "LEDGER_URL",
        "SWARM_URL",
        "LEDGER_AUTOSTART",
        "AGENTIHOOKS_PROOF_LEDGER",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    monkeypatch.setattr(ledger_hook, "LEDGER_DIR", tmp_path)
    (tmp_path / "kept.json").write_text("{}")
    return tmp_path


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.parametrize("credential", [False, True])
def test_hosted_ownership_survives_an_outage_without_local_fallback(
    machine: Path, monkeypatch: pytest.MonkeyPatch, credential: bool
) -> None:
    monkeypatch.setenv(hosted_probe.HOSTED_ENV, HOSTED)
    if credential:
        monkeypatch.setenv("AGENTIHOOKS_LEDGER_AGENT_TOKEN", "test-only-token")
    monkeypatch.setattr(hosted_probe, "_answers", {HOSTED: False})
    assert ledger_link.remote()
    assert ledger_link.local_mode()
    assert ledger_link.base() == HOSTED
    assert ledger_link.page_url("my-swarm") == f"{HOSTED}/my-swarm"


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
def test_every_hosted_start_and_repair_entry_point_leaves_local_services_absent(
    machine: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(hosted_probe.HOSTED_ENV, HOSTED)
    monkeypatch.setattr(hosted_probe, "_answers", {HOSTED: False})
    probe = Mock(side_effect=AssertionError("hosted machine probed a local socket"))
    launch = Mock(side_effect=AssertionError("hosted machine launched a local service"))
    monkeypatch.setattr(ledger_hook.socket, "create_connection", probe)
    monkeypatch.setattr(ledger_hook.subprocess, "Popen", launch)
    monkeypatch.setattr(ledger_server, "start_server", launch)
    monkeypatch.setattr(ledger_server.ledger_link, "serving", probe)
    monkeypatch.setattr(interventions, "_call", launch)
    ledger_hook.serve_ledgers()
    ledger_server.ensure()
    assert capsys.readouterr().out.strip() == HOSTED
    ledger_server.reload()
    assert capsys.readouterr().out.strip() == HOSTED
    assert (
        ledger_watchdog.relaunch(
            cast(ledger_watchdog.Host, SimpleNamespace(run=launch, folder=machine)), ["server"], "--ensure"
        )
        == ""
    )
    assert server_compose.start(machine, run=launch) == ""
    assert (
        "hosted"
        in interventions.restart_ledger_server(
            interventions.Context(None, None, "watched", "doctor", pidfile=machine / ".server.pid", code=machine),
            SimpleNamespace(),
        ).lower()
    )
    probe.assert_not_called()
    launch.assert_not_called()


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
def test_a_standalone_machine_keeps_its_own_ledger(machine: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert not ledger_link.remote()
    assert ledger_link.local_mode()
    assert ledger_link.base().startswith("http://127.0.0.1:")
    monkeypatch.setattr(ledger_hook.socket, "create_connection", Mock(side_effect=ConnectionRefusedError))
    launch = Mock()
    monkeypatch.setattr(ledger_hook.subprocess, "Popen", launch)
    ledger_hook.serve_ledgers()
    launch.assert_called_once()
    assert "--ensure" in launch.call_args.args[0]


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("joined", [False, True])
def test_install_retires_only_hosted_ledger_containers_and_preserves_data(
    machine: Path, monkeypatch: pytest.MonkeyPatch, hosted: bool, joined: bool
) -> None:
    settings = machine / ".agentihooks"
    settings.mkdir()
    stopgap = settings / "ledger-local.env"
    stopgap.write_text("LEDGER_AUTOSTART=0\n")
    if hosted:
        monkeypatch.setenv(hosted_probe.HOSTED_ENV, HOSTED)
    rows = "swarm one\napi two\nfront three\nswarm-tailnet four\ncontroller five\nnats six\nredis seven\nredis-tailnet eight\n"
    if joined:
        rows += "hive nine\nnats-tailnet ten\n"
    run = Mock(return_value=subprocess.CompletedProcess([], 0, rows, ""))
    ledger_servers.retire_hosted(machine, os.environ, run)
    assert (machine / "kept.json").read_text() == "{}"
    if not hosted:
        run.assert_not_called()
        assert stopgap.exists()
    else:
        assert not stopgap.exists()
        removals = [call.args[0] for call in run.call_args_list if "rm" in call.args[0]]
        expected = ["one", "two", "three", "four", "five"] + ([] if joined else ["six"]) + ["seven", "eight"]
        assert removals == [["docker", "container", "rm", "--force", *expected]]
        assert all("--volumes" not in call.args[0] and "-v" not in call.args[0] for call in run.call_args_list)


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
def test_a_hosted_init_never_starts_a_local_stack(machine: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from scripts.swarm import stack_init

    monkeypatch.setenv(hosted_probe.HOSTED_ENV, HOSTED)
    run = Mock(side_effect=AssertionError("hosted init launched a local stack"))
    out = io.StringIO()
    assert stack_init.init([], os.environ, run, Mock(), out, "my-swarm") == 0
    assert f"{HOSTED}/my-swarm" in out.getvalue()
    run.assert_not_called()


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
def test_retirement_uses_the_adopted_project_and_leaves_other_stacks_alone(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(hosted_probe.HOSTED_ENV, HOSTED)
    settings = machine / ".agentihooks"
    stack = settings / "swarm-stack"
    stack.mkdir(parents=True)
    (stack / "compose.yaml").write_text("preserved stack")
    (stack / ".env").write_text("SWARM_COMPOSE_PROJECT=hosted-owned\n")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(settings))
    monkeypatch.setenv("SWARM_COMPOSE_PROJECT", "separate-standalone")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "swarm owned\n", ""))
    ledger_servers.retire_hosted(machine, os.environ, run)
    assert "label=com.docker.compose.project=hosted-owned" in run.call_args_list[0].args[0]
    assert run.call_args_list[1].args[0] == ["docker", "container", "rm", "--force", "owned"]
    assert (stack / "compose.yaml").read_text() == "preserved stack"
    assert (stack / ".env").read_text() == "SWARM_COMPOSE_PROJECT=hosted-owned\n"
    assert "profiles: [standalone-ledger]" in (stack / "deploy/compose/adopt.yaml").read_text()


@pytest.mark.feature("hosted-machines-have-no-local-ledger")
@pytest.mark.parametrize("configuration", ["environment-file", "profile-settings"])
@pytest.mark.parametrize("copy", ["deploy/compose", "scripts/swarm/stack/deploy/compose"])
def test_tailnet_reads_persisted_hosted_ownership_before_selecting_services(
    machine: Path, configuration: str, copy: str
) -> None:
    root = Path(__file__).resolve().parents[2]
    settings = machine / ".agentihooks"
    settings.mkdir()
    claude = machine / ".claude"
    claude.mkdir()
    if configuration == "environment-file":
        (settings / ".env").write_text(f"{hosted_probe.HOSTED_ENV}={HOSTED}\n")
    else:
        (claude / "settings.json").write_text(json.dumps({"env": {hosted_probe.HOSTED_ENV: HOSTED}}))
    binaries = machine / "bin"
    binaries.mkdir()
    scripts = {
        "agentihooks": f"#!{sys.executable}\nfrom scripts.entry import main\nmain()\n",
        "tailscale": "#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' 100.64.1.1\n",
        "docker": f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
        "Path(os.environ['DOCKER_ARGS_FILE']).write_text('\\n'.join(sys.argv[1:]))\n",
    }
    for name, body in scripts.items():
        executable = binaries / name
        executable.write_text(body)
        executable.chmod(0o755)
    argv = machine / "docker-args"
    environ = {
        **os.environ,
        "HOME": str(machine),
        "AGENTIHOOKS_HOME": str(settings),
        "CLAUDE_CONFIG_DIR": str(claude),
        "PYTHONPATH": str(root),
        "PATH": f"{binaries}:{os.environ['PATH']}",
        "DOCKER_ARGS_FILE": str(argv),
    }
    environ.pop(hosted_probe.HOSTED_ENV, None)
    result = subprocess.run(
        ["bash", str(root / copy / "start-tailnet.sh")],
        cwd=root,
        env=environ,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    selected = argv.read_text().splitlines()
    assert "nats-tailnet" in selected
    assert "swarm-tailnet" not in selected
    assert "standalone-ledger" not in selected
