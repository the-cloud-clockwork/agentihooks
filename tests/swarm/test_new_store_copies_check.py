"""The fresh session check that a listed store is created with three copies and one that exists is left as it is."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.events import config, nats_replicas
from scripts.events.config import BusConfig
from scripts.feature_checks import new_store_copies
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "new-stores-three-copies"


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_the_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is new_store_copies.held
    assert new_store_copies.held() is True


@pytest.mark.feature("new-stores-start-with-three-copies")
@pytest.mark.parametrize("fault", ["one-copy", "raises-existing", "lists-all", "inbox-left-out"])
def test_the_check_fails_once_the_feature_is_broken(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    create: Callable[..., Any] = nats_replicas.create

    async def listless(js: Any, replicas: int, name: str, stream: Any, new_replicas: int = 1) -> Any:
        return await create(js, replicas, name, stream)

    def always(*_: Any) -> int:
        return 3

    def raising(self: BusConfig, store: str) -> tuple[int, int]:
        return self.new_replicas(store), self.new_replicas(store)

    faults: dict[str, tuple[Any, str, Any]] = {
        "one-copy": (config, "COPIES", 1),
        "raises-existing": (BusConfig, "counts", raising),
        "lists-all": (BusConfig, "new_replicas", always),
        "inbox-left-out": (nats_replicas, "create", listless),
    }
    monkeypatch.setattr(*faults[fault])
    assert fresh_proof.CHECKS[CHECK]() is False
