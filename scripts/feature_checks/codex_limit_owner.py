"""Live check that a Codex install and its removal keep a start file limit the operator set and handle only their own,
played by the installed adapter in a new process and new homes."""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
LIMIT = "project_doc_max_bytes"
LEAST, HIS = 65_536, 20_000
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import codex_limit_owner

sys.exit(not codex_limit_owner.played(Path(sys.argv[1])))
"""
Step = Callable[[Path], None]


def _install(home: Path) -> None:
    adapter = _adapter(home)
    adapter.write_instructions("\n".join(adapter.markers), [])


def _remove(home: Path) -> None:
    _adapter(home).teardown()


def _forget(home: Path) -> None:
    """Leave the home of an install that kept no record of the limit."""
    adapter = _adapter(home)
    adapter._managed_sidecar(home).unlink(missing_ok=True)


def _set(value: int) -> Step:
    def by_hand(home: Path) -> None:
        (home / "config.toml").write_text(f"{LIMIT} = {value}\n")

    return by_hand


def _adapter(home: Path) -> Any:
    from scripts.targets.codex_target import CodexAdapter

    class Probe(CodexAdapter):
        def home(self) -> Path:
            return home

    return Probe()


def played(folder: Path) -> bool:
    """Whether his limit stays through installs and a removal, and an install sets and removes its own, each time in a
    new home under ``folder``."""

    def left(*steps: Step) -> int | None:
        home = Path(mkdtemp(dir=folder))
        for step in steps:
            step(home)
        return _adapter(home)._load_toml(home / "config.toml").get(LIMIT)

    return (
        left(_install) == LEAST
        and left(_install, _install, _remove) is None
        and left(_install, _forget, _install, _remove) is None
        and left(_install, _set(HIS), _install, _remove) == HIS
        and all(
            left(_set(value), _install, _install) == value == left(_set(value), _install, _install, _remove)
            for value in (HIS, LEAST)
        )
    )


def kept() -> bool:
    """Whether all of it holds in a new process that knows only an empty home."""
    with TemporaryDirectory() as folder:
        done = subprocess.run(
            [sys.executable, "-c", PLAY, folder],
            cwd=ROOT,
            env={"HOME": folder, "PATH": os.defpath},
            capture_output=True,
            timeout=SECONDS,
        )
    return done.returncode == 0
