"""Live check that a reinstall never takes the command away: the old one answers while the new environment is built and
after a build that failed, and a stored path into a retired environment reaches the new one. uv is a stand in."""

import os
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import updater

COMMAND = ["uv", "tool", "install", "agentihooks[nats]"]


def _installs(root: Path, code: int) -> bool:
    """Whether the old command answered during a build that ends with *code* and the right one answers after it."""
    tools, binary = root / "tools", root / "bin"
    old = tools / ".agentihooks-old" / "tools" / "agentihooks" / "bin" / "agentihooks"
    old.parent.mkdir(parents=True)
    old.touch()
    binary.mkdir()
    link = binary / "agentihooks"
    link.symlink_to(old)
    long_ago = time.time() - 2 * updater.IDLE_S
    os.utime(tools / ".agentihooks-old", (long_ago, long_ago))
    held: list[bool] = []

    def run(argv: list[str], env: dict[str, str] | None = None, **_: object) -> subprocess.CompletedProcess[str]:
        if argv[1:3] == ["tool", "dir"]:
            return subprocess.CompletedProcess(argv, 0, str(binary if "--bin" in argv else tools), "")
        held.append(link.resolve() == old and old.exists())
        if argv[1:3] != ["tool", "install"] or env is None:
            return subprocess.CompletedProcess(argv, 0, "", "")
        built = Path(env["UV_TOOL_DIR"]) / "agentihooks" / "bin" / "agentihooks"
        built.parent.mkdir(parents=True)
        built.touch()
        entries = Path(env["UV_TOOL_BIN_DIR"])
        entries.mkdir()
        (entries / "agentihooks").symlink_to(built)
        return subprocess.CompletedProcess(argv, code, "", "")

    stand_in = SimpleNamespace(run=run, CompletedProcess=subprocess.CompletedProcess)
    with patch.object(updater, "subprocess", stand_in):
        done = updater.install_uv_tool(COMMAND)
    switched = link.resolve(strict=True) != old
    return done.returncode == code and all(held) and switched is (code == 0) and old.resolve() == link.resolve()


def kept() -> bool:
    with tempfile.TemporaryDirectory(prefix="install-switch-") as folder:
        root = Path(folder).resolve()
        return _installs(root / "built", 0) and _installs(root / "failed", 1)
