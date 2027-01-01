import json
import os
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.pane_watch_finds_user_probe import executable
from scripts.scheduler import pane_hosts
from scripts.scheduler.pane_watch import Watch

POD = "hive-jr63-worker-0"
KUBECTL = """#!/bin/sh
echo "$@" >> "$HOME/kubectl"
case "$1" in
get) cat "$HOME/pods.json" ;;
exec) echo 'loaded 3 files'; echo '[{"pane": "in the pod"}]' ;;
esac
"""
DENIED = """#!/bin/sh
echo "$@" >> "$HOME/ssh"
echo 'Permission denied (publickey).' >&2
exit 255
"""


def pod(name: str = POD, phase: str = "Running") -> dict[str, Any]:
    return {
        "kind": "Pod",
        "metadata": {"name": name, "namespace": "workers"},
        "spec": {
            "containers": [
                {"name": "masters", "ports": [{"name": "masters-ssh", "containerPort": 2223}]},
                {"name": "hive", "ports": [{"name": "ssh", "containerPort": 2222}]},
            ]
        },
        "status": {"phase": phase, "podIP": "10.1.1.2", "hostIP": "10.0.0.2"},
    }


def machines(home: Path, pods: list[dict[str, Any]], kubectl: str = KUBECTL) -> pane_hosts.Hosts:
    tools = home / "bin"
    executable(tools / "kubectl", kubectl)
    executable(tools / "ssh", DENIED)
    (home / "pods.json").write_text(json.dumps({"items": pods}))
    backend = pane_hosts.Hosts({"HOME": str(home), "PATH": f"{tools}{os.pathsep}/usr/bin:/bin"})
    backend.catalog = {
        "pod": {"label": "hive-jr63-0", "target": "ssh://worker@10.0.0.2:2230", "session": "default"},
        "computer": {"label": "lab", "target": "ssh://worker@lab"},
    }
    return backend


def reads_pod() -> bool:
    hives = [{"name": "hive-jr63", "members": {POD: {"heartbeat_at": 0}}}]
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.object(pane_hosts.publications, "connect"),
        patch.object(pane_hosts.registry, "hives", return_value=hives),
    ):
        try:
            return machines(Path(folder), [pod()]).observe("pod") == [{"pane": "in the pod"}]
        except RuntimeError:
            return False


class Untold:
    """Two machines that do not answer and a master that takes no message."""

    def machines(self) -> list[str]:
        return ["first", "second"]

    def observe(self, machine: str) -> list[dict[str, Any]]:
        raise OSError("machine did not answer")

    def act(self, machine: str, row: dict[str, Any], action: str) -> None:
        raise RuntimeError("unexpected pane mutation")

    def notify(self, slug: str, reason: str) -> None:
        raise RuntimeError("the inbox refused the notice")

    def current_targets(self, machine: str) -> dict[str, str] | None:
        return None

    def refresh(self, targets: dict[str, str]) -> None:
        raise RuntimeError("unexpected machine mutation")

    def slugs(self) -> list[str]:
        return ["swarm"]


def pass_survives() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        watch = Watch(Path(folder), Untold())
        try:
            for now in (1000, 1400):
                watch.run_pass(now)
        except RuntimeError:
            return False
        return [row["machine"] for row in watch.last_day(1400) if row["kind"] == "dead-pane-notice"] == [
            "first",
            "second",
        ]


def holds() -> bool:
    return reads_pod() and pass_survives()
