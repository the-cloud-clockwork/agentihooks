import sys
from collections.abc import Callable

from hooks.context import refusal_trace


class BlockAction(Exception):
    pass


def leave(code: int) -> None:
    raise SystemExit(code)


def main(run: Callable[[], None]) -> None:
    try:
        run()
    # ok: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        refusal_trace.block("PreToolUse", e)
        print(str(e), file=sys.stderr)
        leave(2)


def log_and_swallow(run: Callable[[], None]) -> None:
    try:
        run()
    # ok: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        print(str(e), file=sys.stderr)
        return


def shutdown(reason: str) -> None:
    print(reason, file=sys.stderr)
    leave(2)
