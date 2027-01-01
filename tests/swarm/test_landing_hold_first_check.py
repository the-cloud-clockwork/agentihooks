"""The fresh session check of the landing order sees a landing that rebases before it reads the stop, and a stop that
holds an exempt agent."""

from unittest.mock import patch

import pytest

from scripts.feature_checks.registered import landing_hold_before_rebase
from scripts.swarm import landing, landing_stop

pytestmark = pytest.mark.unit


@pytest.mark.feature("landing-hold-before-rebase")
def test_the_check_fails_once_the_hold_is_not_read_first_or_holds_an_exempt_agent() -> None:
    assert landing_hold_before_rebase.check()
    with patch.object(landing, "unstopped"):
        assert not landing_hold_before_rebase.check()
    with patch.object(landing_stop, "refusal", return_value=landing_stop.STOPPED):
        assert not landing_hold_before_rebase.check()
