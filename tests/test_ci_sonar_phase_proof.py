import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/coverage/sonar-phase-proof.sh"
pytestmark = pytest.mark.feature("sonar-same-input-phase-proof")


def test_the_probe_changes_only_jvm_processor_reporting(tmp_path: Path) -> None:
    scanner = tmp_path / "scanner"
    scanner.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'printf "%s\\n" "$SONAR_SCANNER_JAVA_OPTS" >> options\n'
        'printf "%s\\n" "$*" >> arguments\n'
    )
    scanner.chmod(0o755)
    env = os.environ | {
        "SCANNER": str(scanner),
        "SONAR_THREADS": "2",
        "SONAR_SCANNER_JAVA_OPTS": "-Xmx3g",
        "SONAR_PR": "dispatch-phase-proof",
    }
    for mode in ("control", "quota"):
        result = subprocess.run(
            ["bash", str(SCRIPT), "scan", mode],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    options = (tmp_path / "options").read_text().splitlines()
    arguments = (tmp_path / "arguments").read_text().splitlines()
    assert options == ["-Xmx3g", "-Xmx3g -XX:ActiveProcessorCount=2"]
    assert arguments[0] == arguments[1]
    assert "-Dsonar.python.analysis.threads=2" in arguments[0]
    assert "-Dsonar.pullrequest.key=dispatch-phase-proof" in arguments[0]


def test_the_probe_rejects_changed_analysis_results(tmp_path: Path) -> None:
    control = json.dumps({"gate": {"status": "OK"}, "coverage": "90"})
    (tmp_path / "control.json").write_text(control)
    (tmp_path / "quota.json").write_text(control)
    result = subprocess.run(
        ["bash", str(SCRIPT), "compare"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    (tmp_path / "quota.json").write_text(json.dumps({"gate": {"status": "OK"}, "coverage": "80"}))
    result = subprocess.run(
        ["bash", str(SCRIPT), "compare"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
