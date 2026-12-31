import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from hooks.environment import windows_drive
from scripts import init_agent
from scripts.swarm import naming


def holds() -> bool:
    if sys.platform != "linux":
        return True
    with TemporaryDirectory() as folder:
        root = Path(folder)
        output = root / "agent-path.json"
        drive = "/".join(("", "mnt", "c", "Windows"))
        dirty = f"/usr/bin:{drive}:/bin"
        environ = {
            "HOME": folder,
            "XDG_RUNTIME_DIR": folder,
            "SHELL": "/bin/true",
            "PATH": dirty,
            "WSL_INTEROP": "synthetic",
            "WSLENV": "PATH/p",
        }
        launched = init_agent._launch_environ(environ, naming.build("engineer", "999999", 1), False)
        code = (
            "import json,os,pathlib; "
            f"pathlib.Path({str(output)!r}).write_text(json.dumps({{"
            "'path':os.environ.get('PATH',''), 'interop':'WSL_INTEROP' in os.environ, 'forward':'WSLENV' in os.environ}))"
        )
        with patch.object(init_agent, "_agent_command", return_value=([sys.executable, "-c", code], "")):
            launcher, _ = init_agent._write_launcher(root, naming.build("engineer", "999999", 1), "", [], launched)
        done = subprocess.run(["/bin/bash", str(launcher)], env=environ, capture_output=True, timeout=15)
        if done.returncode or not output.is_file():
            return False
        result = json.loads(output.read_text())
        return (
            result == {"path": "/usr/bin:/bin", "interop": False, "forward": False}
            and all(not windows_drive(part) for part in result["path"].split(":"))
            and launched.get("PATH") == "/usr/bin:/bin"
        )


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
