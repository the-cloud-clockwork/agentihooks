"""Live check that the installed hive install writes both shared services from a main checkout and leaves them as they
are from a linked git worktree. The checkouts, the unit folder and systemctl are stand ins."""

import importlib
import subprocess
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch


def left_alone() -> bool:
    from scripts.hive import daemon
    from scripts.swarm import timer

    installer: Any = importlib.import_module("scripts.targets._common")._install_module()
    calls = list[list[str]]()

    def run(argv: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    with TemporaryDirectory() as folder:
        main, worktree, units = Path(folder, "main"), Path(folder, "worktree"), Path(folder, "units")
        (main / ".git").mkdir(parents=True)
        worktree.mkdir()
        units.mkdir()
        (worktree / ".git").write_text(f"gitdir: {main}/.git/worktrees/worktree\n")

        def installed(checkout: Path) -> tuple[bool, dict[str, str]]:
            with patch.object(installer, "AGENTIHOOKS_ROOT", checkout), redirect_stderr(StringIO()):
                answer = daemon.install(str(checkout / "agentihooks"), units, run)
            return answer, {path.name: path.read_text() for path in units.iterdir()}

        with patch.object(timer, "UNIT_DIR", units):
            answer, written = installed(main)
            if not answer or len(written) != 2 or not all(str(main) in text for text in written.values()):
                return False
            calls.clear()
            return installed(worktree) == (False, written) and not calls
