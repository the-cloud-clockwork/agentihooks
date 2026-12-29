import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
CODE = "import sys; sys.modules['nats'] = None; import scripts.swarm.cli"


@pytest.mark.feature("swarm-health-no-nats")
def test_the_swarm_commands_load_without_nats_installed() -> None:
    result = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
