import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-config-managed-artifacts")]

RULES = ("shared.md", "deferred.md")
SKILLS = ("front-skill", "deferred-skill")


def _write_skill(folder: Path, name: str) -> Path:
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text("skill")
    return folder / name


@pytest.fixture
def on_demand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, Any]]:
    from hooks.context import profile_chain
    from scripts import deps_preflight, install
    from scripts.hive import config_probes
    from scripts.profiles import doctrine

    monkeypatch.setattr(config_probes, "sections", lambda environ: {})
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    home, bundle = tmp_path / "home", tmp_path / "bundle"
    source = bundle / "profiles" / "anton"
    claude = home / ".claude"
    builtins, roles, features = tmp_path / "builtins", tmp_path / "roles", tmp_path / "features"
    for folder in (home / ".agentihooks", source / ".claude" / "rules", claude, builtins, roles, features):
        folder.mkdir(parents=True)
    (source / "CLAUDE.md").write_text("profile")
    docs: list[doctrine.Doc] = []
    placed: dict[str, str] = {}
    for name, place in zip(RULES, ("start", "demand"), strict=True):
        (source / ".claude" / "rules" / name).write_text(name)
        key = f"rule/{Path(name).stem}"
        docs.append(doctrine.Doc(key, key, name, name))
        placed[key] = place
    for name, place in zip(SKILLS, ("front", "demand"), strict=True):
        key = f"skill/{name}"
        docs.append(doctrine.Doc(key, key, name, "skill", _write_skill(source / ".claude" / "skills", name)))
        placed[key] = place
    _write_skill(claude / "skills", "front-skill")
    doctrine.write(claude, doctrine.Plan([], docs, placed, {}, {}))
    (claude / "CLAUDE.md").write_text("<!-- doctrine: rule/shared -->\nshared.md\n")
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", builtins)
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", roles)
    monkeypatch.setattr(install, "PACKAGE_FEATURES_DIR", features)
    installed = {
        "bundle": {"path": str(bundle)},
        "targets": {"global": {"claude": {"profile": "anton", "path": str(claude)}}},
    }
    return home, installed


def _collect(home: Path, installed: dict[str, Any]) -> dict[str, Any]:
    from scripts.hive import config

    state = home / ".agentihooks"
    (state / "state.json").write_text(json.dumps(installed))
    return config.snapshot({}, home, state, [])


@pytest.mark.feature("hive-config-managed-artifacts")
def test_rules_and_skills_kept_on_demand_count_as_present(on_demand: tuple[Path, dict[str, Any]]) -> None:
    found = _collect(*on_demand)

    assert found["rules"] == sorted(RULES)
    assert found["skills"] == sorted(SKILLS)
    assert found["artifact_errors"] == []


@pytest.mark.feature("hive-config-managed-artifacts")
def test_a_rule_the_on_demand_folder_lacks_is_still_missing(on_demand: tuple[Path, dict[str, Any]]) -> None:
    home, installed = on_demand
    index = home / ".claude" / "doctrine" / "index.json"
    record = json.loads(index.read_text())
    next(row for row in record["docs"] if row["id"] == "rule/deferred")["id"] = "rule/other"
    index.write_text(json.dumps(record))

    found = _collect(home, installed)

    assert found["rules"] == ["shared.md"]
    assert found["artifact_errors"] == ["global rules missing deferred.md"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_a_start_rule_the_persona_lost_is_missing(on_demand: tuple[Path, dict[str, Any]]) -> None:
    home, installed = on_demand
    (home / ".claude" / "CLAUDE.md").write_text("other text")

    found = _collect(home, installed)

    assert found["rules"] == ["deferred.md"]
    assert found["artifact_errors"] == ["global rules missing shared.md"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("damage", ["text", "index"])
def test_a_damaged_on_demand_folder_keeps_no_rule(on_demand: tuple[Path, dict[str, Any]], damage: str) -> None:
    home, installed = on_demand
    kept = home / ".claude" / "doctrine"
    if damage == "text":
        (kept / "docs" / "001.md").unlink()
    else:
        (kept / "index.json").write_text("{")

    found = _collect(home, installed)

    assert found["rules"] == []
    assert found["artifact_errors"] == ["global rules missing deferred.md", "global rules missing shared.md"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize(
    ("name", "folder"), [("front-skill", "skills"), ("deferred-skill", "doctrine/skills")], ids=["front", "deferred"]
)
def test_a_skill_with_no_manifest_in_its_own_place_is_missing(
    on_demand: tuple[Path, dict[str, Any]], name: str, folder: str
) -> None:
    home, installed = on_demand
    (home / ".claude" / folder / name / "SKILL.md").unlink()

    found = _collect(home, installed)

    assert name not in found["skills"]
    assert found["artifact_errors"] == [f"global skills missing {name}"]
