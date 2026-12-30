"""A replay released before the ledger loaded through its package patches modules it imports by their bare names."""

import importlib
import sys
from collections.abc import Sequence
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec, PathFinder
from pathlib import Path
from types import ModuleType

PACKAGE = "scripts.swarm_ledger"
NAMES = frozenset({"ledger_core", "ledger_server", "new_ledger"})


class PackageNames(MetaPathFinder, Loader):
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        found = PathFinder.find_spec(fullname, path) if fullname in NAMES else None
        return found and ModuleSpec(fullname, self, origin=found.origin)

    def exec_module(self, module: ModuleType) -> None:
        name = module.__name__
        spec = module.__spec__
        package = importlib.import_module(f"{PACKAGE}.{name}")
        if spec is None or not spec.origin or Path(spec.origin).resolve() != Path(str(package.__file__)).resolve():
            raise ImportError(f"{name} of the replayed tree is not the loaded {package.__file__}", name=name)
        sys.modules[name] = package


def install() -> None:
    sys.meta_path.insert(0, PackageNames())
