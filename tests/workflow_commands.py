"""Keep test node ids from harming the job log they are printed in.

The runner acts on a workflow command, and `gh run view` drops the rest of a log at a line over 64 KiB.
"""

import re

import pytest

COMMAND = re.compile(
    r"::(?:error|warning|notice|debug|group|endgroup|add-mask|stop-commands|echo|set-output|save-state|add-path"
    r"|set-env|add-matcher|remove-matcher)(?=[\s:,])"
)

LONGEST_VALUE = 16_384


def carrying_commands(nodeids: list[str]) -> list[str]:
    return [nodeid for nodeid in nodeids if COMMAND.search(nodeid)]


def refuse_commands(nodeids: list[str]) -> None:
    if found := carrying_commands(nodeids):
        listed = "\n".join(found)
        raise pytest.UsageError(
            f"{len(found)} test node ids carry a GitHub workflow command; give them plain parametrize ids:\n{listed}"
        )


def short_id(value: object, name: str) -> str | None:
    """The test id of a parametrized value too long for one line of the job log; None leaves pytest its own."""
    if isinstance(value, str | bytes) and len(ascii(value)) > LONGEST_VALUE:
        return f"{name}-of-{len(value)}"
    return None
