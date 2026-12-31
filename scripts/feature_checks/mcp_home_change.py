"""Live check that the shared tool server of the installed build tells only the listening sessions of a changed profile
home, and that the throwaway home of a render counts as no change once it is gone. It is played in a new process, by the
Python of the installed agentihooks command, over made up homes."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import tool_deps

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
KINDS = 3


def _write(root: Path, **record: object) -> Path:
    from scripts.profiles import doctrine

    index = root / doctrine.DIR / doctrine.INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(json.dumps({"docs": [], **record}))
    return root


def _note(heard: list[str], name: str, _event: object) -> None:
    heard.append(name)


async def _told(root: Path) -> tuple[list[str], bool]:
    """Which listeners heard of one changed home, and whether a throwaway home that went away counted as a change."""
    from hooks.mcp import build_server
    from scripts.mcp_serving import watch
    from scripts.profiles import doctrine
    from scripts.profiles.brain_server import THROWAWAY

    server = build_server(["doctrine"])
    bus = server._mcp_server.subscriptions  # pyright: ignore[reportPrivateUsage]
    heard: list[str] = []
    if bus is None:
        return heard, True
    homes = [_write(root / name) for name in ("changed", "still")]
    for home in homes:
        os.environ[doctrine.HOMES[0]] = str(home)
        bus.subscribe(partial(_note, heard, home.name))
        watch.LIBRARY.home(home)
    _write(homes[0], sidecar={"instructions": "Read the rules."})
    await watch.refresh(server)
    asked = _write(root / "asked", **{THROWAWAY: True})
    watch.LIBRARY.home(asked)
    shutil.rmtree(asked)
    return heard, await watch.refresh(server)


def probe(root: Path) -> bool:
    return asyncio.run(_told(root)) == (["changed"] * KINDS, False)


def read() -> bool:
    """Whether it holds in a new process that carries none of the session's settings."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [str(tool_deps.command_python() or sys.executable), "-m", "scripts.feature_checks.mcp_home_change", folder],
            cwd=ROOT,
            env={"HOME": folder, "AGENTIHOOKS_HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe(Path(sys.argv[1])) else 1)
