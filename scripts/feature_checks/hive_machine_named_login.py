"""Live check that the saved machine of a hive carries the host name of the ssh settings instead of its address."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

LABEL = "hive-jr63"
SETTINGS = "Host lab-box\n  HostName 203.0.113.9\n  IdentityFile ~/.ssh/lab\n"


def renewed() -> bool:
    """Whether an entry with the address of a named host is renewed under the name, and one with a port is kept."""
    from scripts.hive import machine

    def saved_as(target: str, config: Path) -> list[str]:
        added: list[str] = []

        def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            if argv[:3] == ["herdr", "machine", "add"]:
                added.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, json.dumps([]), "")

        machine.renew({"id": "a", "label": LABEL, "target": target}, config, run)
        return added

    with TemporaryDirectory() as folder:
        config = Path(folder, "config")
        config.write_text(SETTINGS)
        return (
            saved_as("ssh://robot@203.0.113.9", config) == ["ssh://robot@lab-box"]
            and saved_as("ssh://robot@203.0.113.9:2222", config) == []
        )
