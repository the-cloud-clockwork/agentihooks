import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("arguments", "route"),
    [
        (["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], "supervisor"),
        (["python", "/opt/swarm-node/worker_image.py", "report"], "tini"),
        (["python"], "tini"),
        (["cat", "/opt/swarm-node/supervisor.py"], "tini"),
    ],
)
def test_entrypoint_executes_supervisor_directly_and_keeps_tini_for_other_commands(
    tmp_path: Path, arguments: list[str], route: str
) -> None:
    root = Path(__file__).resolve().parents[1]
    tini = tmp_path / "tini"
    tini.write_text('#!/usr/bin/env bash\nprintf "tini\\n"\n')
    tini.chmod(0o700)
    interpreter = tmp_path / "python"
    interpreter.write_text('#!/usr/bin/env bash\nprintf "supervisor\\n"\n')
    interpreter.chmod(0o700)
    client = tmp_path / "agentihooks"
    client.write_text("#!/usr/bin/env bash\n")
    client.chmod(0o700)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        (root / "docker/swarm-node/entrypoint.sh")
        .read_text()
        .replace("/opt/swarm-node/ssh/start.sh", "true")
        .replace("/usr/bin/tini", str(tini))
    )
    result = subprocess.run(
        ["bash", str(entrypoint), *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == route


@pytest.mark.feature("herdr-host-policy")
def test_entrypoint_refuses_work_when_the_shared_herdr_policy_drifts(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 7, ["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], trace)
    assert result.returncode == 7
    assert trace.read_text().splitlines() == ["herdr apply", "herdr check"]
    assert result.stdout == ""
    assert "herdr report" in result.stderr


def _entrypoint(tmp_path: Path, check: int, arguments: list[str], trace: Path) -> subprocess.CompletedProcess[str]:
    root = Path(__file__).resolve().parents[1]
    client = tmp_path / "agentihooks"
    client.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\nprintf "%s\\n" "$*" >> "$HERDR_TRACE"\n'
        'printf "herdr report\\n"\n'
        f'if [[ "$*" == "herdr check" ]]; then exit {check}; fi\n'
    )
    client.chmod(0o700)
    for name, output in (("python", "supervisor"), ("tini", "tini")):
        fake = tmp_path / name
        fake.write_text(f'#!/usr/bin/env bash\nprintf "{output}\\n"\n')
        fake.chmod(0o700)
    entrypoint = tmp_path / "entrypoint.sh"
    entrypoint.write_text(
        (root / "docker/swarm-node/entrypoint.sh")
        .read_text()
        .replace("/opt/swarm-node/ssh/start.sh", "true")
        .replace("/usr/bin/tini", str(tmp_path / "tini"))
    )
    return subprocess.run(
        ["bash", str(entrypoint), *arguments],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "HERDR_TRACE": str(trace)},
        capture_output=True,
        text=True,
    )


@pytest.mark.feature("herdr-worker-entrypoint")
def test_the_worker_supervisor_starts_after_the_shared_herdr_policy_applies_and_checks(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 0, ["python", "/opt/swarm-node/supervisor.py", "attempt", "launch"], trace)
    assert result.returncode == 0
    assert trace.read_text().splitlines() == ["herdr apply", "herdr check"]
    assert result.stdout == "supervisor\n"


@pytest.mark.feature("herdr-worker-entrypoint")
@pytest.mark.parametrize(
    "arguments",
    [
        ["python", "-m", "scripts.swarm_v2.image_probe"],
        ["python", "/opt/swarm-node/worker_image.py", "report"],
        ["bash", "-c", "true"],
    ],
)
def test_probes_and_reports_run_on_a_drifted_image_with_clean_output(tmp_path: Path, arguments: list[str]) -> None:
    trace = tmp_path / "trace"
    result = _entrypoint(tmp_path, 7, arguments, trace)
    assert result.returncode == 0
    assert not trace.exists()
    assert result.stdout == "tini\n"
