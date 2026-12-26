from typing import Any

import pytest

from scripts.hive import auth, server
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("join-answer-own-bus-check")
def test_the_check_fails_once_the_answer_or_the_member_loses_the_stacks_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["join-answer-own-bus"]
    assert check()

    whole, written = server._granted, auth.env_text

    def without(field: str) -> Any:
        return lambda *args: {name: value for name, value in whole(*args).items() if name != field}

    for field in ("bus_url", "swarm_store", "bus_bind"):
        with monkeypatch.context() as lost:
            lost.setattr(server, "_granted", without(field))
            assert not check()
    with monkeypatch.context() as leaked:
        leaked.setattr(
            server, "_granted", lambda *args: {**whole(*args), "bus_url": server.os.environ["AGENTIHOOKS_BUS_URL"]}
        )
        assert not check()
    with monkeypatch.context() as unwritten:
        unwritten.setattr(
            auth, "env_text", lambda *args: written(*args).replace("AGENTIHOOKS_SWARM_STORE=records\n", "")
        )
        assert not check()
    assert check()
