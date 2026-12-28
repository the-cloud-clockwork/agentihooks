"""Relays in front of the route ports of the play's message servers. Every route between two sides of a scene passes
one, so closing them leaves both sides running and out of each other's reach, as two hosts whose one link is down.
They run on a thread of their own, so a step of the play that holds its loop holds no route back."""

import asyncio
import functools
import threading
from contextlib import suppress

WITHIN_S = 10.0


class Fronts:
    def __init__(self, ways: dict[int, int]) -> None:
        self.ways = ways
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.listening = list[asyncio.Server]()
        self.open_ends = set[asyncio.StreamWriter]()
        self.carried = 0

    def start(self) -> None:
        self.thread.start()
        self.open()

    def open(self) -> None:
        asyncio.run_coroutine_threadsafe(self._open(), self.loop).result(WITHIN_S)

    def close(self) -> int:
        return asyncio.run_coroutine_threadsafe(self._close(), self.loop).result(WITHIN_S)

    def end(self) -> None:
        if self.thread.is_alive():
            self.close()
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(WITHIN_S)
        self.loop.close()

    async def _open(self) -> None:
        for front, behind in self.ways.items():
            relay = functools.partial(self._relay, behind)
            self.listening.append(await asyncio.start_server(relay, "127.0.0.1", front, reuse_address=True))

    async def _close(self) -> int:
        for one in self.listening:
            one.close()
        self.listening.clear()
        cut = len(self.open_ends) // 2
        for end in list(self.open_ends):
            end.transport.abort()
        return cut

    async def _relay(self, behind: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            far_reader, far_writer = await asyncio.open_connection("127.0.0.1", behind)
        except OSError:
            writer.transport.abort()
            return
        ends = (writer, far_writer)
        self.open_ends.update(ends)
        self.carried += 1
        pumps = [asyncio.ensure_future(_pump(reader, far_writer)), asyncio.ensure_future(_pump(far_reader, writer))]
        try:
            await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pump in pumps:
                pump.cancel()
            for end in ends:
                self.open_ends.discard(end)
                end.transport.abort()


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with suppress(ConnectionError):
        while data := await reader.read(1 << 16):
            writer.write(data)
            await writer.drain()
