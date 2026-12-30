import json
import subprocess
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import config, config_inventory, config_probes, config_roles
from tests.hive.test_config_compiled import compiled as compiled
from tests.hive.test_config_compiled import git
from tests.test_profile_render import world as world

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("layer", ["bundle", "shared_bundle", "user_bundle", "linked"])
@pytest.mark.parametrize("first", ["{}", "{"])
def test_mcp_declarations_follow_every_layer_and_native_install_path(
    compiled: tuple[Path, Path, dict[str, Any], Path], tmp_path: Path, layer: str, first: str
) -> None:
    home, _, installed, _ = compiled
    root = Path(installed["bundle"]["path"]) if layer == "bundle" else tmp_path / layer
    profile = root / "profiles" / "scoped"
    profile.mkdir(parents=True)
    (profile / "CLAUDE.md").write_text("Scoped")
    if layer == "linked":
        installed["linked_profiles"] = [{"name": "scoped", "path": str(profile)}]
    elif layer != "bundle":
        installed[layer] = {"path": str(root)}
    installed["targets"]["global"]["claude"]["profile"] = "scoped"
    source = profile / ".claude" / ".mcp.json"
    source.parent.mkdir()
    source.write_text(json.dumps({"mcpServers": {"required": {}}}))
    (home / ".claude.json").write_text(first)
    (home / ".claude" / ".mcp.json").write_text(json.dumps({"mcpServers": {"required": {}, "foreign": {}}}))
    installed["foreign_mcp_servers"] = ["required", "foreign"]
    assert config_inventory.mcp(home, installed) == ["required"]


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("remaining", [121, 150, 179])
def test_a_failed_probe_refreshes_above_the_short_interval(monkeypatch: pytest.MonkeyPatch, remaining: int) -> None:
    from scripts.hive import registry
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    key = f"{registry.key('probe')}:config"
    redis.set(key, json.dumps({"probe_errors": {"herdr": "failed"}}), ex=remaining)
    monkeypatch.setattr(config, "snapshot", lambda *args: {"herdr": ["server=answers"]})
    assert config.unhealthy({"probe_errors": {"herdr": "failed"}})
    config.publish(redis, "probe", [])
    assert config.read(redis, "probe") == {"herdr": ["server=answers"]}
    assert redis.ttl(key) > 180


@pytest.mark.feature("hive-compiled-inventory")
def test_probe_diagnostics_keep_timeout_names_and_redaction_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import herdr_host

    monkeypatch.setattr(herdr_host, "binary", lambda: "/bin/herdr")

    def run(argv: list[str], environ: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if argv[1] == "--version":
            return subprocess.CompletedProcess(argv, 0, "herdr 1.0", "")
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr(config_probes, "_run", run)
    monkeypatch.setattr(config_probes, "PROBES", {"herdr": config_probes.herdr})
    monkeypatch.setattr(config_probes, "RUNNING", {})
    found = config_probes.sections({})
    assert found["herdr"] == ["server=silent", "version=1.0"]
    assert found["probe_errors"] == {"herdr": "terminal server timeout"}


@pytest.mark.feature("hive-compiled-inventory")
def test_probe_redaction_handles_case_empty_values_and_both_windows_drive_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(environ: object) -> list[str]:
        raise RuntimeError("fixture-value public c:\\Users\\operator\\socket D:\\Private\\socket")

    monkeypatch.setattr(config_probes, "PROBES", {"gws": broken})
    monkeypatch.setattr(config_probes, "RUNNING", {})
    found = config_probes.sections({"aPi_tOkEn": "fixture-value", "LABEL": "public", "EMPTY_TOKEN": ""})
    assert found["probe_errors"] == {"gws": "RuntimeError: [redacted] public [path] [path]"}


@pytest.mark.feature("hive-compiled-inventory")
def test_unfinished_probe_publishes_the_deadline_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    class Hung:
        def __init__(self, target: Callable[..., None], args: tuple[Any, ...], daemon: bool) -> None:
            self.args = args

        def start(self) -> None:
            pass

        def join(self, timeout: float) -> None:
            pass

    monkeypatch.setattr(config_probes, "threading", types.SimpleNamespace(Thread=Hung))
    monkeypatch.setattr(config_probes, "PROBES", {"gws": lambda environ: ["late"]})
    monkeypatch.setattr(config_probes, "RUNNING", {})
    monkeypatch.setattr(config_probes, "SECTIONS_TIMEOUT_S", 0)
    assert config_probes.sections({}) == {"gws": ["unknown"], "probe_errors": {"gws": "probe deadline exceeded"}}


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("left", ["binding", "manifest"])
def test_either_remaining_evidence_file_keeps_the_compiled_failure(
    compiled: tuple[Path, Path, dict[str, Any], Path], left: str
) -> None:
    from scripts.profiles import binding

    home, state, installed, scoped = compiled
    (scoped / "CLAUDE.md").unlink()
    if left == "binding":
        (scoped.parent / "claude.sources.json").unlink()
    else:
        (scoped / binding.FILE).unlink()
    found = config_inventory.collect(home, state, installed)
    assert found["artifact_errors"] == ["role claude engineer compiled profile evidence invalid"]
    assert found["role_installs"] == ["claude engineer incomplete"]


@pytest.mark.feature("hive-compiled-inventory")
def test_recorded_rule_roots_exclude_nested_manifests_and_readme_files(
    compiled: tuple[Path, Path, dict[str, Any], Path],
) -> None:
    from scripts.profiles import binding

    _, _, installed, scoped = compiled
    bundle = Path(installed["bundle"]["path"])
    root = bundle / "profiles" / "engineer" / ".claude" / "skills"
    (root / "original" / "README.md").write_text("Readme")
    nested = root / "parent" / "nested"
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text("Nested")
    git(bundle, "add", ".")
    git(bundle, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Extra files")
    manifest = scoped.parent / "claude.sources.json"
    rows = [row for row in json.loads(manifest.read_text()) if row["layer"] == "rule"]
    manifest.write_text(json.dumps(rows))
    binding.write(scoped, "engineer", "claude")
    (scoped / "skills" / "original").unlink()
    errors, stale = config_roles.grade(scoped, "claude engineer")
    assert errors == ["role claude engineer skills missing original"]
    assert not stale


@pytest.mark.feature("hive-compiled-inventory")
def test_recorded_git_reads_are_bounded_and_scoped_to_skill_sources(
    compiled: tuple[Path, Path, dict[str, Any], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, scoped = compiled
    execute = config_roles.subprocess.run
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return execute(argv, **kwargs)

    monkeypatch.setattr(config_roles.subprocess, "run", run)
    assert config_roles.grade(scoped, "claude engineer") == ([], False)
    assert calls
    assert all(options["timeout"] == 5 for _, options in calls)
    tree = next(argv for argv, _ in calls if "ls-tree" in argv)
    assert "--" in tree
    assert tree[-1] == "profiles/engineer/.claude/skills"


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("damage", ["locator", "revisions", "revision", "null revision", "loose rules"])
def test_missing_recorded_source_metadata_fails_closed(
    compiled: tuple[Path, Path, dict[str, Any], Path], damage: str
) -> None:
    from scripts.profiles import binding

    _, _, _, scoped = compiled
    manifest = scoped.parent / "claude.sources.json"
    if damage == "locator":
        rows = json.loads(manifest.read_text())
        rows[0]["locator"].pop("repo")
        manifest.write_text(json.dumps(rows))
        binding.write(scoped, "engineer", "claude")
    elif damage == "loose rules":
        (scoped / "rules").mkdir()
    else:
        data = json.loads((scoped / binding.FILE).read_text())
        if damage == "revisions":
            data.pop("revisions")
        elif damage == "revision":
            data["revisions"] = {}
        else:
            data["revisions"] = {repo: None for repo in data["revisions"]}
        (scoped / binding.FILE).write_text(json.dumps(data))
    expected = "rules directory unexpected" if damage == "loose rules" else "compiled profile evidence invalid"
    assert config_roles.grade(scoped, "claude engineer") == ([f"role claude engineer {expected}"], False)


@pytest.mark.feature("profile-rendered-homes-compiled")
@pytest.mark.parametrize("on", [False, True])
def test_a_rules_folder_passes_only_in_a_home_compiled_with_the_switch_on(
    compiled: tuple[Path, Path, dict[str, Any], Path], on: bool
) -> None:
    from hooks.context import profile_chain

    _, _, _, scoped = compiled
    (scoped / "rules").mkdir()
    stamp = {"chain": ["engineer"], **({"compiled": True} if on else {})}
    (scoped / profile_chain.RENDER_STAMP).write_text(json.dumps(stamp))
    expected = [] if on else ["role claude engineer rules directory unexpected"]
    assert config_roles.grade(scoped, "claude engineer") == (expected, False)


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_rendered_binding_records_the_source_skill_requirements(world: dict[str, Any], target: str) -> None:
    from scripts.profiles import binding, render

    out = render.render_claude("rb-role") if target == "claude" else render.render_codex("rb-role")
    assert out is not None
    package = world["install"].PACKAGE_FEATURES_DIR / "skills"
    expected = {path.name for path in package.iterdir() if (path / "SKILL.md").is_file()}
    assert binding.inspect(out, "rb-role", target)["skills"] == sorted(expected | {"role-skill", "bundle-skill"})


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.parametrize("layout", ["claude rule", "package rule"])
def test_legacy_recorded_rule_sources_require_original_and_native_skills(
    tmp_path: Path, target: str, layout: str
) -> None:
    from scripts.profiles import binding, sources

    bundle = tmp_path / "bundle"
    profile = bundle / "profiles" / "engineer"
    rules = profile / ".claude" / "rules" if layout == "claude rule" else profile / "rules"
    rules.mkdir(parents=True)
    source = rules / "compiled.md"
    source.write_text("Compiled rule")
    original = rules.parent / "skills" / "original"
    original.mkdir(parents=True)
    (original / "SKILL.md").write_text("Original skill")
    expected = ["original"]
    if target == "codex" and layout == "claude rule":
        native = profile / ".codex" / "skills" / "native"
        native.mkdir(parents=True)
        (native / "SKILL.md").write_text("Native skill")
        expected.insert(0, "native")
    git(bundle, "init")
    git(bundle, "add", ".")
    git(bundle, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Original")
    scoped = tmp_path / "state" / "profiles" / "engineer" / target
    (scoped / "skills").mkdir(parents=True)
    (scoped / binding.PERSONAS[target]).write_text("Compiled engineer")
    (scoped.parent / f"{target}.sources.json").write_text(json.dumps([sources.row("rule", source)]))
    binding.write(scoped, "engineer", target)
    record = scoped / binding.FILE
    data = json.loads(record.read_text())
    data.pop("skills", None)
    record.write_text(json.dumps(data))
    assert config_roles.grade(scoped, f"{target} engineer") == (
        [f"role {target} engineer skills missing {name}" for name in expected],
        False,
    )


@pytest.mark.feature("hive-compiled-inventory")
@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("mount", ["directory", "dangling symlink"])
def test_package_manifest_validates_incomplete_mounted_skills_without_false_staleness(
    tmp_path: Path, recorded: bool, mount: str
) -> None:
    from scripts.profiles import binding, sources

    profile = tmp_path / "package" / "engineer"
    profile.mkdir(parents=True)
    source = profile / "CLAUDE.md"
    source.write_text("Engineer")
    scoped = tmp_path / "state" / "profiles" / "engineer" / "claude"
    (scoped / "skills").mkdir(parents=True)
    mounted = scoped / "skills" / "original"
    if mount == "directory":
        mounted.mkdir()
    else:
        mounted.symlink_to(tmp_path / "missing", target_is_directory=True)
    (scoped / binding.PERSONAS["claude"]).write_text("Compiled engineer")
    (scoped.parent / "claude.sources.json").write_text(json.dumps([sources.row("doctrine", source)]))
    binding.write(scoped, "engineer", "claude", ("original",) if recorded else None)
    notes: list[str] = []
    assert config_roles.grade(scoped, "claude engineer", notes=notes) == (
        ["role claude engineer skills missing original"],
        not recorded,
    )
    assert notes == ([] if recorded else ["legacy package skill inventory unavailable"])


@pytest.mark.feature("hive-compiled-inventory")
def test_role_inventory_preserves_each_source_notice(
    compiled: tuple[Path, Path, dict[str, Any], Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, state, installed, _ = compiled

    def grade(role: Path, label: str, current: tuple[Path, ...], notes: list[str]) -> tuple[list[str], bool]:
        notes.extend(["first", "second"])
        return [], True

    monkeypatch.setattr(config_roles, "grade", grade)
    assert config_inventory.collect(home, state, installed)["role_installs"] == [
        "claude engineer stale (first; second)"
    ]
