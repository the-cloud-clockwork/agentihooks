"""Stand ins among the loaded modules for the time of one check."""

import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch


def _came_with(name: str, module: Any, own: str, key: str, value: Any) -> bool:
    """Whether a package holds under this key the module itself, or what that module defined under the same name."""
    if value is module:
        return key == own
    return getattr(value, "__module__", None) == name and getattr(module, key, None) is value


@contextmanager
def lent(stand_ins: Mapping[str, Any]) -> Generator[None]:
    """Load these stand ins, and at the end drop them with every module first loaded meanwhile, from its package too: a
    package that still names a dropped module, or a class or function it kept from one, hands the next check another
    copy than an import by name does."""
    before = sys.modules.copy()
    with patch.dict(sys.modules, stand_ins):
        try:
            yield
        finally:
            for name in sys.modules.keys() - before.keys():
                package, _, own = name.rpartition(".")
                kept, dropped = vars(sys.modules.get(package, object)), sys.modules[name]
                gone = [key for key, value in list(kept.items()) if _came_with(name, dropped, own, key, value)]
                for key in gone:
                    delattr(sys.modules[package], key)
