import subprocess
import sys
from pathlib import Path

import pytest

from scripts import openbao_kv
from scripts.feature_checks import lost_login_version

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


def _overwrites(bao: openbao_kv.OpenBao, path: str) -> None:
    data, _ = openbao_kv.surviving(bao, path)
    try:
        openbao_kv._call(bao, path, {"options": {"cas": 2}, "data": data})
    except openbao_kv.OpenBaoError:
        current = openbao_kv.read(bao, path)[1]
        openbao_kv._call(bao, path, {"options": {"cas": current}, "data": data})


@pytest.mark.feature("master-login-history")
def test_the_registered_lost_version_check_passes_in_a_fresh_process() -> None:
    script = (
        "import sys; from scripts.feature_checks.register import Register; "
        "assert 'pytest' not in sys.modules; assert Register()['lost-login-version-taken-up']()"
    )
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.mark.feature("master-login-history")
@pytest.mark.parametrize(
    ("broken", "value"),
    [
        ("OpenBaoError.version_gone", property(lambda error: False)),
        ("surviving", lambda bao, path: ({}, 2)),
        ("revive", lambda bao, path: None),
        ("revive", _overwrites),
    ],
)
def test_the_lost_version_check_fails_once_a_part_of_the_repair_is_gone(
    monkeypatch: pytest.MonkeyPatch, broken: str, value: object
) -> None:
    monkeypatch.setattr(f"scripts.openbao_kv.{broken}", value)
    assert lost_login_version.taken_up() is False
