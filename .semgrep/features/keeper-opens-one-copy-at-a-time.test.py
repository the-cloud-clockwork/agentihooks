from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path

from scripts.stream_keeper import alone


def all_at_once(copies: list[Path], binary: str) -> list[str]:
    with ExitStack() as running:
        # ruleid: keeper-opens-one-copy-at-a-time
        return [running.enter_context(alone.opened(copy, binary)) for copy in copies]


def one_outside_the_way_in(copy: Path, binary: str) -> str:
    # ruleid: keeper-opens-one-copy-at-a-time
    with alone.opened(copy, binary) as url:
        return url


@asynccontextmanager
async def reading(copy: Path, binary: str) -> AsyncIterator[str]:
    # ok: keeper-opens-one-copy-at-a-time
    with alone.opened(copy, binary) as url:
        yield url
