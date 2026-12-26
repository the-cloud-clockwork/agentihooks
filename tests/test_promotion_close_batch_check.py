from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import promotion_close_batch
from scripts.swarm import fresh_proof, ledger_client, promotion_watch


@pytest.mark.feature("promotion-close-in-batches")
def test_the_fresh_check_passes_on_this_code_and_fails_once_a_pass_closes_all_or_writes_each_task_alone() -> None:
    check: Any = fresh_proof.CHECKS["promotion-close-in-batches"]
    assert check is promotion_close_batch.bounded
    assert check()
    with patch.object(promotion_watch, "CLOSE_BATCH", 1000):
        assert not check()
    whole: Any = ledger_client.LedgerClient.finish_tasks

    def alone(client: Any, slug: str, texts: dict[str, str], *rest: Any) -> set[str]:
        return {done for task_id, text in texts.items() for done in whole(client, slug, {task_id: text}, *rest)}

    with patch.object(ledger_client.LedgerClient, "finish_tasks", alone):
        assert not check()
