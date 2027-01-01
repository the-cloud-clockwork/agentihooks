import tempfile
from pathlib import Path

from scripts.scheduler.pane_hosts import Hosts

LOGIN = """#!/bin/sh
for last do :; done
exec env -i HOME="$HOME" PATH="$REMOTE_PATH" /bin/sh -c "$last"
"""
HELPER = """#!/bin/sh
printf '[{"pane": "found"}]\\n'
"""


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def holds() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        home = root / "user home"
        executable(root / "bin" / "ssh", LOGIN)
        executable(home / ".local" / "bin" / "agentihooks-pane-probe", HELPER)
        system = "/usr/bin:/bin"
        backend = Hosts({"HOME": str(home), "PATH": f"{root / 'bin'}:{system}", "REMOTE_PATH": system})
        backend.catalog = {"machine": {"target": "ssh://worker@automation:2222"}}
        try:
            return backend.observe("machine") == [{"pane": "found"}]
        except RuntimeError:
            return False
