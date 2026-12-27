"""Live check that the installed ledger server reads the whole ledger, the swarm's commands and the first answers of a
page before a page visit."""

from collections.abc import Callable
from contextlib import suppress
from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

FIRST = {"hives", "marks", "orders", "lifecycle"}


class _Passed(BaseException):
    """Ends a loop after one pass."""


def read_ahead() -> bool:
    """Whether one pass of the server's loops reads the whole copy, then the page parts, and each first answer and
    the commands, and its threads switch at least every millisecond."""
    from scripts.swarm_ledger import ledger_server

    parts: list[str] = []
    answers: list[str] = []
    first = ledger_server.first_answers("probe").keys()

    def probe() -> list[dict[str, str]]:
        return [{"slug": "probe"}]

    def copied(_slug: str) -> None:
        parts.append("copy")

    def section(_slug: str, name: str) -> None:
        parts.append(name)

    def command(_slug: str, name: str) -> None:
        answers.append(name)

    def probed(_slug: str) -> dict[str, Callable[[], None]]:
        return {name: partial(answers.append, name) for name in first}

    def passed(*_: object, **__: object) -> None:
        raise _Passed

    with patch.multiple(
        ledger_server,
        ledger_summaries=probe,
        stored=SimpleNamespace(current=copied),
        ledger_section=section,
        swarm_part=command,
        first_answers=probed,
        scheduled_wait=passed,
    ):
        for loop in (ledger_server.keep_parts, ledger_server.keep_answers):
            with suppress(_Passed):
                loop()
    ahead = parts[:1] == ["copy"] and "meta" in parts and set(answers) >= {*FIRST, "commands"}
    return ahead and ledger_server.SWITCH_INTERVAL_S <= 0.001
