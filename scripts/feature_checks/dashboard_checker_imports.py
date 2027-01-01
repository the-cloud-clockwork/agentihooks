"""Live check that the small environment the gate builds for the dashboard column checker holds all that the metrics
tables import, the bash parser included. The packages are read from the line that installs them and every other one is
hidden in a new process; nothing is installed and nothing is asked of the network."""

import re
import subprocess
import sys
from collections.abc import Iterable
from importlib import import_module, metadata
from typing import Any

from scripts.feature_checks import shipped_file

WORKFLOW, LOCK = ".github/workflows/test.yml", ".github/ci-tools/parser.lock"
INSTALL = '"$RUNNER_TEMP/columns/bin/python" -m pip install'
PARSER = "tree-sitter"
IMPORTED = ("scripts.swarm.metrics", "scripts.gates.identity")
OURS = {"hooks", "scripts", "profiles"}
MUTATION_ENGINE = "mutmut"
SECONDS = 50


def holds() -> bool:
    """Whether both modules import with the packages of the install line, whose parser pins the lock holds too."""
    (line,) = [line for line in shipped_file.kept(WORKFLOW).splitlines() if INSTALL in line]
    pins = [word.rstrip(";") for word in line.split() if "==" in word]
    locked = shipped_file.kept(LOCK).splitlines()
    if not {pin for pin in pins if pin.startswith(PARSER)}.issubset(locked):
        return False
    command = [sys.executable, "-m", "scripts.feature_checks.dashboard_checker_imports"]
    names = [pin.partition("==")[0] for pin in pins]
    done = subprocess.run([*command, *names], cwd=shipped_file.ROOT, capture_output=True, timeout=SECONDS)
    return done.returncode == 0


def _plain(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _with_needed(names: Iterable[str]) -> set[str]:
    """These packages and all that an install of them brings along."""
    found, pending = set[str](), [_plain(name) for name in names]
    while pending:
        if (name := pending.pop()) in found:
            continue
        found.add(name)
        try:
            needed = metadata.requires(name) or []
        except metadata.PackageNotFoundError:
            continue
        pending += [_plain(re.split(r"[^\w.-]", one)[0]) for one in needed if "extra ==" not in one]
    return found


def _import_with(names: list[str]) -> None:
    """Import the modules in a process that finds no package but these, and the one a mutated copy of them loads."""
    given = _with_needed([*names, MUTATION_ENGINE])
    found = metadata.packages_distributions().items()
    hidden: dict[str, Any] = {
        module: None for module, packages in found if module not in OURS and given.isdisjoint(map(_plain, packages))
    }
    sys.modules.update(hidden)
    for module in IMPORTED:
        import_module(module)


if __name__ == "__main__":
    _import_with(sys.argv[1:])
