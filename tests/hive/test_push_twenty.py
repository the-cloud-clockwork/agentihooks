"""Runs both three server account push tests twenty times; lives only on a proof branch."""

from typing import Any

import pytest

from tests.hive import test_account_push_nats as pushes
from tests.hive.test_account_push_nats import Cluster, admin, three  # noqa: F401


@pytest.mark.parametrize("turn", range(20))
def test_the_down_server(three: Cluster, admin: Any, monkeypatch: pytest.MonkeyPatch, turn: int) -> None:  # noqa: F811
    pushes.test_a_push_names_a_server_that_is_down_and_a_repeat_reaches_it(three, admin, monkeypatch)


@pytest.mark.parametrize("turn", range(20))
def test_the_earlier_login(three: Cluster, admin: Any, turn: int) -> None:  # noqa: F811
    pushes.test_an_earlier_login_ends_on_three_servers_and_a_later_one_works(three, admin)
