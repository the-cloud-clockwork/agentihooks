import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
CODE = (
    "import sys; sys.modules['nats'] = None; import scripts.init_agent; import scripts.quick.cli; "
    "from scripts.scheduler import service; service.service_environ({})"
)


@pytest.mark.feature("quick-launch-without-nats")
def test_seat_launch_reads_scheduler_environment_without_nats_installed() -> None:
    result = subprocess.run([sys.executable, "-c", CODE], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
