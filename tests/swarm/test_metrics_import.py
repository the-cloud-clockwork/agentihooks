import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_without(package: str) -> subprocess.CompletedProcess[str]:
    code = f"import sys; sys.modules[{package!r}] = None; import scripts.swarm.metrics"
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)


@pytest.mark.feature("metrics-load-without-tomlkit")
def test_the_metrics_tables_load_without_tomlkit() -> None:
    """The dashboard check of antoncore reads the tables with only the packages the metrics need."""
    done = load_without("tomlkit")
    assert done.returncode == 0, done.stderr[-2000:]


@pytest.mark.feature("metrics-load-without-tomlkit")
def test_the_metrics_tables_load_without_requests() -> None:
    done = load_without("requests")
    assert done.returncode == 0, done.stderr[-2000:]
