"""Live check that a work ledger snapshot read the message server answers late is asked again, three times at most,
and that any other failure is asked once, played on made up operations. No connection is opened, nothing is printed."""

import asyncio
import contextlib
import io

ANSWER, RETURNED, RAISED = "answer", "returned", "raised"


def _asked(failures: list[Exception]) -> tuple[int, str, object]:
    from scripts.drills import work_sources

    left = list(failures)
    asked = 0

    async def operation() -> str:
        nonlocal asked
        asked += 1
        if left:
            raise left.pop(0)
        return ANSWER

    kind: str
    value: object
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            kind, value = RETURNED, asyncio.run(work_sources.read_step("probe", operation))
        except Exception as failure:
            kind, value = RAISED, failure
    return asked, kind, value


def told() -> bool:
    from nats.errors import TimeoutError as BusTimeout

    late: list[Exception] = [BusTimeout() for _ in range(4)]
    others: list[Exception] = [TimeoutError(), ValueError("bad record")]
    return (
        _asked(late[:2]) == (3, RETURNED, ANSWER)
        and _asked(late) == (3, RAISED, late[2])
        and all(_asked([other]) == (1, RAISED, other) for other in others)
    )
