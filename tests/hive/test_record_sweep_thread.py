import threading
from typing import Any

import pytest

from scripts.hive import cli

pytestmark = [pytest.mark.unit, pytest.mark.feature("swarm-record-sweep")]


@pytest.mark.parametrize(("backend", "swept"), [("memory", False), ("nats", True)])
def test_the_endpoint_sweeps_the_login_records_only_with_a_nats_login(
    monkeypatch: pytest.MonkeyPatch, backend: str, swept: bool
) -> None:
    from scripts.inbox import record_sweep

    ran = threading.Event()

    class Noted:
        def __init__(self, opened: Any) -> None:
            assert opened is record_sweep.login_sweepers

        def keep_running(self, stop: threading.Event) -> None:
            assert not stop.is_set()
            ran.set()

    monkeypatch.setattr(record_sweep, "Sweeps", Noted)
    monkeypatch.setenv("AGENTIHOOKS_BUS", backend)
    cli._sweep_logins()  # pyright: ignore[reportPrivateUsage]
    assert ran.wait(5 if swept else 0) is swept
