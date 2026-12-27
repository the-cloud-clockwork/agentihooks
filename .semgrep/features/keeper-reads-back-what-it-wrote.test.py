from typing import Any

from scripts.stream_keeper import mend


class Hasty:
    async def written_back_history(self, client: Any, copy: Any, name: Any, rows: Any, held: Any, raced: Any) -> Any:
        # ruleid: keeper-reads-back-what-it-wrote
        return await mend.write_history(client, copy, name, rows, held, raced, (5, 3.0))


async def mends_without_reading(client: Any, copy: Any, name: Any, rows: Any, held: Any, raced: Any) -> Any:
    # ruleid: keeper-reads-back-what-it-wrote
    done = await mend.write_history(client, copy, name, rows, held, raced, (5, 3.0))
    return done


class Careful:
    async def written_back_history(self, client: Any, copy: Any, name: Any, rows: Any, held: Any, raced: Any) -> Any:
        # ok: keeper-reads-back-what-it-wrote
        done = await mend.write_history(client, copy, name, rows, held, raced, (5, 3.0))
        lost = await mend.missing_history(client, name, done)
        if lost:
            raise RuntimeError(str(lost))
        return done
