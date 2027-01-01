"""The fresh session check that the address in a doctrine note is listed and answered by the shared server."""

from pathlib import Path

import pytest

from scripts import tool_deps
from scripts.feature_checks import note_address_listed
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("doctrine-note-address")
@pytest.mark.parametrize("address", ["", f"doctrine://{note_address_listed.SECTION}"])
async def test_the_probe_fails_once_the_note_prints_an_address_outside_the_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, address: str
) -> None:
    note_address_listed.write_home(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    if address:
        monkeypatch.setattr(note_address_listed, "noted", lambda: address)
    assert await note_address_listed.probe(tmp_path) is not bool(address)


@pytest.mark.feature("doctrine-note-address")
def test_the_registered_check_reads_the_probe_from_the_servers_python(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof._observe("note-address-listed") is True
    monkeypatch.setattr(tool_deps, "command_python", lambda: Path("/bin/false"))
    assert fresh_proof._observe("note-address-listed") is False
