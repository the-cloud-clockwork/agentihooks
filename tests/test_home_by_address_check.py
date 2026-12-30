"""The fresh session check that the shared MCP server serves each profile home its own content by address."""

from pathlib import Path

import pytest

from scripts import tool_deps
from scripts.feature_checks import home_by_address
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-disclosure-caller-isolation")
@pytest.mark.parametrize("one_home_for_all", [False, True])
async def test_the_probe_fails_once_a_caller_gets_anything_but_its_own_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, one_home_for_all: bool
) -> None:
    from hooks.mcp import _library

    if one_home_for_all:
        shared = home_by_address._write(tmp_path / "first", "first")
        monkeypatch.setattr(_library, "caller_root", lambda: shared)
    assert await home_by_address.probe() is not one_home_for_all


@pytest.mark.feature("mcp-disclosure-caller-isolation")
async def test_the_probe_fails_without_the_canonical_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving import doctrine

    monkeypatch.setattr(doctrine, "entries", lambda _home: ())
    assert await home_by_address.probe() is False


@pytest.mark.feature("mcp-disclosure-caller-isolation")
def test_the_registered_check_reads_the_probe_from_the_servers_python(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof._observe("home-served-by-address") is True
    monkeypatch.setattr(tool_deps, "command_python", lambda: Path("/bin/false"))
    assert fresh_proof._observe("home-served-by-address") is False
