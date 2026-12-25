import sys


class BlockAction(Exception):
    pass


def leave(code):
    raise SystemExit(code)


def main(run):
    try:
        run()
    # ruleid: hook-refusal-leaves-unrecorded
    except BlockAction as e:
        print(str(e), file=sys.stderr)
        leave(2)
