import subprocess
from pathlib import Path

import pytest


@pytest.mark.feature("vm-release-raises-antoncore-version")
def test_a_release_raises_the_automation_vm_version_through_an_antoncore_dev_pull_request() -> None:
    result = subprocess.run(
        ["node", "--test", str(Path(__file__).with_name("vm_release.cjs"))],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
