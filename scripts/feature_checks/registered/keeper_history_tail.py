import asyncio
from typing import cast
from unittest.mock import patch

from nats.aio.client import Client

from scripts.stream_keeper import mend


def kept() -> bool:
    async def scene() -> bool:
        records = [
            mend.Record("one", {}, b"v1"),
            mend.Record("two", {}, b"w1"),
            mend.Record("one", {}, b"v2"),
            mend.Record("one", {}, b"v3"),
            mend.Record("two", {}, b"w2"),
        ]
        kept = list(records[:2])
        shown = {"one": 1, "two": 2}
        last, raced = dict(shown), set[str]()
        copy, live = cast(Client, object()), cast(Client, object())
        rows = [(sequence, record.subject) for sequence, record in enumerate(records, 1)]
        owed = mend.owed(rows, shown, raced, True, frozenset())

        async def read(client: Client, stream: str, sequence: int) -> mend.Record:
            assert client is copy and stream == "history"
            if sequence == 4:
                await asyncio.sleep(0)
            return records[sequence - 1]

        async def put(client: Client, stream: str, record: mend.Record, expected: int, again: tuple[int, float]) -> int:
            assert client is live and stream == "history"
            if expected != shown[record.subject]:
                return 0
            kept.append(record)
            shown[record.subject] = len(kept)
            return len(kept)

        done = mend.Written()
        with patch.object(mend, "at", read), patch.object(mend, "put_next", put):
            for wave in mend.waves(owed):
                done += await mend.write_wave(live, copy, "history", wave, last, raced, (1, 0.0))

        return (
            owed == [(3, "one"), (4, "one"), (5, "two")]
            and kept == records
            and [(subject, sequence) for subject, sequence, _, _ in done] == [("one", 3), ("one", 4), ("two", 5)]
            and not raced
        )

    return asyncio.run(scene())


check = kept
