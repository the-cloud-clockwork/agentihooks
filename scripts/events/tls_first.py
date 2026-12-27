"""The opening of a NATS connection that starts TLS at once.

A server that takes the handshake first holds its greeting back for HELD_S, for clients that wait for one. One that
greets first makes the early handshake fail at once, and this host then opens the usual way for GREETS_S. A handshake
that comes later than HELD_S fails the same way, but the usual opening then takes at least that long.
"""

import contextlib
import hashlib
import os
import ssl
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from .config import BusConfig

GREETS_S = 600.0
HELD_S = 0.3


def mark(what: str) -> Path:
    """The file whose age tells this host's processes when ``what`` was last remembered."""
    home = os.environ.get("AGENTIHOOKS_HOME") or str(Path.home() / ".agentihooks")
    return Path(home) / "swarm" / f"nats-{hashlib.sha256(what.encode()).hexdigest()[:12]}"


def recently(what: str, life_s: float) -> bool:
    """Whether ``what`` was remembered less than ``life_s`` ago."""
    try:
        return 0 <= time.time() - mark(what).stat().st_mtime < life_s
    except OSError:
        return False


def remember(what: str) -> None:
    """Remember ``what`` for this host's processes from now on."""
    with contextlib.suppress(OSError):
        kept = mark(what)
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.touch()


def opened[BusT](config: BusConfig, opener: Callable[[BusConfig], BusT]) -> BusT:
    """The bus ``opener`` opens, TLS first where the URL asks for TLS and the server did not lately greet first."""
    greets = f"{config.url} greets first"
    if config.reconnect or not (config.url or "").startswith("tls://") or recently(greets, GREETS_S):
        return opener(config)
    begun = time.monotonic()
    try:
        return opener(replace(config, tls_first=True))
    except ssl.SSLError:
        failed_at = time.monotonic()
        left = None if config.connect_s is None else max(config.connect_s - (failed_at - begun), 0.01)
        bus = opener(replace(config, connect_s=left))
    if time.monotonic() - failed_at < HELD_S:
        remember(greets)
    return bus
