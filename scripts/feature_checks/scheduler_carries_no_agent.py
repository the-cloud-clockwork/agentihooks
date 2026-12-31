"""Play of the installed scheduler start by an engineer's launch: the service gets the store and hive its jobs need and
nothing of that engineer."""

import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

KEPT = {
    "HOME": "/home/probe",
    "PATH": "/usr/bin",
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_HIVE_ID": "hive-probe",
    "OPENBAO_URL": "https://probe",
}
AGENT = {
    "AGENTIHOOKS_CLAIM_FENCE": "made up",
    "AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0004",
    "AGENTIHOOKS_SWARM": "probe",
    "AGENTIHOOKS_SWARM_LANE": "eng",
    "AGENTIHOOKS_SWARM_TASK": "t-probe",
    "AGENTIHOOKS_LEDGER_AGENT_TOKEN": "made up",
}


def carries_none() -> bool:
    """Whether the scheduler an engineer's launch starts gets exactly the settings that are no agent's."""
    from scripts.scheduler import service

    spawn = Mock()
    with (
        tempfile.TemporaryDirectory() as folder,
        patch.dict("os.environ", {"AGENTIHOOKS_OWNED_REGISTRY_HOME": folder}),
        patch.object(service, "runtime_dir", return_value=Path(folder)),
        patch.object(service, "installed", return_value=True),
        patch.object(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL)),
    ):
        return service.ensure_running({**KEPT, **AGENT}) and spawn.call_args.kwargs["env"] == KEPT
