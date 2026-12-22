"""Proof only, never lands: how long a hook takes to connect to a server that takes TLS first and to a stock one."""

import statistics
import time
from pathlib import Path

import pytest

from scripts.inbox import hook_records
from tests.inbox.test_hook_connections_nats import settings, tls_url

__all__ = ["tls_url"]


@pytest.mark.parametrize("tls_url", ["handshake first", "greets first"], indirect=True)
def test_times(tls_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    from scripts.events import nats

    for name, value in settings(tls_url, tmp_path).items():
        monkeypatch.setenv(name, value)
    opened, tries = nats.open_bus, list[tuple[bool, float, str]]()

    def timed(config):
        begun = time.perf_counter()
        try:
            bus = opened(config)
        except Exception as error:
            tries.append((config.tls_first, (time.perf_counter() - begun) * 1000, type(error).__name__))
            raise
        tries.append((config.tls_first, (time.perf_counter() - begun) * 1000, "connected"))
        return bus

    monkeypatch.setattr(nats, "open_bus", timed)
    said = []
    for learned in (False, True):
        tries.clear()
        whole, refused = [], []
        for _ in range(20):
            if not learned:
                hook_records._mark(f"{tls_url} greets first").unlink(missing_ok=True)
            hook_records._opened.cache_clear()
            begun = time.perf_counter()
            try:
                hook_records.open_briefly()._bus.close()
                whole.append((time.perf_counter() - begun) * 1000)
            except Exception as error:
                refused.append(repr(error)[:200])
        said.append(
            f"MEASURED {request.node.callspec.id} learned={learned} connected={len(whole)} refused={refused[:2]}"
        )
        kinds = {(first, how) for first, _, how in tries}
        for key in sorted(kinds):
            took = [each for first, each, how in tries if (first, how) == key]
            said.append(
                f"MEASURED   tls_first={key[0]} {key[1]} n={len(took)} median={statistics.median(took):.1f} max={max(took):.1f}"
            )
        if whole:
            said.append(f"MEASURED   whole median={statistics.median(whole):.1f} max={max(whole):.1f}")
    pytest.fail("\n".join(said))
