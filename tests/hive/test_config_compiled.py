import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import config, config_inventory, config_probes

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
def test_recorded_role_sources_do_not_require_skills_added_after_render(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    home, state, installed, scoped = compiled
    from scripts.profiles import binding

    evidence = json.loads((scoped / binding.FILE).read_text())
    evidence.pop("skills")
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
