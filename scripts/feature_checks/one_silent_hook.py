import os
import ssl
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch


def kept() -> bool:
    from scripts.events import config, nats, tls_first
    from scripts.inbox import hook_records
    from scripts.storage.errors import StoreGone

    url = "tls://probe.invalid:4222"
    settings = config.BusConfig(backend="nats", url=url, connect_s=hook_records.CONNECT_S)
    now = [0.0]
    tried: list[config.BusConfig] = []
    bus = SimpleNamespace(_config=settings)
    unanswered: set[str] = set()

    def open_bus(opening: config.BusConfig) -> object:
        tried.append(opening)
        if len(tried) == 1:
            now[0] += 0.31
            raise ssl.SSLError("late handshake")
        if len(tried) in (2, 4):
            raise TimeoutError("opening did not finish")
        return bus

    def refused() -> bool:
        try:
            hook_records.open_briefly()
        except StoreGone:
            return True
        return False

    with (
        tempfile.TemporaryDirectory() as home,
        patch.dict(os.environ, {"AGENTIHOOKS_HOME": home}),
        patch.object(config, "store_environ", return_value={config.BACKEND_ENV: "nats", config.URL_ENV: url}),
        patch.object(hook_records, "_settings", return_value=settings),
        patch.object(hook_records, "report", return_value=None),
        patch.object(hook_records, "_unanswered", unanswered),
        patch.object(hook_records, "_opened", getattr(hook_records, "_opened").__wrapped__),
        patch.object(nats, "open_bus", open_bus),
        patch.object(tls_first, "time", SimpleNamespace(time=time.time, monotonic=lambda: now[0])),
    ):
        if not refused() or tls_first.recently(url, hook_records.SILENT_S) or not refused() or len(tried) != 2:
            return False
        unanswered.clear()
        try:
            if hook_records.open_briefly().bus is not bus:
                return False
        except StoreGone:
            return False
        unanswered.clear()
        if not refused() or not tls_first.recently(url, hook_records.SILENT_S):
            return False
        unanswered.clear()
        if not refused() or len(tried) != 4:
            return False
        remaining = tried[1].connect_s
        return (
            [opening.tls_first for opening in tried] == [True, False, True, True]
            and remaining is not None
            and abs(remaining + 0.31 - hook_records.CONNECT_S) < 1e-9
        )
