import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import config, config_inventory, config_probes, config_roles

pytestmark = pytest.mark.unit
FEATURE = "hive-compiled-inventory"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def compiled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, Any], Path]:
    from hooks.context import profile_chain
    from scripts import install
    from scripts.profiles import binding, sources

    home = tmp_path / "home"
    state = home / ".agentihooks"
    bundle = tmp_path / "bundle"
    profile = bundle / "profiles" / "engineer"
    rules = profile / ".claude" / "rules"
    skills = profile / ".claude" / "skills" / "original"
    rules.mkdir(parents=True)
    skills.mkdir(parents=True)
    (profile / "CLAUDE.md").write_text("Engineer")
    (rules / "compiled.md").write_text("Compiled rule")
    (skills / "SKILL.md").write_text("Original skill")
    git(bundle, "init")
    git(bundle, "add", ".")
    git(bundle, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Original")
    scoped = state / "profiles" / "engineer" / "claude"
    (scoped / "skills").mkdir(parents=True)
    (scoped / "skills" / "original").symlink_to(skills, target_is_directory=True)
    (scoped / "CLAUDE.md").write_text("Engineer\n<!-- rule: compiled.md (rule) -->\nCompiled rule")
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["engineer"]}))
    manifest = [sources.row("doctrine", profile / "CLAUDE.md"), sources.row("rule", rules / "compiled.md")]
    (scoped.parent / "claude.sources.json").write_text(json.dumps(manifest))
    binding.write(scoped, "engineer", "claude")
    (home / ".claude").mkdir()
    (home / ".claude" / "rules").symlink_to(rules, target_is_directory=True)
    (home / ".claude" / "skills").symlink_to(skills.parent, target_is_directory=True)
    for name in ("BUILT_IN_PROFILES", "PACKAGE_ROLES"):
        monkeypatch.setattr(profile_chain, name, tmp_path / name)
    monkeypatch.setattr(install, "PACKAGE_FEATURES_DIR", tmp_path / "features")
    installed = {
        "bundle": {"path": str(bundle)},
        "targets": {"global": {"claude": {"profile": "engineer"}}},
    }
    return home, state, installed, scoped


@pytest.mark.feature("hive-compiled-inventory")
def test_compiled_roles_require_binding_evidence_instead_of_loose_rules(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    home, state, installed, scoped = compiled
    found = config_inventory.collect(home, state, installed)
    assert not (scoped / "rules").exists()
    assert found["artifact_errors"] == []
    assert found["role_installs"] == ["claude engineer complete"]
    assert found["rules"] == ["compiled.md"]


@pytest.mark.feature("hive-compiled-inventory")
def test_recorded_skill_requirements_detect_output_omitted_during_render(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    from scripts.profiles import binding

    _, _, _, scoped = compiled
    binding.write(scoped, "engineer", "claude", ("omitted", "original"))
    errors, stale = config_roles.grade(scoped, "claude engineer")
    assert errors == ["role claude engineer skills missing omitted"]
    assert not stale


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("operand", ["CLAUDE.md", "../claude.sources.json", ".agentihooks-binding.json"])
def test_broken_compiled_evidence_fails_even_when_names_match(
    compiled: tuple[Path, Path, dict[str, Any], Path], operand: str
) -> None:
    from scripts.profiles import binding

    home, state, installed, scoped = compiled
    target = scoped / (binding.FILE if operand == ".agentihooks-binding.json" else operand)
    target.write_text("changed")
    found = config_inventory.collect(home, state, installed)
    assert any("compiled" in error for error in config.failures(found, ("rules",)))


@pytest.mark.feature("hive-compiled-inventory")
def test_compiled_persona_without_either_evidence_file_fails(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    from scripts.profiles import binding

    home, state, installed, scoped = compiled
    (scoped / binding.FILE).unlink()
    (scoped.parent / "claude.sources.json").unlink()
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == ["role claude engineer compiled profile evidence invalid"]


@pytest.mark.feature("hive-compiled-inventory")
def test_recorded_role_sources_do_not_require_skills_added_after_render(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    home, state, installed, scoped = compiled
    from scripts.profiles import binding

    evidence = json.loads((scoped / binding.FILE).read_text())
    evidence.pop("skills", None)
    (scoped / binding.FILE).write_text(json.dumps(evidence))
    bundle = Path(installed["bundle"]["path"])
    later = bundle / "profiles" / "engineer" / ".claude" / "skills" / "later"
    later.mkdir()
    (later / "SKILL.md").write_text("Later skill")
    git(bundle, "add", ".")
    git(bundle, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Later")
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == []
    assert found["skills"] == ["later", "original"]
    assert any("stale" in role for role in found["role_installs"])
    (scoped / "skills" / "original").unlink()
    broken = config_inventory.collect(home, state, installed)
    assert "role claude engineer skills missing original" in broken["artifact_errors"]
    assert not any("missing later" in error for error in broken["artifact_errors"])


@pytest.mark.feature("hive-compiled-inventory")
def test_pinned_role_sources_are_stale_against_the_current_global_bundle(
    compiled: tuple[Path, Path, dict[str, Any], Path], tmp_path: Path
) -> None:
    import shutil

    from scripts.profiles import binding

    home, state, installed, scoped = compiled
    bundle = Path(installed["bundle"]["path"])
    pinned = tmp_path / "pinned" / "bundle"
    shutil.copytree(bundle, pinned)
    manifest = scoped.parent / "claude.sources.json"
    rows = json.loads(manifest.read_text())
    for row in rows:
        row["locator"]["repo"] = str(pinned)
    manifest.write_text(json.dumps(rows))
    binding.write(scoped, "engineer", "claude")
    (bundle / "later.md").write_text("Later revision")
    git(bundle, "add", ".")
    git(bundle, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Later")
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == []
    assert found["role_installs"] == ["claude engineer stale"]


@pytest.mark.feature("hive-compiled-inventory")
def test_missing_original_skill_and_global_rule_still_fail(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    home, state, installed, scoped = compiled
    (scoped / "skills" / "original").unlink()
    (home / ".claude" / "rules").unlink()
    (home / ".claude" / "rules").mkdir()
    found = config_inventory.collect(home, state, installed)
    assert "role claude engineer skills missing original" in found["artifact_errors"]
    assert "global rules missing compiled.md" in found["artifact_errors"]


@pytest.mark.feature("hive-compiled-inventory")
def test_required_installed_foreign_mcp_names_keep_their_ownership(
    compiled: tuple[Path, Path, dict[str, Any], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import deps_preflight

    home, state, installed, _ = compiled
    installed.update(managed_mcp_servers=["agentihooks"], foreign_mcp_servers=["brain", "unrelated"])
    before = json.dumps(installed)
    (state / "state.json").write_text(before)
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"agentihooks": {}, "brain": {}, "unrelated": {}}}))
    (Path(installed["bundle"]["path"]) / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"brain": {}, "absent": {}}})
    )
    monkeypatch.setattr(config_probes, "sections", lambda environ: {})
    monkeypatch.setattr(deps_preflight, "manifest_path", lambda: None)
    found = config.snapshot({}, home, state, [])
    assert found["mcp"] == ["agentihooks", "brain"]
    assert (state / "state.json").read_text() == before
    assert config.differences({"mcp": ["agentihooks", "brain"]}, found, ("mcp",)) == []
    assert config.differences({"mcp": ["absent"]}, found, ("mcp",))[0] == "mcp missing absent"


@pytest.mark.feature("hive-compiled-inventory")
def test_failed_probe_keeps_redacted_diagnostics_outside_parity_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host

    sentinel = "fixture-value"
    monkeypatch.setattr(herdr_host, "binary", lambda: "/bin/herdr")

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if argv[1] == "--version":
            return subprocess.CompletedProcess(argv, 0, "herdr 1.0", "")
        return subprocess.CompletedProcess(argv, 7, "", f"terminal server refused {sentinel}")

    monkeypatch.setattr(config_probes, "_run", run)
    monkeypatch.setattr(config_probes, "PROBES", {"herdr": config_probes.herdr})
    monkeypatch.setattr(config_probes, "RUNNING", {})
    found: Any = config_probes.sections({"API_TOKEN": sentinel})
    assert found["herdr"] == ["server=silent", "version=1.0"]
    assert "exit 7" in found["probe_errors"]["herdr"]
    assert "terminal server refused" in found["probe_errors"]["herdr"]
    assert sentinel not in json.dumps(found)
    changed_diagnostic = {**found, "probe_errors": {"herdr": "another failure"}}
    assert config.differences(found, changed_diagnostic, ("herdr",)) == []
    assert any("terminal server refused" in error for error in config.failures(found, ("herdr",)))


@pytest.mark.feature("hive-compiled-inventory")
def test_unhealthy_snapshot_refreshes_early_and_returns_to_healthy_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fakeredis

    from scripts.hive import registry

    redis: Any = fakeredis.FakeRedis(decode_responses=True)
    answers = iter([{"herdr": ["server=silent"]}, {"herdr": ["server=answers"]}])
    calls: list[int] = []

    def snapshot(*args: Any) -> dict[str, Any]:
        calls.append(1)
        return next(answers)

    monkeypatch.setattr(config, "snapshot", snapshot)
    config.publish(redis, "probe", [])
    key = f"{registry.key('probe')}:config"
    assert redis.ttl(key) <= 120
    config.publish(redis, "probe", [])
    assert len(calls) == 1
    redis.expire(key, config.REFRESH_SECONDS)
    config.publish(redis, "probe", [])
    assert len(calls) == 2
    assert redis.ttl(key) > config.REFRESH_SECONDS + 120
    config.publish(redis, "probe", [])
    assert len(calls) == 2


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("damage", ["empty manifest", "loose rules", "unavailable revision", "wrong identity"])
def test_compiled_roles_fail_closed_on_invalid_recorded_evidence(
    compiled: tuple[Path, Path, dict[str, Any], Path], damage: str
) -> None:
    from scripts.profiles import binding

    _, _, _, scoped = compiled
    if damage == "empty manifest":
        (scoped.parent / "claude.sources.json").write_text("[]")
        binding.write(scoped, "engineer", "claude")
    elif damage == "loose rules":
        (scoped / "rules").mkdir()
    else:
        evidence = json.loads((scoped / binding.FILE).read_text())
        evidence.pop("skills", None)
        if damage == "wrong identity":
            evidence["profile"] = "another"
        else:
            evidence["revisions"] = {repo: "unavailable" for repo in evidence["revisions"]}
        (scoped / binding.FILE).write_text(json.dumps(evidence))
    errors, stale = config_roles.grade(scoped, "claude engineer")
    assert errors
    assert not stale


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_legacy_recorded_manifest_checks_package_and_native_skills(tmp_path: Path, target: str) -> None:
    from hooks.context import profile_chain
    from scripts.profiles import binding, sources

    profile = tmp_path / "package" / "roles" / "engineer"
    profile.mkdir(parents=True)
    (profile / "CLAUDE.md").write_text("Engineer")
    rows = [sources.row("doctrine", profile / "CLAUDE.md")]
    original = profile / ".claude" / "skills" / "original"
    original.mkdir(parents=True)
    (original / "SKILL.md").write_text("Original skill")
    scoped = tmp_path / "state" / "profiles" / "engineer" / target
    (scoped / "skills").mkdir(parents=True)
    (scoped / "skills" / "original").symlink_to(original, target_is_directory=True)
    (scoped / binding.PERSONAS[target]).write_text("Compiled engineer")
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps({"chain": ["engineer"]}))
    (scoped.parent / f"{target}.sources.json").write_text(json.dumps(rows))
    binding.write(scoped, "engineer", target)
    later = original.parent / "later"
    later.mkdir()
    (later / "SKILL.md").write_text("Later skill")
    notes: list[str] = []
    errors, stale = config_roles.grade(scoped, f"{target} engineer", notes=notes)
    assert errors == []
    assert stale
    assert notes == ["legacy package skill inventory unavailable"]
    report = config_inventory.collect(tmp_path / "global", tmp_path / "state", {})
    assert report["role_installs"] == [f"{target} engineer stale (legacy package skill inventory unavailable)"]
    (original / "SKILL.md").unlink()
    errors, stale = config_roles.grade(scoped, f"{target} engineer")
    assert errors == [f"role {target} engineer skills missing original"]
    assert stale


@pytest.mark.feature("hive-compiled-inventory")
def test_failed_exception_diagnostics_are_bounded_and_hide_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(environ: object) -> list[str]:
        raise RuntimeError("/home/example/socket refused " + "x" * 500)

    monkeypatch.setattr(config_probes, "PROBES", {"gws": broken})
    monkeypatch.setattr(config_probes, "RUNNING", {})
    found: Any = config_probes.sections({})
    message = found["probe_errors"]["gws"]
    assert found["gws"] == ["unknown"]
    assert message.startswith("RuntimeError: [path] refused ")
    assert len(message) == 300
    assert "/home/example" not in message
    assert config.failures(found, ("mcp",)) == []


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize(
    "state", ["unknown", "server=silent", "lookup=unreachable", "lookup=refused", "login=signed out"]
)
def test_each_unhealthy_probe_state_uses_the_short_cache(state: str) -> None:
    assert config.unhealthy({"herdr": [state]})
    assert not config.unhealthy({"herdr": ["server=answers", "version=1.0"]})


@pytest.mark.feature("hive-compiled-inventory")
def test_a_long_cached_failure_is_refreshed_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    from scripts.hive import registry

    redis: Any = fakeredis.FakeRedis(decode_responses=True)
    key = f"{registry.key('probe')}:config"
    redis.set(key, json.dumps({"herdr": ["unknown"]}), ex=config.TTL_SECONDS)
    monkeypatch.setattr(config, "snapshot", lambda *args: {"herdr": ["server=answers"]})
    config.publish(redis, "probe", [])
    assert config.read(redis, "probe") == {"herdr": ["server=answers"]}
    assert redis.ttl(key) > 120
