import subprocess
import sys
from typing import Any

import pytest

from scripts.events import factory
from scripts.events.config import BusConfig

pytestmark = pytest.mark.unit


def opened(config: BusConfig) -> Any:
    return "opened", config


@pytest.mark.parametrize("backend", ["memory", "nats"])
def test_each_shipped_backend_opens_through_its_own_module(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    monkeypatch.setattr(f"scripts.events.{backend}.open_bus", opened)
    config = BusConfig(backend=backend)
    assert set(factory.BACKENDS) == {"memory", "nats"}
    assert factory.open_bus(config) == ("opened", config)


def test_open_bus_picks_the_backend_named_by_the_bus_setting() -> None:
    config = BusConfig.from_environ({"AGENTIHOOKS_BUS": "fake"})
    assert factory.open_bus(config, {"fake": opened}) == ("opened", config)


def test_open_bus_imports_only_the_chosen_backend() -> None:
    code = (
        "import sys\nfrom scripts.events import config, factory\n"
        "held = {'scripts.events.memory', 'scripts.events.nats'}\n"
        "assert not held & set(sys.modules)\n"
        "factory.open_bus(config.BusConfig(backend='memory')).close()\n"
        "assert held & set(sys.modules) == {'scripts.events.memory'}\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_open_bus_defaults_to_the_shipped_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(factory.BACKENDS, "fake", opened)
    config = BusConfig(backend="fake")
    assert factory.open_bus(config) == ("opened", config)


def test_open_bus_refuses_an_unknown_backend() -> None:
    with pytest.raises(ValueError, match=r"^unknown bus backend 'kafka'; known: memory, nats$"):
        factory.open_bus(BusConfig(backend="kafka"), {"nats": opened, "memory": opened})
