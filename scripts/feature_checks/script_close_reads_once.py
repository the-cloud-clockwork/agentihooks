"""Live check that the close of a script that many others stand before reads each fact of its landed tree once, and so
ends inside the limit of a close, asked of the installed rule with GitHub answered from memory and a second counted for
each read."""

from collections.abc import Callable
from functools import wraps
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import ci_script_close

LIMIT_S = 60
CHAIN = [f"ci/part{number}.py" for number in range(30)]
FACTS = ("_load", "_started", "_lists_own_folder")
TIDY = "runs: {using: composite, steps: [{run: echo tidy}]}\n"


def _sources() -> dict[str, str]:
    """A chain of scripts that each start the one before, a workflow that starts the last, and an action beside them."""
    started = ci_script_close.WORKFLOW.replace("bash ci/prove.sh && python ci/shared.py", f"python {CHAIN[-1]}")
    chain = {path: f"COMMAND = ['python', {before!r}]\n" for before, path in zip(CHAIN, CHAIN[1:], strict=False)}
    return {
        ".github/workflows/image.yml": started,
        ".github/actions/tidy/action.yml": TIDY,
        CHAIN[0]: "value = 1\n",
        **chain,
    }


def reads_once() -> bool:
    """Whether the first script of the chain closes, no fact of the tree is read twice and every kind of it is read."""
    from scripts.swarm import ci_only_sources

    read: list[tuple[str, str]] = []

    def counted(name: str) -> Callable[[str], Any]:
        original: Callable[[str], Any] = getattr(ci_only_sources, name)

        @wraps(original)
        def measured(text: str) -> Any:
            read.append((name, text))
            return original(text)

        return measured

    with (
        patch.dict(ci_script_close.SOURCES, _sources(), clear=True),
        patch.multiple(ci_only_sources, **{name: counted(name) for name in FACTS}),
    ):
        refused = ci_script_close.refusal(CHAIN[0])
    once = len(set(read)) == len(read) <= LIMIT_S
    return not refused and once and {name for name, _ in read} == set(FACTS)
