"""Test ids that carry a GitHub workflow command, which the runner would act on when a job log prints them."""

import re
from collections.abc import Iterable
from typing import Any

COMMAND = re.compile(
    r"::(?:error|warning|notice|debug|group|endgroup|add-mask|stop-commands|echo|set-output|save-state|add-path"
    r"|set-env|add-matcher|remove-matcher)(?=[\s:,])"
)


def plain(name: str) -> str:
    """The name with the colons that start a workflow command replaced."""
    return COMMAND.sub(lambda found: f"__{found[0][2:]}", name)


def refuse(items: Iterable[Any]) -> list[Any]:
    """Give each pytest item whose id carries a workflow command a plain id and name, and return those items."""
    refused = [item for item in items if COMMAND.search(item.nodeid)]
    for item in refused:
        item._nodeid, item.name = plain(item.nodeid), plain(item.name)
    return refused
