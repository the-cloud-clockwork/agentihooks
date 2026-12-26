import os
import socket

import pytest


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1"])
def test_no_test_reaches_a_redis_on_its_default_port(host: str) -> None:
    with socket.socket() as probe, pytest.raises(ConnectionRefusedError, match="the test suite refuses"):
        probe.connect((host, 6379))


def test_the_shell_redis_url_never_reaches_a_test_and_no_store_is_open() -> None:
    from scripts.swarm.store import shared_client

    assert "REDIS_URL" not in os.environ
    assert shared_client() is None
