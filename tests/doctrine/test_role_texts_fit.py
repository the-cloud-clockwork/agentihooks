import json
import re
from pathlib import Path

import pytest

from hooks.doctrine import budget, gate, layers, loader, slicer
from scripts.doctrine.compile import compile
from scripts.swarm.templates import DEFAULT_PROFILES

PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
ORIGINALS = Path(__file__).with_name("fixtures") / "role_texts"
ROLES: dict[str, str] = json.loads((ORIGINALS / "original.json").read_text())


def _plain(text: str) -> str:
    return " ".join(re.sub(r"(?m)^#+ |^- ", "", text).split())


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?m)^(?=#|- )|\n[ \t]*\n|(?<=[.:;])\s+", text)
    return [part for part in map(_plain, parts) if part]


def _layers(role: str) -> list[layers.Layer]:
    return [layers.Layer("package", PACKAGE), layers.Layer(f"package:{role}", PACKAGE / "roles" / role)]


def _sections(role: str) -> dict[str, str]:
    doctrine = loader.load(_layers(role)[1:])
    found: dict[str, str] = {}
    for key, section in doctrine.sections.items():
        if not section.document:
            continue
        assert key.startswith(f"role.{role}.")
        assert section.level == "request"
        assert section.roles == (role,)
        assert section.digest and budget.measure("digest", section.digest) is None
        document = doctrine.documents[section.document]
        assert document.path is not None
        found[key] = slicer.slice(document.path.read_text(), key.removeprefix(f"{section.document}."))
    return found


def _listed(index: str, key: str) -> bool:
    document, _, number = key.rpartition(".")
    rows = [line for line in index.splitlines() if line.startswith(f"{document} — ")]
    return any(number in row.partition("on request: ")[2].split() for row in rows)


@pytest.mark.feature("role-texts-fit")
def test_a_text_is_compared_sentence_by_sentence() -> None:
    old = "- Hold the queue. Read the board:\n  every hour.\n\n## Hives\n\n- Keep each hive\n  running."
    assert _sentences(old) == ["Hold the queue.", "Read the board:", "every hour.", "Hives", "Keep each hive running."]


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("role", ROLES)
def test_every_sentence_of_the_old_role_text_stands_in_the_start_or_a_section(role: str) -> None:
    start, sections = (PACKAGE / "roles" / role / "CLAUDE.md").read_text(), _sections(role)
    held = _plain("\n\n".join([start, *sections.values()]))
    assert [sentence for sentence in _sentences(ROLES[role]) if sentence not in held] == []
    assert [key for key in sections if f"doctrine://{key}" not in start] == []


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("seat", ["master", "engineer", "cicd", "planner", "slave"])
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_package_role_compiles_within_the_limit(seat: str, harness: str) -> None:
    role = DEFAULT_PROFILES[seat] if seat == "slave" else seat
    source = PACKAGE / "roles" / role / "CLAUDE.md"
    compiled = compile(loader.load(_layers(role)), [(role, source)], harness)
    assert source.read_text() in compiled.role
    assert budget.measure("role", compiled.role) is None
    assert [key for key in _sections(role) if not _listed(compiled.index, key)] == []


@pytest.mark.feature("role-texts-fit")
@pytest.mark.parametrize("role", ["master", "planner"])
def test_the_doctrine_check_finds_nothing_in_the_role_sections(role: str) -> None:
    chain = _layers(role)
    found = gate.check(loader.load(chain), chain)
    assert _sections(role)
    assert [finding for finding in found if finding.where.startswith(("role.", "rule/golden"))] == []


@pytest.mark.feature("role-texts-fit")
def test_the_golden_rules_and_the_floors_stay_whole_and_are_named_at_the_start() -> None:
    master = PACKAGE / "roles" / "master"
    golden = (master / ".claude" / "rules" / "golden-rules.md").read_bytes()
    assert golden == (ORIGINALS / "master-orders.md").read_bytes()
    start = _plain((master / "CLAUDE.md").read_text())
    for held in (
        "doctrine://rule/golden-rules",
        "the operator's quoted orders",
        "You never edit code or config files in a repository, commit, merge or claim a task",
        "Never write to the operator first: answer only what he writes.",
        "never on a pool token.",
        "Workers stop on the account of a live master at 70% of the week left.",
        "no agent weakens that line without the operator's own words.",
    ):
        assert held in start
