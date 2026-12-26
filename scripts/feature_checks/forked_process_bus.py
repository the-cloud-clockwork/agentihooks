"""Check that a process forked by the installed code opens its own connection to the message server. The connection is a
stand in, so no server is asked."""

import asyncio
import os
from unittest.mock import Mock, patch


def own_connection() -> bool:
    """Whether a forked child gets a new shared connection, also through a store client made before the fork, and a loop
    it inherited refuses its call instead of holding it."""
    from scripts.events import factory, nats, state
    from scripts.events.bus import BusClosed, calls_within
    from scripts.events.config import BusConfig
    from scripts.inbox.record_client import StoreClient

    config = BusConfig(url="nats://forked-process-probe")
    client = StoreClient(lambda: state._root(config))  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    loop = nats._Loop()  # pyright: ignore[reportPrivateUsage]

    def refused() -> bool:
        try:
            with calls_within(1):
                loop.run(asyncio.sleep(0))
        except BusClosed:
            return True
        return False

    with patch.object(factory, "open_bus", Mock(side_effect=lambda _: Mock())), patch.object(state, "atexit"):
        try:
            inherited = client.store.records
            child = os.fork()
            if child == 0:
                code = 1
                try:
                    code = 0 if client.store.records is not inherited and refused() else 1
                finally:
                    os._exit(code)
            return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0 and client.store.records is inherited
        finally:
            loop.close()
