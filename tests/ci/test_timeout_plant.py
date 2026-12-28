import time

import pytest


@pytest.mark.feature("ci-pytest-timeout-parity")
def test_standing() -> None:
    time.sleep(3600)
