from types import ModuleType

import pytest

from hooks import _async
from scripts.feature_checks import inline_start_names
from scripts.swarm import fresh_proof
from scripts.tick import cpu_worker

pytestmark = pytest.mark.unit


@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_registered_check_passes_on_the_real_starts() -> None:
    assert fresh_proof.CHECKS["inline-start-names"] is inline_start_names.named
    assert inline_start_names.named()


@pytest.mark.parametrize(
    ("module", "code", "naming"),
    [
        (_async, "_WORKER", "sys.argv[0] = 'hook-job'; "),
        (cpu_worker, "ENTRYPOINT", "sys.argv[0] = 'tick-worker'; "),
    ],
)
@pytest.mark.feature("bus-connection-names-program-and-host")
def test_the_registered_check_fails_once_a_start_no_longer_names_itself(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType, code: str, naming: str
) -> None:
    held = getattr(module, code)
    assert naming in held
    monkeypatch.setattr(module, code, held.replace(naming, ""))
    assert not inline_start_names.named()
