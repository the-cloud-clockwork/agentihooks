"""The fresh session check that the shared tool server reads skill files in pieces and leaves node packages out."""

import hashlib
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from hooks.mcp import _library
from scripts.feature_checks import mcp_skill_reading
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("mcp-server-memory")
def test_the_registered_check_holds_on_the_reading_as_it_is(tmp_path: Path) -> None:
    assert fresh_proof.CHECKS["mcp-server-skill-reading"] is mcp_skill_reading.read
    assert mcp_skill_reading.read() is True
    assert mcp_skill_reading.probe(tmp_path / "profile") is True


@pytest.mark.feature("mcp-server-memory")
def test_the_check_fails_once_a_skill_file_is_read_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def whole(file: BinaryIO, name: str) -> Any:
        return hashlib.new(name, file.read())

    monkeypatch.setattr(hashlib, "file_digest", whole)
    assert mcp_skill_reading.probe(tmp_path / "profile") is False


@pytest.mark.feature("mcp-server-memory")
def test_the_check_fails_once_node_packages_are_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_library, "PACKAGES", "another-folder")
    assert mcp_skill_reading.probe(tmp_path / "profile") is False


@pytest.mark.feature("mcp-server-memory")
def test_the_check_fails_once_a_changed_file_goes_unnoticed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def always(_: _library.Home) -> bool:
        return True

    monkeypatch.setattr(_library, "_current", always)
    assert mcp_skill_reading.probe(tmp_path / "profile") is False
