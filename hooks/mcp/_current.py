"""Whether the running MCP server still matches the disk: the code it loaded, its packages, its settings, its launch.

Every session of the machine shares the server, so a restart cuts each call in flight. `agentihooks init` asks this
before it restarts one.
"""

import hashlib
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts import mcp_daemon

if TYPE_CHECKING:
    from fastmcp import FastMCP
    from starlette.requests import Request
    from starlette.responses import JSONResponse

STARTED = time.time()
PROJECT = ("hooks", "scripts")


def _packages() -> set[str]:
    """Each installed name and version, less our own, which an editable install renames with every commit.

    The folder names carry both; reading the metadata of every package would hold the start.
    """
    found = {path.stem for folder in sys.path for path in Path(folder).glob("*.dist-info")}
    return {name for name in found if name.partition("-")[0] != "agentihooks"}


def _settings() -> dict[str, str]:
    """A digest of each file the server takes settings from, since init rewrites some with the same content."""
    files = [*mcp_daemon.state_dir().glob("*.env"), mcp_daemon.unit_path()]
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files if path.is_file()}


def _rewritten(file: str) -> bool:
    """A copy that keeps the date of its source still changes the inode, so both times count. One later than now does
    not, or a file dated in the future would restart the server at every call."""
    try:
        found = Path(file).stat()
    except OSError:
        return True
    now = time.time()
    return any(STARTED < changed <= now for changed in (found.st_mtime, found.st_ctime))


def changed_modules() -> list[str]:
    """The project modules this process loaded whose files were written or removed since."""
    loaded = [
        (name, module.__file__)
        for name, module in list(sys.modules.items())
        if name.partition(".")[0] in PROJECT and getattr(module, "__file__", None)
    ]
    return sorted(name for name, file in loaded if file and _rewritten(file))


def watch(transport: str) -> Callable[[], dict[str, Any]]:
    """A report of how the server was launched and which loaded modules, packages or settings changed since."""
    packages, settings = _packages(), _settings()

    def report() -> dict[str, Any]:
        changed = changed_modules()
        changed += ["packages"] if _packages() != packages else []
        changed += ["settings"] if _settings() != settings else []
        return {"python": sys.executable, "transport": transport, "root": str(Path.cwd()), "changed": changed}

    return report


def serve_state(mcp: "FastMCP[Any]", transport: str) -> None:
    """Answer the state question and the reload request beside the MCP endpoint."""
    from starlette.responses import JSONResponse

    from scripts.mcp_serving.watch import refresh

    report = watch(transport)

    async def state(_request: "Request") -> "JSONResponse":
        return JSONResponse(report())

    async def reload(_request: "Request") -> "JSONResponse":
        return JSONResponse({"changed": await refresh(mcp)})

    mcp.custom_route(mcp_daemon.STATE_PATH, methods=["GET"])(state)
    mcp.custom_route(mcp_daemon.RELOAD_PATH, methods=["POST"])(reload)
