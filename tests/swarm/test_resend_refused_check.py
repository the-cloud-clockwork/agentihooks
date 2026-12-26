"""The fresh session check of the resend step answers no once a refused master keeps back a later one."""

import sys
from collections.abc import Callable
from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import resend_refused
from scripts.storage.errors import StoreError, StoreRefused
from scripts.swarm import fresh_proof, typed_time

pytestmark = pytest.mark.unit
NAMES = (resend_refused.REFUSED, resend_refused.LATER)
RESEND = typed_time.resend


def stops_at_a_refusal(redis: Any) -> None:
    for name in NAMES:
        typed_time.send(redis, resend_refused.SLUG, name)


def asks_a_silent_store_again(redis: Any) -> None:
    for name in NAMES:
        try:
            typed_time.send(redis, resend_refused.SLUG, name)
        except (StoreError, RuntimeError) as error:
            print(f"{name}: {error}", file=sys.stderr)
    raise StoreRefused("not all sent")


def hides_the_refusal(redis: Any) -> None:
    try:
        RESEND(redis)
    except StoreRefused:
        return


@pytest.mark.feature("operator-typed-time-survives-store-loss")
@pytest.mark.parametrize("broken", [stops_at_a_refusal, asks_a_silent_store_again, hides_the_refusal])
def test_the_check_fails_once_the_step_stops_or_asks_a_silent_store_again(broken: Callable[[Any], None]) -> None:
    assert fresh_proof.CHECKS["resend-skips-refused"] is resend_refused.goes_on
    assert resend_refused.goes_on() is True
    with patch.object(typed_time, "resend", broken):
        assert resend_refused.goes_on() is False
