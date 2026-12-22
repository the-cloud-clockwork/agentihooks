import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen

from hooks.compat import real_home
from scripts.lifecycle import html_pages

UNIT = "agentihooks-html-pages.service"


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def install(python: str, root: str, *, home: Path | None = None) -> str:
    if sys.platform != "linux":
        return "[--] HTML pages need a persistent host service on this platform; files remain saved"
    directory = (home or Path.home()) / ".config/systemd/user"
    directory.mkdir(parents=True, exist_ok=True)
    text = (
        "[Unit]\nDescription=AgentiHooks permanent HTML pages\n\n[Service]\nType=simple\n"
        f"WorkingDirectory={_quoted(root)}\nExecStart={_quoted(python)} -m scripts.lifecycle.html_server --port {html_pages.PORT}\n"
        f"Environment={_quoted('AGENTIHOOKS_HTML_HOME=' + str(html_pages.root()))}\n"
        "Restart=on-failure\nRestartSec=2\n\n[Install]\nWantedBy=default.target\n"
    )
    unit = directory / UNIT
    changed = not unit.exists() or unit.read_text() != text
    if changed:
        unit.write_text(text)
    if home is None and Path.home().resolve() != real_home().resolve():
        return "[--] HTML page boot service written in isolated home; not started"
    commands = [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", UNIT]]
    if changed:
        commands.append(["systemctl", "--user", "try-restart", UNIT])
    for command in commands:
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            return f"[--] HTML page boot service unavailable: {type(error).__name__}; pages remain saved"
        if result.returncode:
            return "[--] HTML page boot service could not start; run systemctl --user status " + UNIT
    return f"[OK] Permanent HTML pages enabled at {html_pages.ADDRESS}"


def ensure_running() -> None:
    result = subprocess.run(["systemctl", "--user", "start", UNIT], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError("The permanent HTML page service is not available; run agentihooks init")
    deadline = time.monotonic() + 5
    while True:
        try:
            with urlopen(html_pages.ADDRESS + "/health", timeout=1) as response:
                if response.read(64) != b"agentihooks-html-pages":
                    raise RuntimeError("Port 8767 belongs to another service; the page address cannot change")
                return
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError("The permanent HTML page service did not answer on port 8767") from None
            time.sleep(0.1)
