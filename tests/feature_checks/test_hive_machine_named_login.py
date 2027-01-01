import subprocess
import sys
from pathlib import Path

import pytest

from scripts.feature_checks import hive_machine_named_login
from scripts.hive import machine

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("hive-machine-named-login")
def test_the_registered_named_login_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['hive-machine-named-login']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("hive-machine-named-login")
@pytest.mark.parametrize("fault", ["the address is kept", "a port is dropped"])
def test_the_named_login_check_refuses_each_fault(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def kept(target: str, config: Path) -> str:
        return target

    def dropped(target: str, config: Path) -> str:
        return "ssh://robot@lab-box"

    monkeypatch.setattr(machine, "named_target", kept if fault == "the address is kept" else dropped)

    assert hive_machine_named_login.renewed() is False
