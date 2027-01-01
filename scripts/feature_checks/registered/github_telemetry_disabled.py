from unittest.mock import patch

from scripts import github_app_cli
from scripts.swarm import github_reads
from scripts.tick.adapters import github


def check() -> bool:
    expected = github.command(["version"])
    with patch.object(github_app_cli, "signed", return_value=None):
        command, options = github_reads._signed(expected, {"env": {"GH_TELEMETRY": "enabled"}})
    return command == expected and options.get("env", {}).get("GH_TELEMETRY") == "disabled"
