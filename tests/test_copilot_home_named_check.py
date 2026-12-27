"""The fresh session check that a Copilot install names its home and the shared server lists that home to it."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _library
from scripts.feature_checks import copilot_home_named
from scripts.profiles import installed_servers
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("brain-server-installed-home")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["copilot-home-named"] is copilot_home_named.read
    assert copilot_home_named.read() is True


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize(
    ("owner", "name", "broken", "expected"),
    [
        (_library, "caller_root", None, True),
        (installed_servers, "finish", lambda _target: None, False),
        (_library, "caller_root", lambda: None, False),
        (_library, "caller_root", lambda: Path.home() / ".copilot", False),
    ],
)
def test_the_check_fails_once_the_home_is_not_named_or_is_shown_to_a_caller_that_names_none(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, broken: Callable[..., Any] | None, expected: bool
) -> None:
    if broken is not None:
        monkeypatch.setattr(owner, name, broken)
    assert copilot_home_named.played(Path.home()) is expected


@pytest.mark.feature("brain-server-installed-home")
def test_the_check_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    assert copilot_home_named.played(tmp_path / "elsewhere") is False
    assert not (Path.home() / ".copilot" / "mcp-config.json").exists()
