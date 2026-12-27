"""Stand ins among the loaded modules for the time of one check."""

import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch


@contextmanager
def lent(stand_ins: Mapping[str, Any]) -> Generator[None]:
    """Load these stand ins, and at the end drop them with every module first loaded meanwhile, from its package too: a
    package that still names a dropped module hands the next check another copy than an import by name does."""
    before = sys.modules.copy()
    with patch.dict(sys.modules, stand_ins):
        try:
            yield
        finally:
            for name in sys.modules.keys() - before.keys():
                package, _, own = name.rpartition(".")
                if vars(sys.modules.get(package, object)).get(own) is sys.modules[name]:
                    delattr(sys.modules[package], own)
