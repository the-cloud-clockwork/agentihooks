from collections.abc import Callable

import pytest

from scripts.events import memory, scheduler_state, state
from scripts.events.bus import StateStore
from scripts.events.config import BusConfig
from scripts.feature_checks import shared_store_settings
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_the_registered_check_passes_on_the_repaired_openers() -> None:
    assert fresh_proof.CHECKS["shared-stores-outside-swarm"]()


@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_the_check_refuses_the_old_implicit_memory_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "store_config", BusConfig.from_environ)
    monkeypatch.setattr(scheduler_state, "store_config", BusConfig.from_environ)
    assert not shared_store_settings.shared()


@pytest.mark.parametrize("bucket", shared_store_settings.BUCKETS)
@pytest.mark.feature("shared-stores-outside-a-swarm")
def test_the_check_refuses_each_private_store(monkeypatch: pytest.MonkeyPatch, bucket: str) -> None:
    private = memory.open_bus(BusConfig())
    original: Callable[..., StateStore] = (
        scheduler_state.open_scheduler_state if bucket == "scheduler" else state.open_state
    )

    def opened(asked: str, *args: object, **kwargs: object) -> StateStore:
        return private.state(asked) if asked == bucket else original(asked, *args, **kwargs)

    if bucket == "scheduler":
        monkeypatch.setattr(scheduler_state, "open_scheduler_state", opened)
    else:
        monkeypatch.setattr(state, "open_state", opened)
    try:
        assert not shared_store_settings.shared()
    finally:
        private.close()
