import subprocess
from typing import Any
from unittest.mock import patch

from scripts import github_app_cli
from scripts.swarm import github_reads


def disabled() -> bool:
    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, options.get("env", {}).get("GH_TELEMETRY", ""))

    with patch.object(github_app_cli, "signed", return_value=None):
        result = github_reads.rest("fresh-check", ["version"], run, env={"GH_TELEMETRY": "enabled"})
    return result.stdout == "disabled"


check = disabled
