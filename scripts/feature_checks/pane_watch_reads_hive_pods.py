import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from scripts.scheduler import pane_hosts
from scripts.scheduler.pane_watch import Watch

POD = "hive-jr63-worker-0"
HIVES = [{"name": "hive-jr63", "members": {POD: {"heartbeat_at": 0}}}]
MACHINE = {"label": "hive-jr63-0", "target": "ssh://worker@node:2230", "session": "default"}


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
        "status": {"phase": phase},
    }


def answer(argv: list[str], environ: dict[str, str], incoming: str | None = None) -> str:
    """A cluster with the one pod, and an ssh that has no login."""
    if argv[:2] == ["kubectl", "get"]:
        return json.dumps({"items": [pod()]})
    if argv[:2] == ["kubectl", "exec"] and POD in argv:
        return 'loaded 3 files\n[{"pane": "in the pod"}]\n'
    raise RuntimeError("ssh did not complete successfully (255): Permission denied (publickey).")


def reads_pod() -> bool:
    backend = pane_hosts.Hosts({})
    backend.catalog = {"pod": MACHINE}
    with (
        patch.object(pane_hosts, "run", answer),
        patch.object(pane_hosts.publications, "connect"),
        patch.object(pane_hosts.registry, "hives", return_value=HIVES),
    ):
        try:
            return backend.observe("pod") == [{"pane": "in the pod"}]
        except RuntimeError:
            return False


def untold() -> Mock:
    """Two machines that do not answer and a master that takes no message."""
    backend = Mock()
    backend.machines.return_value = ["first", "second"]
    backend.observe.side_effect = OSError("machine did not answer")
    backend.notify.side_effect = RuntimeError("the inbox refused the notice")
    backend.current_targets.return_value = None
    backend.slugs.return_value = ["swarm"]
    return backend


def pass_survives() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        watch = Watch(Path(folder), untold())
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
