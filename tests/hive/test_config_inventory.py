import json
import os
import subprocess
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


def _git(root: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t"}
    env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)


@pytest.mark.feature("hive-config-managed-artifacts")
def test_a_profile_the_git_bundle_no_longer_ships_shows_no_difference(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from hooks.context import profile_chain

    home, state, installed = installation
    bundle = Path(installed["bundle"]["path"])
    smith = bundle / "profiles" / "smith"
    smith.mkdir()
    (smith / "CLAUDE.md").write_text("smith")
    _git(bundle, "init", "-q")
    _git(bundle, "add", "-A")
    _git(bundle, "commit", "-qm", "one")
    _git(bundle, "rm", "-rq", "profiles/smith")
    _git(bundle, "commit", "-qm", "drop smith")
    (smith / ".claude" / "agents").mkdir(parents=True)
    role = profile_chain.PACKAGE_ROLES / "zz-role"
    role.mkdir()
    (role / "CLAUDE.md").write_text("role")
    for key, chain in (("smith", ["smith"]), ("anton+smith", ["anton", "smith"]), ("zz-role", ["zz-role"])):
        scoped = state / "profiles" / key / "claude"
        (scoped / "skills").mkdir(parents=True)
        (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": chain}))
    found = collect(home, state, installed)
    assert found["profiles"] == ["anton"]
    assert found["unmanaged"] == []
    assert found["role_installs"] == ["claude zz-role complete"]
    assert found["artifact_errors"] == []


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


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("kind", ["shared_bundle", "user_bundle"])
def test_profile_chains_resolve_rules_from_each_declared_bundle(
    installation: tuple[Path, Path, dict[str, Any]], tmp_path: Path, kind: str
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    root = tmp_path / kind
    profile = root / "profiles" / "overlay"
    (profile / ".claude" / "rules").mkdir(parents=True)
    (profile / "CLAUDE.md").write_text("overlay")
    (profile / ".claude" / "rules" / "overlay.md").write_text("overlay")
    installed[kind] = {"path": str(root)}
    installed["targets"]["global"]["claude"]["profile"] = "anton,overlay"
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == ["global rules missing overlay.md"]
    assert found["profiles"] == ["anton", "overlay"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_a_registered_active_link_supplies_its_profile_and_rules(
    installation: tuple[Path, Path, dict[str, Any]], tmp_path: Path
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    linked = tmp_path / "linked"
    (linked / ".claude" / "rules").mkdir(parents=True)
    (linked / "CLAUDE.md").write_text("linked")
    (linked / ".claude" / "rules" / "linked.md").write_text("linked")
    installed["linked_profiles"] = [{"name": "brain", "path": str(linked)}]
    installed["targets"]["global"]["claude"]["profile"] = "anton,brain"
    assert config_inventory.collect(home, state, installed)["artifact_errors"] == ["global rules missing linked.md"]


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize(
    "artifact",
    [
        "CLAUDE.md",
        "profile.yml",
        ".claude/rules/native.md",
        ".codex/skills/native/SKILL.md",
        ".copilot/agents/native.md",
    ],
)
def test_a_profile_requires_one_real_source_artifact(
    installation: tuple[Path, Path, dict[str, Any]], artifact: str
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    path = Path(installed["bundle"]["path"]) / "profiles" / "other" / artifact
    path.parent.mkdir(parents=True)
    path.write_text("source")
    assert config_inventory.collect(home, state, installed)["profiles"] == ["anton", "other"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_later_source_roots_and_profiles_survive_missing_and_private_entries(
    installation: tuple[Path, Path, dict[str, Any]], tmp_path: Path
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    empty = tmp_path / "empty"
    empty.mkdir()
    root = tmp_path / "later"
    for name in ("_private", "other"):
        profile = root / "profiles" / name
        profile.mkdir(parents=True)
        (profile / "CLAUDE.md").write_text("source")
    installed["bundle"] = {"path": str(empty)}
    installed["user_bundle"] = {"path": str(root)}
    found = config_inventory.collect(home, state, installed)
    assert found["profiles"] == ["other"]
    assert found["unmanaged"] == ["rules shared.md", "skills shared-skill"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_only_installable_rules_and_skill_manifests_are_managed(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    profile = Path(installed["bundle"]["path"]) / "profiles" / "anton" / ".claude"
    for name in ("README.md", "plain.txt"):
        (profile / "rules" / name).write_text("documentation")
    (profile / "rules" / "directory.md").mkdir()
    (profile / "skills" / "empty").mkdir()
    (profile / "skills" / "wrong-case").mkdir()
    (profile / "skills" / "wrong-case" / "skill.md").write_text("wrong case")
    for kind in ("rules", "skills"):
        (home / ".claude" / kind / ".hidden").mkdir()
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == []
    assert found["rules"] == ["shared.md"]
    assert found["skills"] == ["shared-skill"]
    assert found["unmanaged"] == []


@pytest.mark.feature("hive-config-managed-artifacts")
def test_scoped_package_chains_grade_rules_and_do_not_repeat_global_role_links(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from hooks.context import profile_chain
    from scripts.hive import config_inventory

    home, state, installed = installation
    role = profile_chain.PACKAGE_ROLES / "engineer"
    (role / ".claude" / "skills" / "role-skill").mkdir(parents=True)
    (role / ".claude" / "skills" / "role-skill" / "SKILL.md").write_text("skill")
    (role / ".claude" / "rules").mkdir()
    (role / ".claude" / "rules" / "role.md").write_text("rule")
    (role / "CLAUDE.md").write_text("role")
    brain = Path(installed["bundle"]["path"]) / "profiles" / "brain"
    brain.mkdir()
    (brain / "CLAUDE.md").write_text("brain")
    (home / ".claude" / "skills" / "role-skill").symlink_to(role / ".claude" / "skills" / "role-skill")
    scoped = state / "profiles" / "opaque" / "claude"
    (scoped / "skills").mkdir(parents=True)
    (scoped / "skills" / "role-skill").symlink_to(role / ".claude" / "skills" / "role-skill")
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["package:engineer", "brain"]}))
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == ["role claude package:engineer,brain rules missing role.md"]
    assert found["role_installs"] == ["claude package:engineer,brain incomplete"]
    assert found["unmanaged"] == []


@pytest.mark.feature("hive-config-managed-artifacts")
def test_invalid_scopes_do_not_hide_later_copilot_installs(installation: tuple[Path, Path, dict[str, Any]]) -> None:
    from hooks.context import profile_chain
    from scripts.hive import config_inventory

    home, state, installed = installation
    (state / "profiles" / "a" / "alien").mkdir(parents=True)
    (state / "profiles" / "b").mkdir()
    (state / "profiles" / "b" / "claude").write_text("not a home")
    (state / "profiles" / "c" / "claude").mkdir(parents=True)
    role = profile_chain.PACKAGE_ROLES / "engineer"
    role.mkdir()
    (role / "CLAUDE.md").write_text("role")
    scoped = state / "profiles" / "z" / "copilot"
    scoped.mkdir(parents=True)
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["engineer"]}))
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == ["role claude c profile unknown"]
    assert found["role_installs"] == ["copilot engineer complete"]


@pytest.mark.feature("hive-config-managed-artifacts")
def test_global_role_links_are_named_when_no_scoped_install_represents_them(
    installation: tuple[Path, Path, dict[str, Any]],
) -> None:
    from hooks.context import profile_chain
    from scripts.hive import config_inventory

    home, state, installed = installation
    source = profile_chain.PACKAGE_ROLES / "engineer" / ".claude" / "skills" / "role-skill"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("skill")
    (home / ".claude" / "skills" / "role-skill").symlink_to(source)
    found = config_inventory.collect(home, state, installed)
    assert found["role_installs"] == ["global engineer skills role-skill complete"]
    assert found["unmanaged"] == []


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize("profile", [None, 42, ""])
def test_uninstalled_target_profiles_have_an_explicit_state(
    installation: tuple[Path, Path, dict[str, Any]], profile: object
) -> None:
    from scripts.hive import config_inventory

    home, state, installed = installation
    installed["targets"]["global"]["codex"] = {"profile": profile}
    assert config_inventory.collect(home, state, installed)["global_profiles"] == {
        "claude": "anton",
        "codex": "uninstalled",
    }


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize(
    ("snapshot", "expected"),
    [
        ({}, {}),
        ({"global_profiles": {}}, {}),
        (
            {"global_profiles": {"claude": "anton", "codex": "engineer,brain", "copilot": "other"}},
            {"claude": "anton", "codex": "engineer,brain"},
        ),
        ({"global_profiles": {"claude": "", "codex": 42}}, {}),
        ({"global_profiles": {"claude": None, "codex": "default"}}, {"codex": "default"}),
    ],
)
def test_reported_global_profiles_keep_only_available_target_chains(
    snapshot: dict[str, Any], expected: dict[str, str]
) -> None:
    from scripts.hive import config_inventory

    assert config_inventory.reported_profiles(snapshot) == expected


@pytest.mark.feature("hive-config-managed-artifacts")
@pytest.mark.parametrize(
    ("sections", "expected"),
    [
        ((), []),
        (("accounts",), []),
        (("crons",), []),
        (("profiles",), ["global profile unknown", "global source unavailable brain"]),
        (("rules",), ["global profile unknown", "global source unavailable brain", "global rules missing shared.md"]),
        (("skills",), ["global profile unknown", "global source unavailable brain", "role skills missing role-skill"]),
        (("mcp",), ["global profile unknown", "global source unavailable brain"]),
        (("conditions",), ["global profile unknown", "global source unavailable brain"]),
    ],
)
def test_installation_errors_follow_each_selected_artifact_section(
    sections: tuple[str, ...], expected: list[str]
) -> None:
    from scripts.hive import config_inventory

    snapshot = {
        "artifact_errors": [
            "global profile unknown",
            "global source unavailable brain",
            "global rules missing shared.md",
            "role skills missing role-skill",
            "unclassified problem",
        ]
    }
    assert config_inventory.errors(snapshot, sections) == expected
    assert config_inventory.errors({}, sections) == []
