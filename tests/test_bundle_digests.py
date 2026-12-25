"""The fresh session check that a session's own home holds a digest for every bundle section it loads."""

import json
from pathlib import Path

import pytest
import yaml

from scripts.profiles import doctrine, render, sources
from scripts.swarm import fresh_proof
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.profiles.test_doctrine_sidecar import _render
from tests.test_profile_render import _commit
from tests.test_profile_render import world as world

OWNED = (
    "shared/baseline",
    "shared/security",
    "shared/iconography",
    "rule/bundle-rule",
    "rule/python-files",
    "rule/credentials",
    "rule/eng-bundle-rule",
    "profile/dc-base/response-style",
    "profile/dc-base/fleet",
    "profile/engineer/preamble",
    "ANTON-CORE-CI-MANIFESTO#preamble",
    "ANTON-CORE-CI-MANIFESTO#2",
    "ANTON-CORE-CI-MANIFESTO#2.1",
    "ANTON-CORE-CI-MANIFESTO#5",
)


def digested_home(root: Path, bundle: Path) -> Path:
    """Write a home that loads one manifesto of the bundle and holds its digest."""
    home, key = root / "engineer" / "claude", "ANTON-PLATFORM-SETUP"
    files = {f"{key}#preamble": "doctrine/docs/000.md"}
    docs = [
        {"id": name, "group": key, "description": "", "place": "demand", "file": file} for name, file in files.items()
    ]
    section = {"digest": "What it holds.", "triggers": [], "enforcements": [], "assets": {}}
    sidecar = {"instructions": "", "sections": dict.fromkeys(files, section)}
    record = {"home": str(home), "aliases": {}, "load": {"role": [0, 0]}, "docs": docs, "sidecar": sidecar}
    (home / "doctrine" / "docs").mkdir(parents=True)
    (home / "doctrine" / "docs" / "000.md").write_text("Setup.\n")
    (home / "doctrine" / "index.json").write_text(json.dumps(record))
    (home / "CLAUDE.md").write_text("Persona.\n")
    row = {"locator": {"repo": str(bundle.resolve()), "path": f"manifestos/{key}.md"}}
    sources.write(sources.path("engineer", "claude", root), [row])
    return home


def _sidecar(**digests: str) -> str:
    sections = {key: {"digest": digests.get(key, f"What {key} holds.")} for key in OWNED}
    return yaml.safe_dump({"version": 1, "sections": {key: row for key, row in sections.items() if row["digest"]}})


@pytest.mark.feature("bundle-doctrine-digested-home")
@pytest.mark.parametrize(
    ("digests", "passes"),
    [
        ({}, True),
        ({"rule/credentials": "d" * 400}, True),
        ({"rule/credentials": "d" * 401}, False),
        *(({key: ""}, False) for key in ("shared/security", "rule/eng-bundle-rule", "profile/dc-base/fleet")),
        ({"ANTON-CORE-CI-MANIFESTO#2.1": ""}, False),
    ],
)
def test_the_check_fails_once_a_bundle_section_of_the_home_has_no_digest_or_a_long_one(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, digests: dict[str, str], passes: bool
) -> None:
    home = _render(doctrine_world, _sidecar(**digests))
    assert "rule/pkg-rule" in {row["id"] for row in doctrine.record(home)["docs"]}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert fresh_proof.CHECKS["bundle-doctrine-digested"]() is passes


@pytest.mark.feature("bundle-doctrine-digested-home")
def test_the_check_fails_on_a_doctrine_fault_and_without_a_home(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_render(doctrine_world, _sidecar())))
    assert fresh_proof.CHECKS["bundle-doctrine-digested"]() is True
    rule = doctrine_world["bundle"] / ".claude" / "rules" / "credentials.md"
    rule.write_text(f"{rule.read_text()}\n`nobody_ships_guard.py` holds this.\n")
    _commit(doctrine_world["bundle"], "name a guard nobody ships")
    faulty = render.render_claude("engineer")
    assert faulty is not None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(faulty))
    assert fresh_proof.CHECKS["bundle-doctrine-digested"]() is False
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "none"))
    assert fresh_proof.CHECKS["bundle-doctrine-digested"]() is False
