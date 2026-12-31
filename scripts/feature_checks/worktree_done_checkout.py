"""Live check that ending a worktree leaves the checkout the installed code runs from where it is while the hourly sweep
looks after it, and still brings any other checkout to dev. The answers come from the installed command over a scheduler
held in memory, the end of the worktree from the installed script, and the repositories are stand ins."""

import os
import subprocess
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[2] / "profiles/package/skills/worktree/scripts/wt.sh"
GIT = ("git", "-c", "user.name=probe", "-c", "user.email=probe@localhost", "-c", "commit.gpgsign=false")


def _run(command: list[str], environ: dict[str, str]) -> str:
    done = subprocess.run(command, check=True, capture_output=True, text=True, timeout=60, env=environ)
    return done.stdout.strip()


def _answer(repo: Path) -> str:
    from scripts import deps_preflight

    said = StringIO()
    with redirect_stdout(said):
        deps_preflight.main(["swept", str(repo)])
    return said.getvalue().strip()


def _moved(answer: str) -> bool:
    """Whether the primary checkout moved when a worktree ended on a machine whose command gives this answer."""
    with TemporaryDirectory() as folder:
        origin, primary, tools = Path(folder, "origin"), Path(folder, "primary"), Path(folder, "tools")
        tools.mkdir()
        command = tools / "agentihooks"
        command.write_text(f'#!/usr/bin/env bash\n[[ "$1 $2" != "deps swept" ]] || echo "{answer}"\n')
        command.chmod(0o755)
        environ = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "WT_"))} | {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "WORKTREE_ROOT": str(Path(folder, "worktrees")),
            "WT_MIN_FREE_GB": "0",
            "AGENTIHOOKS_LAB_REMOTE": "",
        }
        commit = [*GIT, "-c", f"core.hooksPath={folder}", "-C", str(origin), "commit", "-q", "--allow-empty", "-m", "x"]
        head = ["git", "-C", str(primary), "rev-parse", "HEAD"]
        _run(["git", "init", "-q", "-b", "dev", str(origin)], environ)
        _run(commit, environ)
        _run(["git", "clone", "-q", str(origin), str(primary)], environ)
        before = _run(head, environ)
        tree = _run(["bash", str(SCRIPT), "tmp", "probe", "--repo", str(primary)], environ)
        _run(commit, environ)
        _run(["bash", str(SCRIPT), "done", tree], environ)
        if Path(tree).exists():
            raise RuntimeError("the worktree is still there")
        return _run(head, environ) != before


def stays() -> bool:
    from hooks.lifecycle import reinstall
    from scripts import tool_deps
    from scripts.events.config import BusConfig
    from scripts.events.memory import MemoryBus
    from scripts.scheduler.core import Scheduler

    scheduler = Scheduler(MemoryBus(BusConfig(backend="memory"), lambda: 0).state("probe"), namespace="probe")
    with (
        mock.patch.object(reinstall, "_scheduler", return_value=scheduler),
        mock.patch("scripts.scheduler.service.ensure_running"),
    ):
        reinstall.install_timer("python", str(tool_deps.SOURCE))
        installed, other = _answer(tool_deps.SOURCE), _answer(tool_deps.SOURCE.parent)
    return not _moved(installed) and _moved(other)
