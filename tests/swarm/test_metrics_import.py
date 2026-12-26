import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("metrics-load-without-tomlkit")
def test_the_metrics_tables_load_without_tomlkit() -> None:
    """The dashboard check of antoncore reads the tables with only the packages the metrics need."""
    done = subprocess.run(
        [sys.executable, "-c", "import sys; sys.modules['tomlkit'] = None; import scripts.swarm.metrics"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
