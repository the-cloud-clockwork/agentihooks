import json
from typing import Any

import pytest

from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.units import Priority
from scripts.ci_lab.waiting_heads import WAITING, let_go, unhold_notice
from scripts.storage.errors import StoreGone
from tests.store_double import StoreDouble

REPO = "https://github.com/acme/widgets"
HEAD = "a" * 40
NAME = f"{REPO}|{HEAD}|{int(Priority.PULL_REQUEST)}"


@pytest.mark.parametrize(("error", "kept"), [(StoreGone("no store"), True), (OSError("no space"), False)])
def test_only_a_store_error_keeps_the_waiting_entry_of_a_start_that_ended(error: Exception, kept: bool) -> None:
    client: Any = StoreDouble()
    client.hset(WAITING, NAME, "{}")
    let_go(client, NAME, error)
    assert client.hexists(WAITING, NAME) is kept


@pytest.mark.parametrize(
    ("number", "held", "kept"),
    [
        (7, {"head": HEAD}, False),
        (0, {"head": HEAD}, True),
        (7, {"head": HEAD, "pull_number": 8}, True),
        (7, {"head": "c" * 40}, True),
    ],
    ids=["notice", "no-pull-request", "another-pull-request", "another-head"],
)
def test_a_pull_request_drops_the_waiting_notice_of_its_own_head_alone(
    number: int, held: dict[str, Any], kept: bool
) -> None:
    client: Any = StoreDouble()
    client.hset(WAITING, NAME, json.dumps({"request": held}))
    unhold_notice(client, GradeRequest(REPO, HEAD, "b" * 40, Priority.PULL_REQUEST, "dev", False, pull_number=number))
    assert client.hexists(WAITING, NAME) is kept
