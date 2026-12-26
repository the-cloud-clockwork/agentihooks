"""Live check that the bundle's codex dependency refuses an older codex and one that hides a newer complete copy."""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

DEPENDENCY = "codex-linux-sandbox-runtime"
PROGRAMS = ("codex", "codex-code-mode-host", "bwrap")
OLDER, NEWER = "0.0.1", "999.0.0"


def _planted(root: Path, version: str) -> str:
    """A folder with the three programs of a codex that names version and whose sandbox runs."""
    folder = root / version
    folder.mkdir()
    for name in PROGRAMS:
        program = folder / name
        program.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "codex-cli {version}"\nexit 0\n')
        program.chmod(0o755)
    return str(folder)


def _answers(check: tuple[str, ...], code: int, *folders: str) -> bool:
    """Whether the check ends with code and no error text when these folders are its whole PATH."""
    from scripts import deps_preflight

    try:
        done = subprocess.run(
            (sys.executable, *check[1:]),
            env={"PATH": ":".join(folders)},
            capture_output=True,
            text=True,
            timeout=deps_preflight.CHECK_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == code and not done.stderr


def refused() -> bool:
    """Whether the declared check refuses both faults and passes the release its install pins."""
    from scripts import deps_preflight

    found = next((dep for dep in deps_preflight.declared() if dep.id == DEPENDENCY), None)
    pin = re.search(r"^version='([\d.]+)'$", found.install[-1], re.MULTILINE) if found else None
    if found is None or pin is None:
        return False
    with tempfile.TemporaryDirectory() as folder:
        older, pinned, newer = (_planted(Path(folder), version) for version in (OLDER, pin[1], NEWER))
        faults = ((older,), (older, pinned), (pinned, newer))
        return all(_answers(found.check, 1, *path) for path in faults) and _answers(found.check, 0, pinned, older)
