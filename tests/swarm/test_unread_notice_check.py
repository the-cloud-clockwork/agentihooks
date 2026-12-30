from unittest.mock import patch

import pytest

from scripts.feature_checks import unread_notice_once
from scripts.inbox import wake
from scripts.swarm import fresh_proof


@pytest.mark.feature("unread-notice-once")
def test_the_registered_check_detects_a_notice_each_and_a_notice_about_an_alert() -> None:
    assert fresh_proof.CHECKS["unread-notice-once"] is unread_notice_once.once
    assert unread_notice_once.once() is True
    with patch.object(wake, "_renewed", return_value=False):
        assert unread_notice_once.once() is False
    with patch.object(wake, "_about_unread_alert", return_value=False):
        assert unread_notice_once.once() is False
