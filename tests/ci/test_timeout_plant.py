import time

import pytest


@pytest.mark.feature("ci-pytest-timeout-parity")
@pytest.mark.flaky(reruns=2)
def test_standing() -> None:
    time.sleep(3600)
