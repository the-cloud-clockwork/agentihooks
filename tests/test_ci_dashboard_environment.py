import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("dashboard-checker-environment-imports")
def test_dashboard_environment_imports_metrics_and_identity(tmp_path: Path) -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    [prepare] = [
        step
        for step in workflow["jobs"]["lint-actions"]["steps"]
        if step.get("name") == "Prepare the dashboard query checker in the background"
    ]
    [setup] = [line.strip() for line in prepare["run"].splitlines() if "(python -m venv" in line]
    install = setup.removeprefix("(").split('; echo $? > "$RUNNER_TEMP/columns-venv.status"', 1)[0]
    environment = {key: value for key, value in os.environ.items() if key != "PIP_CONSTRAINT"}
    environment["RUNNER_TEMP"] = str(tmp_path)
    subprocess.run(["bash", "-euo", "pipefail", "-c", install], cwd=ROOT, env=environment, check=True)
    subprocess.run(
        [
            str(tmp_path / "columns/bin/python"),
            "-c",
            "import importlib.metadata as metadata; "
            "import scripts.swarm.metrics; import scripts.gates.identity; "
            "print('metrics and identity imported'); "
            "print({name: metadata.requires(name) for name in ('tree-sitter', 'tree-sitter-bash')})",
        ],
        cwd=ROOT,
        env=environment,
        check=True,
    )
