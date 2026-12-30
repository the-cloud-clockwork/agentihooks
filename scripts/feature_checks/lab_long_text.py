from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import loaded_modules


def kept() -> bool:
    with TemporaryDirectory() as folder, loaded_modules.lent(loaded_modules.absent()):
        run_tests = import_module("scripts.ci_lab.run_tests")
        tree = Path(folder)
        (tree / "real.txt").write_text("real")
        opened = {"hidden" * 1000, "word " * 1000, "real.txt"}
        return run_tests.outside(opened, (), tree, {"tests": {}}) == ("real.txt",)
