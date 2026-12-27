from unittest.mock import patch

import pytest

from scripts.feature_checks import departed_mail_quiet
from scripts.inbox import exits, wake
from scripts.swarm import fresh_proof


@pytest.mark.feature("departed-mail-quiet")
def test_the_registered_check_detects_departed_escalation_and_information_replies() -> None:
    assert fresh_proof.CHECKS["departed-mail-quiet"] is departed_mail_quiet.quiet
    assert departed_mail_quiet.quiet() is True
    with patch.object(wake, "_departed", return_value=False):
        assert departed_mail_quiet.quiet() is False
    original = exits._life_notice_end
    with patch.object(
        exits, "_life_notice_end", lambda item, name, reason: "" if item.fyi else original(item, name, reason)
    ):
        assert departed_mail_quiet.quiet() is False
