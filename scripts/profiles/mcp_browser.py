import shutil
import sys
from pathlib import Path

from profiles.environment import windows_drive
from scripts import dependency_environment, tool_deps

NAMED_BUILD = (
    "const {createRequire} = require('node:module'); "
    "console.log(createRequire(process.argv[1])('playwright-core').chromium.executablePath());"
)


def launcher() -> str | None:
    command = shutil.which("playwright-mcp", path=dependency_environment.environment()["PATH"])
    if not command or windows_drive(command):
        return None
    return str(Path(command).resolve())


def missing() -> bool:
    if sys.platform != "linux":
        return False
    command = launcher()
    if command is None:
        return True
    try:
        build = tool_deps.call(["node", "-e", NAMED_BUILD, command])
    except (OSError, RuntimeError):
        return True
    return not build or windows_drive(build) or not Path(build).is_file()


def install_missing() -> None:
    if not missing():
        return
    command = launcher()
    if command is None:
        raise RuntimeError("the Linux playwright-mcp dependency is not installed")
    tool_deps.call(["env", "PLAYWRIGHT_SKIP_BROWSER_GC=1", command, "install-browser", "chromium"])
