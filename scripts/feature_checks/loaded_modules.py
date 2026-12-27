"""Stand ins among the loaded modules for the time of one check."""

import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch


@contextmanager
def lent(stand_ins: Mapping[str, Any]) -> Generator[None]:
    with patch.dict(sys.modules, stand_ins):
        yield
