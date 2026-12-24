"""Runs the hub memory replay on its own scratch ledger and reports what it printed."""

import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("hub_memory_replay.py")
LIMIT = Path("/sys/fs/cgroup/memory.max")
KEPT = ("PATH", "LANG", "LC_ALL")
GROUPS = ("requests", "copies", "source", "reload", "probe", "probe_moved", "probe_gate")


@pytest.mark.parametrize("group", GROUPS)
def test_the_replay_measures_single_hub_operations(tmp_path: Path, group: str) -> None:
    env = {name: os.environ[name] for name in KEPT if name in os.environ}
    env |= {
        "HOME": str(tmp_path),
        "LEDGER_DIR": str(tmp_path / "ledgers"),
        "AGENTIHOOKS_HOME": str(tmp_path / "home"),
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "MALLOC_ARENA_MAX": "2",
        "MALLOC_TRIM_THRESHOLD_": "131072",
        "MALLOC_MMAP_THRESHOLD_": "131072",
    }
    lines = [f"memory limit {LIMIT.read_text().strip() if LIMIT.exists() else 'unknown'}"]
    for command in (["build", "1"], ["measure", group]):
        done = subprocess.run([sys.executable, str(SCRIPT), *command], env=env, capture_output=True, text=True)
        lines += [*done.stdout.splitlines(), *(done.stderr.splitlines()[-25:] if done.returncode else [])]
        report = "\n".join(lines)
        if folder := os.environ.get("PROOF_REPORT_DIR"):
            Path(folder).mkdir(parents=True, exist_ok=True)
            (Path(folder) / f"hub-memory-{group}.txt").write_text(report)
        assert done.returncode == 0, report
    warnings.warn(f"\n{report}", stacklevel=1)
