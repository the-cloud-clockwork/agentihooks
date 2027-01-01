"""Throwaway diagnosis, never landed: the three statistics reds of the lab, run through its own runner."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_lab import run_mutation
from scripts.ci_lab.executors import OPTIONS, WHITELIST
from scripts.ci_lab.run_static import tool_path
from scripts.ci_mutation.selection import LIGHT_BOOTSTRAP

ROOT = Path(__file__).resolve().parents[2]
CHECK = "scripts/feature_checks/timed_out_test_ending.py"


@pytest.mark.timeout(600)
@pytest.mark.parametrize("bootstrap", [False, True])
@pytest.mark.parametrize(
    "name",
    [
        "tests/test_ci_mutation_resident.py",
        "tests/feature_checks/test_timed_out_test_ending.py",
        "tests/test_timeout_process_cleanup.py",
    ],
)
def test_diagnosis(tmp_path: Path, name: str, bootstrap: bool) -> None:
    tree = tmp_path / "tree"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(ROOT), str(tree)], check=True)
    lines = set(range(1, len((tree / CHECK).read_text().splitlines()) + 1))
    written = run_mutation.trampoline(tree, CHECK, lines)
    if bootstrap:
        text = (tree / CHECK).read_text()
        end = text.index('"""', 3) + 4
        (tree / CHECK).write_text(text[:end] + LIGHT_BOOTSTRAP + text[end:])
    base = tmp_path / "b"
    request = {
        "kind": "stats",
        "key": "diag",
        "options": [*OPTIONS, f"--basetemp={base}"],
        "root": str(tree),
        "tree": str(tree),
        "cache": str(tmp_path / "cache"),
        "members": [name],
    }
    (tmp_path / "request.json").write_text(json.dumps(request))
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **WHITELIST,
        "PATH": tool_path(Path(sys.prefix), WHITELIST),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "CI": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    ran = subprocess.run(
        [sys.executable, "-m", "scripts.ci_lab.run_mutation", str(tmp_path / "request.json"), str(tmp_path / "out")],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        start_new_session=True,
    )
    logs = "".join(f"\n##LOG {log}\n{log.read_text()[-6000:]}" for log in base.rglob("run.log"))
    pytest.fail(f"CODE {ran.returncode} mutants {len(written)}\n{ran.stdout[-5000:]}\n{ran.stderr[-3000:]}{logs}")
