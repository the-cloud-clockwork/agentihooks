"""Live check that the installed server prints one line when it refuses a hive member the token of an agent, asked with
no placement and with one that names another hive, over a store held in memory."""

import io
from contextlib import redirect_stderr
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

SLUG = "probe"
AGENT = "engineer@a1b2c3-0001"
OTHER = "probe-other"


def _printed(placed: str | None) -> tuple[bool, str]:
    """Whether two asks of one new member are both refused, and what the server printed, with the member left out."""
    from scripts.auth import switch
    from scripts.hive import agent_hives

    member, err, store = f"probe-{uuid4().hex}", io.StringIO(), Mock()
    with (
        patch.object(agent_hives, "hive_of", return_value=placed),
        patch.object(switch, "placements_enforced", return_value=True),
        redirect_stderr(err),
    ):
        answers: list[Any] = [agent_hives.holds(store, member, SLUG, AGENT) for _ in range(2)]
    return answers == [False, False], err.getvalue().replace(member, "MEMBER")


def told() -> bool:
    """Whether each refusal prints its one line, with the hive the placement names when there is one."""
    line = f"hive agent token: refused MEMBER the token of {AGENT} in {SLUG}, "
    missing, elsewhere = _printed(None), _printed(OTHER)
    return missing == (True, f"{line}no placement names its hive\n") and elsewhere == (
        True,
        f"{line}its placement names {OTHER}\n",
    )
