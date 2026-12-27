import faulthandler
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from scripts.ci_lab import scheduler
from scripts.events import nats
from scripts.events.config import BusConfig
from tests.ci_lab import test_scheduler
from tests.ci_lab.test_scheduler import Run
from tests.ci_lab.test_scheduler import lab as _lab
from tests.events import nats_server

lab = _lab


@pytest.mark.feature("lab-control-routes")
@pytest.mark.parametrize("place", [0, 1, 2], ids=["lease-port", "control-port", "metrics-port"])
def test_the_control_port_test_on_the_port_of_a_left_client(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, place: int
) -> None:
    with nats_server.running(tmp_path / "nats") as url:
        bus = nats.open_bus(BusConfig(url=url))
    port = urlsplit(url).port
    assert port is not None
    listen, status = scheduler.listen, test_scheduler._status
    waited: list[bool] = []

    def on_the_dead_port(*args: Any) -> Any:
        ports = [0, 0, 0]
        ports[place] = port
        return listen(*args[:4], (ports[0], ports[1], ports[2]))

    def after_the_client_came(address: str, authorization: str | None) -> int:
        if not waited:
            waited.append(True)
            time.sleep(3)
        return status(address, authorization)

    monkeypatch.setattr(scheduler, "listen", on_the_dead_port)
    monkeypatch.setattr(test_scheduler, "_status", after_the_client_came)
    body = threading.Thread(
        target=test_scheduler.test_listen_serves_the_control_routes_only_on_the_control_port, args=(lab,), daemon=True
    )
    body.start()
    body.join(40)
    hung = body.is_alive()
    with (tmp_path / "stacks").open("w+") as file:
        faulthandler.dump_traceback(file, all_threads=True)
        file.seek(0)
        stacks = file.read()
    bus.close()
    body.join(10)
    freed = not body.is_alive()
    assert waited == [True]
    assert not hung, f"still closing after 40 s; ended once the left client closed: {freed}\n{stacks}"
