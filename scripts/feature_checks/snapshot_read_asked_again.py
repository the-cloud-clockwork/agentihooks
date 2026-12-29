"""Live check that a work ledger snapshot read the message server answers late is asked again, three times at most,
and that any other failure is asked once, played on made up operations. No connection is opened, nothing is printed."""

import asyncio
import contextlib
import io

ANSWER = "answer"


def _asked(failures: list[Exception]) -> tuple[int, object]:
    """How often read_step asked an operation that fails with each of failures in turn and then answers, and what came
    back: the answer or the failure it raised."""
    from scripts.drills import work_sources

    left = list(failures)
    asked = 0

    async def operation() -> str:
        nonlocal asked
        asked += 1
        if left:
            raise left.pop(0)
        return ANSWER

    found: object
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            found = asyncio.run(work_sources.read_step("probe", operation))
        except Exception as failure:
            found = failure
    return asked, found


def told() -> bool:
    from nats.errors import TimeoutError as BusTimeout

    late: list[Exception] = [BusTimeout() for _ in range(4)]
    other = ValueError("bad record")
    return _asked(late[:2]) == (3, ANSWER) and _asked(late) == (3, late[2]) and _asked([other]) == (1, other)
