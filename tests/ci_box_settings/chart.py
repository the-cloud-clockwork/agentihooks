"""What the pod of a CI machine gets from the box settings chart, put together without Helm, which the suite refuses.

tests/ci_charts/box_settings.py renders the chart and compares it with these functions."""

from pathlib import Path
from typing import Any

import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-ci-box-settings"
EXAMPLE = CHART / "examples/ci-pool.yaml"


def values() -> dict[str, Any]:
    """Return the values of the chart with those of its example over them."""
    return yaml.safe_load((CHART / "values.yaml").read_text()) | yaml.safe_load(EXAMPLE.read_text())


def files() -> dict[str, str]:
    """Return the files the chart gives the pod of a machine."""
    given = values()
    lines = {
        name: "".join(f"{key} = {value}\n" for key, value in sorted(given[source].items()))
        for name, source in (("sysctls", "sysctls"), ("sysctl-defaults", "sysctlDefaults"))
    }
    throwaway = "".join(f"{folder}\n" for folder in given["throwaway"] + given["extraThrowaway"])
    return {path.name: path.read_text() for path in (CHART / "files").iterdir()} | lines | {"throwaway": throwaway}


def environment(node: str, enabled: str) -> dict[str, str]:
    """Return the environment of the pod of a machine."""
    return {"NODE_NAME": node, "ENABLED": enabled, "ROOT_MOUNT": values()["rootMount"]}


def program(folder: Path, name: str, text: str) -> None:
    """Write a stand-in program."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(f"#!/usr/bin/env bash\n{text}")
    (folder / name).chmod(0o755)
