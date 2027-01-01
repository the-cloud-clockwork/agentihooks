"""Live check that a package first loaded inside a stand in keeps the names of its modules for whoever still holds it,
while a package loaded before drops them. The packages are made up."""

import sys
from types import ModuleType
from unittest.mock import patch

from scripts.feature_checks import loaded_modules

EARLIER, FRESH = "probe_earlier_package", "probe_fresh_package"


def whole() -> bool:
    earlier, fresh = ModuleType(EARLIER), ModuleType(FRESH)
    with patch.dict(sys.modules, {EARLIER: earlier}):
        with loaded_modules.lent({}):
            sys.modules[FRESH] = fresh
            for package in (earlier, fresh):
                part = ModuleType(f"{package.__name__}.part")
                sys.modules[part.__name__] = part
                vars(package)["part"] = part
        return "part" in vars(fresh) and "part" not in vars(earlier) and FRESH not in sys.modules
