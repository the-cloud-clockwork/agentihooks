"""The fresh session check that no write lists the names of its store and that the hub's sweep removes leftover parts."""

from typing import Any

import pytest

from scripts.events import nats_payload, nats_sweep
from scripts.events.nats import NatsStateStore
from scripts.events.nats_state import ScopedStateStore
from scripts.feature_checks import first_write_lists_nothing
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "first-write-lists-nothing"


@pytest.mark.feature("state-part-sweep")
def test_the_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is first_write_lists_nothing.held
    assert first_write_lists_nothing.held() is True


@pytest.mark.feature("state-part-sweep")
@pytest.mark.parametrize("fault", ["root-lists", "scoped-lists", "nothing-goes", "young-goes"])
def test_the_check_fails_once_the_repair_is_undone(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    async def root_lists(self: Any, key: str, below: int) -> None:
        await self._js.stream_info("KV_probe", subjects_filter="$KV.probe.>")

    async def scoped_lists(self: Any, key: str, below: int) -> None:
        await self._root._js.stream_info(self._stream, subjects_filter="swarm.crew.state.probe.>")

    async def kept(*_: Any) -> None:
        return None

    faults: dict[str, tuple[Any, str, Any]] = {
        "root-lists": (NatsStateStore, "_reclaim", root_lists),
        "scoped-lists": (ScopedStateStore, "_reclaim", scoped_lists),
        "nothing-goes": (nats_sweep, "_drop", kept),
        "young-goes": (nats_payload, "IDLE", -nats_payload.IDLE),
    }
    monkeypatch.setattr(*faults[fault])
    assert fresh_proof.CHECKS[CHECK]() is False
