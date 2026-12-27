import time
from typing import Any

import pytest

from scripts.hub import preemption
from scripts.swarm import fresh_proof

CHECK = "preempt-hive-room"


@pytest.mark.feature("hub-preemption-hive-room")
def test_the_registered_check_proves_the_installed_hub_pass() -> None:
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hub-preemption-hive-room")
def test_the_check_holds_past_the_clock_of_the_store_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: 1_900_000_000.0)
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hub-preemption-hive-room")
@pytest.mark.parametrize("full", [False, True], ids=["hive room unread", "hive with room ignored"])
def test_the_check_refuses_a_pass_that_misjudges_the_hive_room(monkeypatch: pytest.MonkeyPatch, full: bool) -> None:
    def judged(hive: dict[str, Any]) -> bool:
        return full

    monkeypatch.setattr(preemption, "_out_of_room", judged)
    assert not fresh_proof.CHECKS[CHECK]()
