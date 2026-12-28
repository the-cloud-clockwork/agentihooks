import os
import time

import pytest


@pytest.mark.feature("ci-pytest-timeout-parity")
@pytest.mark.skipif(os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch", reason="GitHub timeout proof")
def test_standing() -> None:
    time.sleep(3600)
