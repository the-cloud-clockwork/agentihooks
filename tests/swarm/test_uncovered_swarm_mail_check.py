"""The fresh session check that mail for a swarm the login does not cover stays off the bus."""

import pytest

from scripts.feature_checks import uncovered_swarm_mail
from scripts.inbox import bus
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "uncovered-swarm-mail-stays-off"


@pytest.mark.feature("scoped-member-inbox-publish")
def test_the_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is uncovered_swarm_mail.stays_off
    assert uncovered_swarm_mail.stays_off() is True


@pytest.mark.feature("scoped-member-inbox-publish")
@pytest.mark.parametrize("covers", [True, False])
def test_the_check_fails_when_the_login_is_not_asked(monkeypatch: pytest.MonkeyPatch, covers: bool) -> None:
    monkeypatch.setattr(bus, "_covers", lambda config, swarm: covers)
    assert uncovered_swarm_mail.stays_off() is False
