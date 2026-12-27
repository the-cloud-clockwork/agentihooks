from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from scripts.feature_checks import loaded_modules


def kept() -> bool:
    missing = {} if find_spec("pytest") else {"pytest": Mock()}
    with TemporaryDirectory() as folder, loaded_modules.lent(missing):
        run_tests = import_module("scripts.ci_lab.run_tests")
        tree = Path(folder)
        (tree / "real.txt").write_text("real")
        opened = {"hidden" * 1000, "word " * 1000, "real.txt"}
        return run_tests.outside(opened, (), tree, {"tests": {}}) == ("real.txt",)
