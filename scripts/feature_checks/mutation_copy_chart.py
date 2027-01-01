"""Live check that the installed mutation runner copies the hive chart a session check reads into the tree it tests, and
names its folder to the engine, which copies that tree once more. The repository is a made up one."""

import tomllib
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks import hive_whole_names, loaded_modules

TEXT = "kind: Probe\n"


def held() -> bool:
    chart = Path(hive_whole_names.CHART)
    with TemporaryDirectory() as folder, loaded_modules.lent(loaded_modules.absent()):
        runner = import_module("scripts.ci_mutation.runner")
        root, work = Path(folder) / "root", Path(folder) / "work"
        (root / chart).parent.mkdir(parents=True)
        (root / chart).write_text(TEXT)
        (root / "pyproject.toml").write_text("[tool]\n")
        work.mkdir()
        runner.prepare_workspace(root, work, [], [])
        copied = (work / chart).is_file() and (work / chart).read_text() == TEXT
        named = tomllib.loads((work / "pyproject.toml").read_text())["tool"]["mutmut"]["also_copy"]
    return copied and f"{chart.parent}/" in named
