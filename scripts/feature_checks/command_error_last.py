"""Play of the end of a TLS connection the NATS client upgraded: asyncio's harmless line stays out, every other shows."""

import asyncio
import logging
import ssl
from asyncio.sslproto import SSLProtocol
from importlib import import_module
from typing import Any, cast


class _Shown(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


async def _end_upgraded_connection() -> None:
    loop = asyncio.get_running_loop()
    upgraded = asyncio.StreamReaderProtocol(asyncio.StreamReader(loop=loop), loop=loop)
    context = ssl.create_default_context()
    tls = cast(Any, SSLProtocol)(
        loop, upgraded, context, None, server_hostname="probe.invalid", call_connection_made=False
    )
    tls._call_eof_received()


def only_the_harmless_line_is_dropped() -> bool:
    """Whether the end of an upgraded connection prints nothing while another asyncio warning and an error still do."""
    import_module("scripts.events.nats")
    log, shown = logging.getLogger("asyncio"), _Shown()
    log.addHandler(shown)
    try:
        asyncio.run(_end_upgraded_connection())
        log.warning("another warning")
        log.error("an error")
    finally:
        log.removeHandler(shown)
    return shown.lines == ["another warning", "an error"]
