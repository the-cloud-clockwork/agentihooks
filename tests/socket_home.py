from pathlib import Path

import pytest


@pytest.fixture
def socket_home(tmp_path: Path) -> Path:
    home = tmp_path / "lab-attempt"
    home.mkdir()
    return home
