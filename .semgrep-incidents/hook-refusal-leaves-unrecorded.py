import sys
from collections.abc import Callable


class BlockAction(Exception):
    pass


def leave(code: int) -> None:
    raise SystemExit(code)


def main(run: Callable[[], None]) -> None:
    try:
        run()
    # ruleid: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        print(str(e), file=sys.stderr)
        leave(2)


def guarded(run: Callable[[], None], quiet: bool) -> None:
    if not quiet:
        try:
            run()
        # ruleid: hook-refusal-leaves-unrecorded
        except BlockAction as e:
            print(str(e), file=sys.stderr)
            leave(2)


def blank_line_before_leave(run: Callable[[], None]) -> None:
    try:
        run()
    # ruleid: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        print(str(e), file=sys.stderr)

        leave(2)
