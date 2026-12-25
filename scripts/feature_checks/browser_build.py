"""Live check that the Chromium build of the browser server is judged and installed in the environment that starts it."""

import os
import shlex
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

INSTALLS = "installs"
NAMES = """
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

BUILD = Path({build!r})


def sync_playwright():
    return nullcontext(SimpleNamespace(chromium=SimpleNamespace(executable_path=str(BUILD))))
"""
INSTALLER = """
import os, sys
from pathlib import Path

from playwright.sync_api import BUILD

with Path({log!r}).open("a") as log:
    print(*sys.argv[1:], os.environ.get("PLAYWRIGHT_SKIP_BROWSER_GC"), file=log)
BUILD.parent.mkdir(parents=True, exist_ok=True)
BUILD.touch()
"""


def stand_in(python: Path, build: Path | None) -> Path:
    """A Python whose only package is a playwright that names this build and installs it, or that has no package."""
    packages = python.with_name("packages")
    packages.mkdir(parents=True)
    if build is not None:
        (packages / "playwright").mkdir()
        (packages / "playwright" / "__init__.py").touch()
        (packages / "playwright" / "sync_api.py").write_text(NAMES.format(build=str(build)))
        log = str(python.with_name(INSTALLS))
        (packages / "playwright" / "__main__.py").write_text(INSTALLER.format(log=log))
    python.write_text(
        f'#!/bin/sh\nPYTHONPATH={shlex.quote(str(packages))} exec {shlex.quote(sys.executable)} -S "$@"\n'
    )
    python.chmod(0o755)
    return python


def judged() -> bool:
    """Whether a build only the server's environment lacks is seen, installed there alone and then found."""
    from scripts import tool_deps
    from scripts.profiles import browser

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        present = root / "present"
        present.touch()
        command = stand_in(root / "command" / "python", root / "missing")
        system = stand_in(root / "system" / "python3", present)
        path = f"{system.parent}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
        with patch.object(tool_deps, "command_python", return_value=command), patch.dict(os.environ, PATH=path):
            before = browser.missing_builds()
            browser.install_missing_builds()
            after = browser.missing_builds()
        return before == [str(command)] and after == [] and not system.with_name(INSTALLS).exists()
