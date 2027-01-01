"""Live check that a Codex install moves its own end of turn notice to a Python that exists and leaves the operator's
notice alone, played by the installed adapter in a new process and new homes."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
SHIM = ["-m", "hooks.targets.notify_shim"]
DEAD = ["/removed/.venv/bin/python", *SHIM]
HIS = (["/usr/bin/his-notice", "turn-ended"], ["/usr/bin/his-notice", "--then", " ".join(DEAD)], ["his-notice", *DEAD])
PLAY = """
import sys
from pathlib import Path
from scripts.feature_checks import codex_notify_python

sys.exit(not codex_notify_python.played(Path(sys.argv[1])))
"""


def _adapter(home: Path) -> Any:
    from scripts.targets.codex_target import CodexAdapter

    class Probe(CodexAdapter):
        def home(self) -> Path:
            return home

    return Probe()


def played(folder: Path) -> bool:
    """Whether an install over a notice of an older install names a Python that runs, and his own notice stays, each
    time in a new home under ``folder``."""

    def left(before: list[str]) -> list[str]:
        adapter = _adapter(Path(mkdtemp(dir=folder)))
        config = adapter.home() / "config.toml"
        adapter._dump_toml(config, {"notify": before})
        adapter.write_settings({})
        return list(adapter._load_toml(config)["notify"])

    python, *rest = left(DEAD)
    return os.access(python, os.X_OK) and rest == SHIM and all(left(his) == his for his in HIS)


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
