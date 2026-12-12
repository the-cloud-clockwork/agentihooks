import json
import subprocess
from pathlib import Path

import pytest


@pytest.mark.feature("ledger-load-process-cpu-budgets")
@pytest.mark.parametrize(
    ("expression", "findings"),
    [
        ('busiest_window(results["cpu"])', 1),
        ('busiest_window([(at, used[0]) for at, used in results["server_cpu"]])', 0),
    ],
)
def test_cpu_rule_scans_the_executable_gate(tmp_path: Path, expression: str, findings: int) -> None:
    root = Path(__file__).resolve().parents[2]
    target = "tests/ledger_load/gate.py"
    source = f"def measure(results):\n    return {expression}\n"
    (tmp_path / target).parent.mkdir(parents=True)
    (tmp_path / target).write_text(source)
    (tmp_path / "tests/test_other.py").write_text(source)
    (tmp_path / ".semgrepignore").write_text((root / ".semgrepignore").read_text())
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    result = subprocess.run(
        [
            "semgrep",
            "scan",
            "--error",
            "--strict",
            "--timeout",
            "30",
            "--metrics",
            "off",
            "--x-ignore-semgrepignore-files",
            "--config",
            str(root / ".semgrep/features/ledger-load-process-cpu-budgets.yml"),
            "--json",
            target,
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == findings, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["errors"] == []
    assert report["paths"]["scanned"] == [target]
    assert len(report["results"]) == findings
    for finding in report["results"]:
        assert finding["path"] == target
        assert finding["check_id"].endswith("feature-ledger-load-process-cpu-budgets")
