import json
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-config-managed-artifacts")]


@pytest.fixture
def installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, Any]]:
    from hooks.context import profile_chain
    from scripts import deps_preflight, install
    from scripts.hive import config_probes

    monkeypatch.setattr(config_probes, "sections", lambda environ: {})
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)

    home = tmp_path / "home"
    state = home / ".agentihooks"
    bundle = tmp_path / "bundle"
    profile = bundle / "profiles" / "anton"
    for folder in (state, profile, tmp_path / "builtins", tmp_path / "roles", tmp_path / "features"):
        folder.mkdir(parents=True)
    (profile / "CLAUDE.md").write_text("profile")
    for root in (profile / ".claude", home / ".claude"):
        (root / "rules").mkdir(parents=True)
        (root / "rules" / "shared.md").write_text("shared")
        (root / "skills" / "shared-skill").mkdir(parents=True)
        (root / "skills" / "shared-skill" / "SKILL.md").write_text("skill")
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", tmp_path / "builtins")
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", tmp_path / "roles")
    monkeypatch.setattr(install, "PACKAGE_FEATURES_DIR", tmp_path / "features")
    installed = {
        "bundle": {"path": str(bundle)},
        "targets": {"global": {"claude": {"profile": "anton", "path": str(home / ".claude")}}},
    }
    return home, state, installed


def collect(home: Path, state: Path, installed: dict[str, Any]) -> dict[str, list[str] | dict[str, str]]:
    from scripts.hive import config

    (state / "state.json").write_text(json.dumps(installed))
    return config.snapshot({}, home, state, [])


@pytest.mark.feature("hive-config-managed-artifacts")
def test_unmanaged_leftovers_are_information_and_do_not_change_global_parity(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:

    home, state, installed = installation
    baseline = collect(home, state, installed)
    (Path(installed["bundle"]["path"]) / "profiles" / "leftover").mkdir()
    (home / ".claude" / "rules" / "local.md").write_text("local")
    (home / ".claude" / "skills" / "local-skill").mkdir()
    found = collect(home, state, installed)
    assert found["profiles"] == baseline["profiles"] == ["anton"]
    assert found["rules"] == baseline["rules"] == ["shared.md"]
    assert found["skills"] == baseline["skills"] == ["shared-skill"]
    assert found["unmanaged"] == ["profiles leftover", "rules local.md", "skills local-skill"]
    assert found["artifact_errors"] == []
    assert str(home) not in json.dumps(found)


@pytest.mark.feature("hive-config-managed-artifacts")
def test_missing_managed_artifact_is_an_installation_failure(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:

    home, state, installed = installation
    (home / ".claude" / "rules" / "shared.md").unlink()
    found = collect(home, state, installed)
    assert found["rules"] == []
    assert found["artifact_errors"] == ["global rules missing shared.md"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_role_skill_output_is_graded_against_its_own_chain(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from hooks.context import profile_chain

    home, state, installed = installation
    role = profile_chain.PACKAGE_ROLES / "engineer"
    source = role / ".claude" / "skills" / "role-skill"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("role skill")
    (role / "CLAUDE.md").write_text("engineer")
    (home / ".claude" / "skills" / "role-skill").symlink_to(source, target_is_directory=True)
    scoped = state / "profiles" / "engineer" / "claude"
    (scoped / "skills").mkdir(parents=True)
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["engineer"]}))
    found = collect(home, state, installed)
    assert found["skills"] == ["shared-skill"]
    assert found["artifact_errors"] == ["role claude engineer skills missing role-skill"]
    (scoped / "skills" / "role-skill").symlink_to(source, target_is_directory=True)
    complete = collect(home, state, installed)
    assert complete["artifact_errors"] == []
    assert complete["role_installs"] == ["claude engineer complete"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_missing_global_install_metadata_is_not_a_complete_inventory(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:

    home, state, installed = installation
    installed.pop("targets")
    assert collect(home, state, installed)["artifact_errors"] == ["global profile unknown"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("legacy", [False, True])
def test_global_profile_reads_ignore_swarm_overrides_and_keep_target_records_separate(
    installation: tuple[Path, Path, dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    legacy: bool,
) -> None:
    home, state, installed = installation
    if legacy:
        installed["targets"]["global"] = {"profile": "anton", "codex": {"profile": "engineer,brain"}}
    else:
        installed["targets"]["global"]["codex"] = {"profile": "engineer,brain"}
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "swarm-only")
    found = collect(home, state, installed)
    assert found["global_profiles"] == {"claude": "anton", "codex": "engineer,brain"}
    assert str(home) not in json.dumps(found)


@pytest.mark.feature("hive-config-managed-artifacts")
def test_unavailable_profile_source_fails_instead_of_grading_an_empty_install(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    home, state, installed = installation
    installed["targets"]["global"]["claude"]["profile"] = "missing"
    assert collect(home, state, installed)["artifact_errors"] == ["global profile missing missing"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("kind", ["bundle", "shared_bundle", "user_bundle"])
def test_declared_bundle_source_must_remain_available(
    installation: tuple[Path, Path, dict[str, Any]],
    tmp_path: Path,
    kind: str,
) -> None:
    home, state, installed = installation
    installed[kind] = {"path": str(tmp_path / "unavailable")}
    assert f"global source {kind} unavailable" in collect(home, state, installed)["artifact_errors"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("has_path", [False, True])
def test_registered_linked_source_must_remain_available_outside_the_active_chain(
    installation: tuple[Path, Path, dict[str, Any]],
    tmp_path: Path,
    has_path: bool,
) -> None:
    home, state, installed = installation
    entry = {"name": "brain"}
    if has_path:
        entry["path"] = str(tmp_path / "missing-linked")
    installed["linked_profiles"] = [entry]
    assert collect(home, state, installed)["artifact_errors"] == ["global source linked profile brain unavailable"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("kind", ["shared_bundle", "user_bundle"])
def test_declared_bundle_layers_grade_their_managed_outputs(
    installation: tuple[Path, Path, dict[str, Any]],
    tmp_path: Path,
    kind: str,
) -> None:
    home, state, installed = installation
    root = tmp_path / kind
    (root / ".claude" / "rules").mkdir(parents=True)
    (root / ".claude" / "rules" / "overlay.md").write_text("overlay")
    installed[kind] = {"path": str(root)}
    assert collect(home, state, installed)["artifact_errors"] == ["global rules missing overlay.md"]
    (home / ".claude" / "rules" / "overlay.md").write_text("overlay")
    assert collect(home, state, installed)["artifact_errors"] == []


@pytest.mark.feature("hive-config-managed-artifacts")
def test_codex_role_output_grades_native_skills_without_requiring_claude_rules(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from hooks.context import profile_chain

    home, state, installed = installation
    profile = Path(installed["bundle"]["path"]) / "profiles" / "anton"
    (profile / ".codex" / "skills" / "native").mkdir(parents=True)
    (profile / ".codex" / "skills" / "native" / "SKILL.md").write_text("native")
    scoped = state / "profiles" / "anton" / "codex"
    (scoped / "skills" / "shared-skill").mkdir(parents=True)
    (scoped / "skills" / "shared-skill" / "SKILL.md").write_text("shared")
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["anton"]}))
    assert collect(home, state, installed)["artifact_errors"] == ["role codex anton skills missing native"]
    (scoped / "skills" / "native").mkdir()
    assert collect(home, state, installed)["artifact_errors"] == ["role codex anton skills missing native"]
    (scoped / "skills" / "native" / "SKILL.md").write_text("native")
    assert collect(home, state, installed)["artifact_errors"] == []
