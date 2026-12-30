from types import SimpleNamespace

import pytest

from scripts.swarm import expert_lineage
from tests.hub.test_admission import SLUG
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("expert-hold-empty-wait")
@pytest.mark.parametrize("free", [None, 0, 2])
def test_no_waiting_lineage_creates_no_expert_hold_even_when_the_hive_is_full(
    rig: SimpleNamespace, free: int | None
) -> None:
    holds = rig.store.key(SLUG, expert_lineage.ROOM_HOLDS)
    before = rig.store.redis.hgetall(holds)

    assert rig.admitter._expert_hold("hive-a", [], free, "2 of 2 agents on the hive") == ""
    assert rig.store.redis.hgetall(holds) == before
