"""Live check that the installed ledger server reads the whole ledger and the swarm's commands before a page visit."""

from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import patch


class _Passed(BaseException):
    """Ends a loop after one pass."""


def read_ahead() -> bool:
    """Whether one pass of the server's loops reads the whole copy, then the page parts, and the commands, and its
    threads switch at least every millisecond."""
    from scripts.swarm_ledger import ledger_server

    parts: list[str] = []
    commands: list[str] = []

    def passed(*_: object, **__: object) -> None:
        raise _Passed

    with patch.multiple(
        ledger_server,
        ledger_summaries=lambda: [{"slug": "probe"}],
        stored=SimpleNamespace(current=lambda slug: parts.append("copy")),
        ledger_section=lambda slug, name: parts.append(name),
        swarm_part=lambda slug, name: commands.append(name),
        scheduled_wait=passed,
    ):
        for loop in (ledger_server.keep_parts, ledger_server.keep_commands):
            with suppress(_Passed):
                loop()
    ahead = parts[:1] == ["copy"] and "meta" in parts and commands == ["commands"]
    return ahead and ledger_server.SWITCH_INTERVAL_S <= 0.001
