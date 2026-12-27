"""One late client is no server that greets first: the host goes on starting TLS at once."""

import os
import ssl
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.events import tls_first
from scripts.events.config import BusConfig
from scripts.feature_checks import late_client_opening
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

URL = "tls://hub:4222"


class Host:
    """A host whose early handshakes all fail after half a second and whose usual opening takes ``usual_s``."""

    def __init__(self, usual_s: float) -> None:
        self.now, self.usual_s = 0.0, usual_s
        self.tried: list[bool] = []

    def open(self, config: BusConfig) -> str:
        self.tried.append(config.tls_first)
        self.now += 0.5 if config.tls_first else self.usual_s
        if config.tls_first:
            raise ssl.SSLError("wrong version number")
        return "the bus"

    def opened(self) -> str:
        return tls_first.opened(BusConfig(backend="nats", url=URL), self.open)


def host(monkeypatch: pytest.MonkeyPatch, home: Path, usual_s: float) -> Host:
    made = Host(usual_s)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.setattr(tls_first, "time", SimpleNamespace(time=time.time, monotonic=lambda: made.now))
    return made


@pytest.mark.feature("late-client-keeps-fast-opening")
@pytest.mark.parametrize("usual_s", [0.31, 0.9])
def test_a_late_client_does_not_turn_the_fast_opening_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, usual_s: float
) -> None:
    late = host(monkeypatch, tmp_path, usual_s)
    assert [late.opened(), late.opened()] == ["the bus", "the bus"]
    assert late.tried == [True, False, True, False]


@pytest.mark.feature("late-client-keeps-fast-opening")
@pytest.mark.parametrize("usual_s", [0.0, 0.29])
def test_a_server_that_greets_first_is_remembered_for_ten_minutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, usual_s: float
) -> None:
    greeting = host(monkeypatch, tmp_path, usual_s)
    assert [greeting.opened(), greeting.opened()] == ["the bus", "the bus"]
    assert greeting.tried == [True, False, False]
    before = time.time() - 601
    os.utime(tls_first.mark(f"{URL} greets first"), (before, before))
    greeting.opened()
    assert greeting.tried == [True, False, False, True, False]


@pytest.mark.feature("late-client-keeps-fast-opening")
def test_the_registered_check_passes_on_the_opening_as_it_is() -> None:
    assert fresh_proof.CHECKS["late-client-keeps-fast-opening"] is late_client_opening.kept
    assert late_client_opening.kept() is True


@pytest.mark.feature("late-client-keeps-fast-opening")
@pytest.mark.parametrize("held_s", [60.0, 0.0])
def test_the_check_fails_once_every_opening_or_none_is_remembered(
    monkeypatch: pytest.MonkeyPatch, held_s: float
) -> None:
    monkeypatch.setattr(tls_first, "HELD_S", held_s)
    assert late_client_opening.kept() is False
