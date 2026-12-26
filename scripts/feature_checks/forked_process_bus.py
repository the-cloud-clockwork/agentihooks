"""Check that a process forked by the installed code opens its own connection to the message server. The connection is a
stand in, so no server is asked."""

import asyncio
import os
import signal
from unittest.mock import Mock, patch

LIMIT_S = 10


def own_connection() -> bool:
    """Whether a forked child gets a new shared connection, also through a store client made before the fork, and a loop
    it inherited refuses its call instead of holding it."""
    from scripts.events import factory, nats, state
    from scripts.events.bus import BusClosed, calls_within
    from scripts.events.config import BusConfig
    from scripts.events.record_names import BUCKET, LOGIN_BUCKET
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import Answering

    config = BusConfig(url="nats://forked-process-probe")

    def records() -> Answering:
        return Answering(state._root(config), BUCKET, LOGIN_BUCKET)  # pyright: ignore[reportPrivateUsage]

    def connection(asked: BusConfig) -> Mock:
        return Mock(_config=asked)

    def refused() -> bool:
        try:
            with calls_within(1):
                loop.run(asyncio.sleep(0))
        except BusClosed:
            return True
        return False

    client = StoreClient(records)
    loop = nats._Loop()  # pyright: ignore[reportPrivateUsage]
    with patch.object(factory, "open_bus", connection), patch.object(state, "atexit"):
        try:
            inherited = client.store.records.bus
            child = os.fork()
            if child == 0:
                code = 1
                try:
                    signal.signal(signal.SIGALRM, signal.SIG_DFL)
                    signal.alarm(LIMIT_S)
                    code = 0 if client.store.records.bus is not inherited and refused() else 1
                finally:
                    os._exit(code)
            return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0 and client.store.records.bus is inherited
        finally:
            loop.close()
