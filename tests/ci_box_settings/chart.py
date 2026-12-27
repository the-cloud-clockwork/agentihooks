"""The CI box settings chart rendered with the example values it ships."""

import subprocess
from pathlib import Path
from typing import Any

import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-ci-box-settings"
EXAMPLE = CHART / "examples/ci-pool.yaml"


def helm(*settings: str) -> subprocess.CompletedProcess[str]:
    """Render the chart with its example values and the given --set values."""
    command = ["helm", "template", "ci-box-settings", str(CHART), "-f", str(EXAMPLE), "--namespace", "kube-system"]
    command += [part for setting in settings for part in ("--set", setting)]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def render(*settings: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Return the rendered objects by kind and name."""
    done = helm(*settings)
    assert done.returncode == 0, done.stderr
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(done.stdout) if doc}


def files() -> dict[str, str]:
    """Return the files the chart gives the pod of a machine."""
    return render("nodes.ci-node-1.enabled=true")["ConfigMap", "ci-box-settings-ci-node-1"]["data"]


def program(folder: Path, name: str, text: str) -> None:
    """Write a stand-in program."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(f"#!/usr/bin/env bash\n{text}")
    (folder / name).chmod(0o755)
