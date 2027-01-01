"""The fresh session check of the drain order answers no once the hook or the drain stops giving it."""

from unittest.mock import patch

import pytest

from hooks.context import drain_order
from scripts.feature_checks import drain_order_hook
from scripts.hive import drain_repeat
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "drain-order-by-hook"


@pytest.mark.feature("drain-order-by-hook")
def test_the_check_is_registered_and_passes_on_this_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is drain_order_hook.followed
    told, repeated = drain_order_hook.told_by_the_hook(), drain_order_hook.ordered_again()
    assert (told, repeated) == ([True, False, False], [(1, 0), (1, 0), (2, 1), (2, 1)])
    assert drain_order_hook.followed() is True


@pytest.mark.feature("drain-order-by-hook")
def test_the_check_fails_once_the_hook_leaves_the_order_to_the_channel() -> None:
    with patch.object(drain_order, "given", return_value=("", set[str]())):
        assert drain_order_hook.followed() is False


@pytest.mark.feature("drain-order-by-hook")
def test_the_check_fails_once_the_drain_never_orders_again() -> None:
    with patch.object(drain_repeat.Repeats, "run"):
        assert drain_order_hook.followed() is False


@pytest.mark.feature("drain-order-by-hook")
def test_the_check_fails_once_the_drain_orders_again_too_early() -> None:
    with patch.object(drain_repeat, "REPEAT_S", 1):
        assert drain_order_hook.ordered_again() != [(1, 0), (1, 0), (2, 1), (2, 1)]
