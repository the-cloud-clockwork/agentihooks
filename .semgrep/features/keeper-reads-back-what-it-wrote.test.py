import asyncio
from typing import Any

from scripts.stream_keeper import mend


class Hasty:
    async def written_back_history(self, client: Any, copy: Any, name: Any, wave: Any, last: Any, raced: Any) -> Any:
        # ruleid: keeper-reads-back-what-it-wrote
        return await mend.write_wave(client, copy, name, wave, last, raced, (5, 3.0))


async def reads_and_goes_on(client: Any, copy: Any, name: Any, wave: Any, last: Any, raced: Any) -> Any:
    # ruleid: keeper-reads-back-what-it-wrote
    written = await mend.write_wave(client, copy, name, wave, last, raced, (5, 3.0))
    await mend.missing_history(client, name, written)
    return written


async def reads_another_wave(client: Any, copy: Any, name: Any, wave: Any, last: Any, raced: Any) -> Any:
    # ruleid: keeper-reads-back-what-it-wrote
    written = await mend.write_wave(client, copy, name, wave, last, raced, (5, 3.0))
    lost = await mend.missing_history(client, name, [])
    if lost:
        raise RuntimeError(str(lost))
    return written


class Careful:
    async def written_back_history(self, client: Any, copy: Any, name: Any, waves: Any, last: Any, raced: Any) -> int:
        count = 0
        for wave in waves:
            # ok: keeper-reads-back-what-it-wrote
            written = await mend.write_wave(client, copy, name, wave, last, raced, (5, 3.0))
            lost = await mend.missing_history(client, name, written)
            if lost:
                raise RuntimeError(str(lost))
            count += len(written)
        return count


async def lets_the_others_go_on(writes: Any) -> None:
    # ruleid: keeper-writes-of-a-wave-end-together
    await asyncio.gather(*writes)


async def together(writes: Any) -> None:
    running = [asyncio.ensure_future(one) for one in writes]
    try:
        # ok: keeper-writes-of-a-wave-end-together
        await asyncio.gather(*running)
    finally:
        for one in running:
            one.cancel()
