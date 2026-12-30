import json
from collections import Counter
from pathlib import Path

import pytest

from hooks.doctrine import budget, layers, loader, slicer
from scripts.doctrine.compile import compile
from scripts.swarm.templates import DEFAULT_PROFILES

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "profiles" / "package"
ORIGINALS = Path(__file__).with_name("fixtures") / "role_texts"


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("role", json.loads((ORIGINALS / "original.json").read_text()))
def test_original_role_text_survives_disclosure(role: str) -> None:
    original = json.loads((ORIGINALS / "original.json").read_text())[role]
    profile = PACKAGE / "roles" / role
    start = (profile / "CLAUDE.md").read_text()
    doctrine = loader.load([layers.Layer(f"package:{role}", profile)])
    sections = [section for key, section in doctrine.sections.items() if key.startswith(f"role.package.{role}.")]
    bodies = []
    for number, section in enumerate(sections, 1):
        assert section.id == f"role.package.{role}.{number}"
        assert section.level == "request"
        assert section.roles == (role,)
        assert section.digest and budget.measure("digest", section.digest) is None
        document = doctrine.documents[section.document]
        assert document.path is not None
        bodies.append(slicer.slice(document.path.read_text(), section.heading))
    missing = Counter(line for line in original.splitlines() if line.strip())
    missing.subtract(line for line in "\n".join([start, *bodies]).splitlines() if line.strip())
    assert not +missing
    if role in ("master", "planner"):
        assert sections
        assert "doctrine://role.package." in start


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("seat", ["master", "engineer", "cicd", "planner", "slave"])
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_real_role_compiles_within_budget(seat: str, harness: str) -> None:
    role = DEFAULT_PROFILES[seat] if seat == "slave" else seat
    profile = PACKAGE / "roles" / role
    doctrine = loader.load([layers.Layer("package", PACKAGE), layers.Layer(f"package:{role}", profile)])
    source = profile / "CLAUDE.md"
    compiled = compile(doctrine, [(role, source)], harness)
    assert budget.measure("role", compiled.role) is None
    assert source.read_text() in compiled.role
    for key, section in doctrine.sections.items():
        if key.startswith(f"role.package.{role}."):
            assert f"doctrine://{key}" in compiled.index


@pytest.mark.feature("role-texts-fit")
def test_master_golden_rules_and_quoted_orders_stay_verbatim() -> None:
    master = PACKAGE / "roles" / "master"
    source = master / ".claude" / "rules" / "golden-rules.md"
    assert source.read_bytes() == (ORIGINALS / "master-orders.md").read_bytes()
    start = (master / "CLAUDE.md").read_text()
    assert "golden-rules" in start
    assert "operator" in start.lower()
    assert "Workers stop on the account of a live master at 70% of the week left." in start
