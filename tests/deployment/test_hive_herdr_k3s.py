from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.docker, pytest.mark.feature("hive-herdr-pod")]


@pytest.mark.feature("hive-herdr-pod")
@pytest.mark.timeout(850)
def test_one_worker_and_herdr_start_in_k3s_with_stable_ssh(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(ROOT / "deploy/helm/agentihooks-swarm/ci/hive-herdr-proof.sh")],
        cwd=ROOT,
        env={**os.environ, "HERDR_PROOF_DIR": str(tmp_path)},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=800,
        check=False,
    )
    report = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    report.mkdir(parents=True, exist_ok=True)
    (report / "hive-herdr-k3s.log").write_text(result.stdout)
    assert result.returncode == 0, result.stdout[-16000:]
    assert "k3s worker and herdr SSH, stable host identity and network boundaries: passed" in result.stdout
