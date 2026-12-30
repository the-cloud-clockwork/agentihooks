from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture
def socket_home() -> Iterator[Path]:
    with TemporaryDirectory() as folder:
        yield Path(folder)
