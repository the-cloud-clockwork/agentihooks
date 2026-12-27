import os
from typing import Any

from nats.aio.client import Client

OPENED: list[tuple[Any, str, str]] = []
_connect = Client.connect


async def connect(self: Any, servers: Any = "", *args: Any, **kwargs: Any) -> None:
    OPENED.append((self, os.environ.get("PYTEST_CURRENT_TEST", "no test"), str(servers)))
    await _connect(self, servers, *args, **kwargs)


Client.connect = connect


def pytest_sessionfinish(session: Any) -> None:
    worker = os.environ.get("PYTEST_XDIST_WORKER", "controller")
    left = [(test, url) for client, test, url in OPENED if not client.is_closed]
    lines = [f"PROBE {worker} opened {len(OPENED)} nats clients, left {len(left)} open"]
    lines += [f"PROBE {worker} left open: {url} by {test}" for test, url in left]
    os.write(2, ("\n" + "\n".join(lines) + "\n").encode())


def pytest_generate_tests(metafunc: Any) -> None:
    times = {
        "test_listen_serves_the_control_routes_only_on_the_control_port": 50,
        "test_the_control_port_test_on_the_port_of_a_left_client": 5,
    }.get(metafunc.function.__name__)
    if times:
        metafunc.fixturenames.append("again")
        metafunc.parametrize("again", range(times))
