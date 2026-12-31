from types import SimpleNamespace

import pytest

from scripts.hive import registry
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("expert-hold-empty-wait")
@pytest.mark.parametrize("cap, refused", [("auto", ""), ("0", "0 of 0 agents on the hive"), ("2", "")])
def test_no_waiting_lineage_creates_no_expert_hold_even_when_the_hive_is_full(
    rig: SimpleNamespace, cap: str, refused: str
) -> None:
    registry.update(rig.store.redis, "hive-a", [f"max-agents={cap}"])

    assert rig.admitter._full("hive-a", 0) == refused
    assert rig.store.redis.keys("*expert-room-holds*") == []
