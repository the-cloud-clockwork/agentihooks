"""Play of the installed opening of the message servers: after one late client the next one starts TLS at once, after a
server that greeted first it goes the usual way."""

import os
import ssl
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch


def _tried(usual_s: float) -> list[bool]:
    """Which of two openings in a row asked for TLS at once, where the early handshake of the first one fails and its
    usual opening takes ``usual_s``."""
    from scripts.events import tls_first
    from scripts.events.config import BusConfig

    now = [0.0]
    tried: list[bool] = []

    def open_bus(config: BusConfig) -> None:
        tried.append(config.tls_first)
        if len(tried) == 1:
            raise ssl.SSLError("wrong version number")
        now[0] += usual_s

    config = BusConfig(backend="nats", url="tls://probe.invalid:4222")
    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}),
        patch.object(tls_first, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0])),
    ):
        for _ in range(2):
            tls_first.opened(config, open_bus)
    return tried


def kept() -> bool:
    """Whether a late client leaves the fast opening on and a server that greets first is still remembered."""
    return _tried(0.31) == [True, False, True] and _tried(0.0) == [True, False, False]
