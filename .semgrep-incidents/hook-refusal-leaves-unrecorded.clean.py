import sys

from hooks.context import refusal_trace


class BlockAction(Exception):
    pass


def leave(code):
    raise SystemExit(code)


def main(run):
    try:
        run()
    # ok: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        refusal_trace.block("PreToolUse", e)
        print(str(e), file=sys.stderr)
        leave(2)
