from unittest.mock import patch

import pytest

from scripts.feature_checks import webhook_delivery_kept
from scripts.hub import github_webhooks
from scripts.hub.webhook_deliveries import DeliveryLog
from scripts.swarm import fresh_proof


@pytest.mark.feature("github-webhook-delivery-audit")
def test_the_registered_check_detects_a_lost_answer_and_a_kept_unsigned_request() -> None:
    assert fresh_proof.CHECKS["webhook-delivery-kept"] is webhook_delivery_kept.kept
    assert webhook_delivery_kept.kept() is True
    with patch.object(DeliveryLog, "record"):
        assert webhook_delivery_kept.kept() is False
    with patch.object(github_webhooks, "UNVERIFIED", frozenset()):
        assert webhook_delivery_kept.kept() is False
