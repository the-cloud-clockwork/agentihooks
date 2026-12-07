import os
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.swarm import stack_init
from scripts.swarm_ledger import server_compose


def test_recreated_controller_starts_while_swarm_is_unhealthy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "ledger"
    folder.mkdir()
    config = tmp_path / "compose.yaml"
    reports = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    reports.mkdir(parents=True, exist_ok=True)
    prefix = ["docker", "compose", "--project-name", f"controller-probe-{uuid.uuid4().hex}", "--file", str(config)]
    services: dict[str, Any] = {
        name: {"image": "busybox:1.37", "command": ["sleep", "3600"]} for name in ("swarm", "api", "controller")
    }
    services["swarm"]["healthcheck"] = {
        "test": ["CMD", "false"],
        "interval": "1s",
        "timeout": "1s",
        "retries": 1,
    }
    services["controller"]["depends_on"] = {"swarm": {"condition": "service_healthy"}}
    services["controller"]["restart"] = "unless-stopped"
    monkeypatch.setattr(server_compose, "adopted", lambda folder, environ: True)
    monkeypatch.setattr(stack_init, "compose", lambda stack, *args: [*prefix, *args])
    monkeypatch.setattr(server_compose, "TIMEOUT_S", 30)

    def cli(*args: str) -> str:
        return subprocess.run([*prefix, *args], capture_output=True, text=True, check=True, timeout=60).stdout.strip()

    try:
        for before in (True, False):
            services["controller"]["environment"] = {"REVISION": f"{before}-old"}
            config.write_text(yaml.safe_dump({"services": services}))
            cli("up", "-d", "--no-deps", "api", "controller")
            old = cli("ps", "--all", "--quiet", "controller")
            services["controller"]["environment"] = {"REVISION": f"{before}-new"}
            config.write_text(yaml.safe_dump({"services": services}))
            outcomes: list[subprocess.CompletedProcess[str]] = []

            def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                command = [arg for arg in argv if arg != "--no-deps"] if before else argv
                done = subprocess.run(command, **kwargs)
                if "controller" in argv and "up" in argv:
                    outcomes.append(done)
                return done

            assert server_compose.start(folder, dict(os.environ), run) == ""
            current = cli("ps", "--all", "--quiet", "controller")
            state = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Status}}", current],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            ).stdout.strip()
            print(
                f"before={before} recreated={current != old} controller={state} compose_exit={outcomes[0].returncode}"
            )
            print(outcomes[0].stderr)
            with (reports / "controller-recreation.txt").open("a") as report:
                report.write(
                    f"before={before} recreated={current != old} controller={state} "
                    f"compose_exit={outcomes[0].returncode}\n{outcomes[0].stderr}\n"
                )
            assert current != old
            assert state == ("created" if before else "running")
            assert outcomes[0].returncode == (1 if before else 0)
    finally:
        if config.exists():
            cli("down", "--remove-orphans")
