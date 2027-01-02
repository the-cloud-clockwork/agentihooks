import importlib
import importlib.util
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from unittest.mock import patch


def rejects_predecessor(check: Callable[[], bool], module: ModuleType, repair: str) -> None:
    root = Path(__file__).resolve().parents[2]
    path = Path(str(module.__file__)).resolve().relative_to(root)
    revision = f"{repair}^:{path.as_posix()}"
    source = subprocess.run(
        ["git", "show", revision],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
        env=os.environ | {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    assert source.returncode == 0, (
        f"Missing local history for {revision}; use full_history=true for the GitHub proof: {source.stderr.strip()}"
    )
    spec = importlib.util.spec_from_file_location(module.__name__, root / path)
    assert spec is not None
    predecessor = importlib.util.module_from_spec(spec)
    parent, _, name = module.__name__.rpartition(".")
    package = importlib.import_module(parent)
    with patch.dict(sys.modules, {module.__name__: predecessor}), patch.object(package, name, predecessor):
        exec(compile(source.stdout, str(root / path), "exec"), vars(predecessor))
        assert check() is False, f"The check accepts pre-repair source {revision}"
    assert check() is True, f"The check rejects current source {path.as_posix()}"
