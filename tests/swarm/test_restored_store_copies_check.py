"""The fresh session check that a restore gives a listed store three copies, or one and a line when servers miss."""

from typing import Any

import pytest

from scripts.events import config
from scripts.feature_checks import restored_store_copies
from scripts.swarm import fresh_proof
from scripts.swarm_v2 import backup_jetstream

pytestmark = pytest.mark.unit
CHECK = "restored-stores-three-copies"


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_the_restore_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is restored_store_copies.held
    assert restored_store_copies.held() is True


@pytest.mark.feature("new-stores-start-with-three-copies")
@pytest.mark.parametrize("fault", ["one-copy", "lists-all", "inbox-left-out", "says-nothing"])
def test_the_restore_check_fails_once_the_feature_is_broken(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def nothing(*_: Any, **__: Any) -> None:
        return None

    def always(*_: Any) -> int:
        return config.COPIES

    faults: dict[str, tuple[Any, str, Any]] = {
        "one-copy": (config, "COPIES", 1),
        "lists-all": (config.BusConfig, "new_replicas", always),
        "inbox-left-out": (backup_jetstream, "state_store", nothing),
        "says-nothing": (backup_jetstream, "print", nothing),
    }
    monkeypatch.setattr(*faults[fault], raising=False)
    assert fresh_proof.CHECKS[CHECK]() is False
