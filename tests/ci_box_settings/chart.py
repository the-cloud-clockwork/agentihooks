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


def files(pod_disk: str = "") -> dict[str, str]:
    """Return the files the chart gives the pod of a machine."""
    given = values()
    defaults = given["sysctlDefaults"]
    lines = {
        name: "".join(f"{key} = {value}\n" for key, value in sorted(source.items()))
        for name, source in (("sysctls", defaults | given["sysctls"]), ("sysctl-defaults", defaults))
    }
    throwaway = "".join(f"{folder}\n" for folder in given["throwaway"] + given["extraThrowaway"])
    lines |= {"throwaway": throwaway, "pod-disk": f"{pod_disk}\n"}
    return {path.name: path.read_text() for path in (CHART / "files").iterdir()} | lines


def environment(node: str, enabled: str, keep_free: str = "", save_root_every: str = "") -> dict[str, str]:
    """Return the environment of the pod of a machine."""
    return {
        "NODE_NAME": node,
        "ENABLED": enabled,
        "ROOT_MOUNT": values()["rootMount"],
        "KEEP_FREE": keep_free,
        "SAVE_ROOT_EVERY": save_root_every,
    }


def program(folder: Path, name: str, text: str) -> None:
    """Write a stand-in program."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(f"#!/usr/bin/env bash\n{text}")
    (folder / name).chmod(0o755)
