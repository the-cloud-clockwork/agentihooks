import json
from collections.abc import Callable, Iterator, Mapping
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from hooks.connectors import discovery
from hooks.targets import emitter
from scripts.profiles import doctrine
from tests.mcp_homes import write_home

Homes = Callable[..., Path]
Install = Callable[..., None]


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Connectors are made once per process: each test makes its own."""
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", "")
    discovery.load.cache_clear()
    emitter.drain_blocks()
    yield
    discovery.load.cache_clear()
    emitter.drain_blocks()


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Offer connectors as the entry points of an installed package, beside those of agentihooks itself and no other."""

    offered = discovery.entry_points(group=discovery.GROUP)
    installed_points = [point for point in offered if point.module.startswith("hooks.")]

    def offer(**connectors: object) -> None:
        points = [EntryPoint(name.replace("_", "-"), f"made.{name}:it", discovery.GROUP) for name in connectors]
        made = {point.name: connectors[point.name.replace("-", "_")] for point in points}
        monkeypatch.setattr(
            discovery, "entry_points", lambda group: [*installed_points, *points] if group == discovery.GROUP else []
        )
        real = EntryPoint.load
        monkeypatch.setattr(
            EntryPoint, "load", lambda point: (lambda: made[point.name]) if point.name in made else real(point)
        )

    return offer


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Homes:
    """This session's profile home, naming these connectors."""

    def write(connectors: Mapping[str, Mapping[str, int]] | None = None, target: str = "claude") -> Path:
        root = write_home(tmp_path / "profile-home", {"rule/one": "text"}, role="engineer")
        index = root / doctrine.DIR / doctrine.INDEX
        record = json.loads(index.read_text())
        del record["connectors"]
        index.write_text(json.dumps(record | ({"connectors": connectors} if connectors else {})))
        for name in doctrine.HOMES:
            monkeypatch.setenv(name, str(root))
        monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
        return root

    return write
