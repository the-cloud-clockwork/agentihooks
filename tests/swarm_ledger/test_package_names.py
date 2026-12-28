import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
TREE = """import importlib, sys
sys.path[:0] = [{alias!r}]
importlib.import_module("package_names").install()
sys.path[:1] = [{folder!r}, {root!r}]
core, server, new = map(importlib.import_module, ("ledger_core", "ledger_server", "new_ledger"))
"""


def _tree(root: Path) -> Path:
    folder = root / "scripts/swarm_ledger"
    folder.mkdir(parents=True)
    for package in (folder.parent, folder):
        (package / "__init__.py").touch()
    (folder / "ledger_core.py").write_text("def now_ms():\n    return 'real'\n")
    for name in ("ledger_server", "new_ledger"):
        (folder / f"{name}.py").write_text("from scripts.swarm_ledger import ledger_core as core\n")
    return root


def _run(folder: Path, root: Path, check: str) -> subprocess.CompletedProcess[str]:
    code = TREE.format(alias=str(HERE), folder=str(folder / "scripts/swarm_ledger"), root=str(root))
    return subprocess.run([sys.executable, "-I", "-c", code + check], capture_output=True, text=True, timeout=60)


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_a_clock_frozen_on_the_bare_core_is_the_clock_the_package_reads(tmp_path: Path) -> None:
    root = _tree(tmp_path / "head")
    check = (
        "core.now_ms = lambda: 'frozen'\n"
        "assert server is importlib.import_module('scripts.swarm_ledger.ledger_server')\n"
        "print(server.core.now_ms(), new.core.now_ms(), server.__file__)\n"
    )
    done = _run(root, root, check)
    assert done.stderr == ""
    assert done.stdout == f"frozen frozen {root / 'scripts/swarm_ledger/ledger_server.py'}\n"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_a_package_of_another_tree_is_refused(tmp_path: Path) -> None:
    done = _run(_tree(tmp_path / "fault"), _tree(tmp_path / "head"), "")
    assert done.returncode == 1
    assert "ImportError: ledger_core of the replayed tree is not the loaded" in done.stderr
