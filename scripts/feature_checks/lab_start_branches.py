"""Live check that the installed CI lab keeps the grade of a live branch at its start and ends that of a gone one, asked
of its scheduler over records in memory and a git repository in a folder of its own."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch


def _repository(folder: Path) -> tuple[str, str]:
    def git(*args: str) -> str:
        identity = ["-c", "user.name=check", "-c", "user.email=check@example.com"]
        argv = ["git", "-C", str(folder), *identity, *args]
        return subprocess.run(argv, capture_output=True, text=True, check=True, timeout=30).stdout.strip()

    git("init", "-q", "-b", "live")
    git("commit", "-q", "--allow-empty", "-m", "live")
    return f"file://{folder}", git("rev-parse", "HEAD")


def kept() -> bool:
    from scripts.ci_lab import scheduler, stale_heads
    from scripts.ci_lab.units import Priority
    from scripts.swarm import fresh_proof

    proof, gone = cast(Any, fresh_proof), "b" * 40
    client = proof._lab_client(proof._LabRecords())
    with TemporaryDirectory() as folder:
        repo, live = _repository(Path(folder))
        engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
        for run, head in (("live", live), ("gone", gone)):
            tier = int(Priority.PULL_REQUEST)
            client.sadd(scheduler.LIVE, run)
            engine.save(scheduler.State(run, repo, head, "", tier, head, "", "", scheduler.Flags(), {}, []))
        expander = scheduler.MirrorExpander(Path(folder), Path(folder), *cast(Any, (None, None, None)))
        wanted = stale_heads.OpenHeads(cast(Any, str), expander.branches)
        engine.ports = cast(Any, SimpleNamespace(wanted=wanted))
        sweep = cast(Any, engine)._old
        sweep.begin(lambda: client.smembers(scheduler.LIVE))
        with patch.object(stale_heads, "_settled", return_value=frozenset()):
            sweep.part()
    return client.smembers(scheduler.LIVE) == {"live"} and engine.grade("gone") is None
