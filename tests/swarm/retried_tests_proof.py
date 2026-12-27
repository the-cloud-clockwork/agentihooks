import pytest

from tests.hub.test_claim_one_write_nats import (
    test_one_task_asked_for_by_two_hives_at_once_is_granted_once as claim_once,
)
from tests.hub.test_claim_one_write_nats import url as url
from tests.swarm.test_metrics_rows_read import clickhouse as clickhouse
from tests.swarm.test_metrics_rows_read import (
    test_a_replayed_day_is_counted_once_and_still_read_by_time_after_a_merge as replay_day,
)

pytestmark = pytest.mark.xdist_group("retried-tests-proof")


@pytest.mark.feature("ledger-snapshots-read-by-time")
@pytest.mark.docker
@pytest.mark.parametrize("_iteration", range(30))
def test_replayed_day_first_attempt(_iteration: int, clickhouse: str) -> None:
    replay_day(clickhouse)


@pytest.mark.feature("hub-claim-one-write")
@pytest.mark.parametrize("_iteration", range(30))
def test_concurrent_claim_first_attempt(_iteration: int, url: str) -> None:
    claim_once(url)
