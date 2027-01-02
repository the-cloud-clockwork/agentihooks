from __future__ import annotations

import importlib
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from hooks.context import tool_matcher
from hooks.doctrine import budget, index
from hooks.doctrine.schema import Doctrine, FrontDoor, KernelEntry, parse
from tests.doctrine.master_world import named


def _compile() -> Callable[..., Any]:
    return importlib.import_module("scripts.doctrine.compile").compile


def _doctrine(tmp_path: Path) -> Doctrine:
    (tmp_path / "template.md").write_text("Template body\n")
    return parse(
        {
            "version": 1,
            "instructions": "Repository instructions",
            "kernel": {"security": {"text": "Keep the security floor."}},
            "sections": {
                "ci.2": {
                    "title": "Deployment",
                    "level": "role",
                    "roles": ["engineer"],
                    "digest": "Deploy through CI.",
                    "text": "MANIFESTO BODY MUST STAY ON DEMAND",
                },
                "ci.3": {
                    "title": "Cluster",
                    "level": "trigger",
                    "digest": "Inspect cluster state first.",
                    "triggers": {"tools": ["bash.kubectl", "mcp__serena"], "paths": ["stacks/**"]},
                },
                "ci.4": {"title": "Reference", "level": "request", "text": "Reference body"},
            },
            "rules": {
                "python": {
                    "level": "trigger",
                    "digest": "Annotate signatures.",
                    "text": "Python rule body",
                    "triggers": {"tools": ["bash.python"], "paths": ["**/*.py"]},
                }
            },
            "templates": {"task": {"path": "template.md"}},
            "front_door": {"kernel": ["security"], "skills": ["worktree"]},
        },
        tmp_path,
    )


@pytest.mark.feature("doctrine-compiler-core")
def test_existing_schema_and_budget_contract(tmp_path: Path) -> None:
    doctrine = _doctrine(tmp_path)
    assert doctrine.sections["ci.2"].digest == "Deploy through CI."
    assert doctrine.sections["ci.3"].paths == ("stacks/**",)
    assert budget.measure("kernel", "k" * 12_000) is None
    assert budget.measure("role", "r" * 4_000) is None
    assert budget.measure("role", "r" * 4_001) is not None


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_repeatable_complete_compiler_contract(tmp_path: Path, harness: str) -> None:
    doctrine = _doctrine(tmp_path)
    roles = [("engineer", "# Parent\nEntire parent source.\n"), ("engineer", "# Engineer\nEntire role source.\n")]
    first = _compile()(doctrine, roles, harness)
    assert asdict(first) == asdict(_compile()(doctrine, roles, harness))
    assert "You are **engineer**" in first.kernel
    assert "Keep the security floor." in first.kernel
    assert "read resource" in first.kernel and "doctrine://" in first.kernel
    assert first.index in first.kernel
    assert "MANIFESTO BODY" not in first.kernel
    assert "Deploy through CI." not in first.kernel
    assert all(text in first.role for _, text in roles)
    assert "Deploy through CI." in first.role
    assert budget.measure("kernel", first.kernel) is None
    assert budget.measure("role", first.role) is None
    assert len(first.index) <= 2_500
    assert first.front_door == FrontDoor(kernel=("security",), skills=("worktree",))
    assert set(first.path_rules) == {"python"}
    assert first.triggers["ci.3"].paths == ("stacks/**",)
    assert "**/*.py" in first.path_rules["python"]
    assert "Python rule body" in first.path_rules["python"]
    assert first.instructions_files["task"] == "Template body\n"
    assert "Repository instructions" in first.instructions_files.values()


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("level", ["always", "role", "request"])
def test_nontrigger_manifesto_path_sections_keep_their_native_rule(tmp_path: Path, harness: str, level: str) -> None:
    doctrine = parse(
        {
            "version": 1,
            "sections": {
                "scoped": {
                    "title": "Scoped instructions",
                    "level": level,
                    "digest": "Apply the scoped instructions.",
                    "text": "Scoped manifesto body.",
                    "paths": ["src/**"],
                }
            },
        },
        tmp_path,
    )
    compiled = _compile()(doctrine, [("engineer", "Role")], harness)
    assert "scoped" not in compiled.triggers
    assert "src/**" in compiled.path_rules["scoped"]
    assert "Scoped manifesto body." in compiled.path_rules["scoped"]


@pytest.mark.feature("doctrine-compiler-core")
def test_index_covers_all_deferred_ids_with_when_and_uri(tmp_path: Path) -> None:
    result = _compile()(_doctrine(tmp_path), [("engineer", "Role")], "claude")
    doctrine = _doctrine(tmp_path)
    assert result.index == index.build([*doctrine.sections.values(), *doctrine.rules.values()])
    rows = result.index.splitlines()
    for document, title, name, when, uri in (
        ("ci", "ci", "2", "told below", "doctrine://ci/…"),
        ("ci", "ci", "3", "before its tool or file", "doctrine://ci/…"),
        ("ci", "ci", "4", "on request", "doctrine://ci/…"),
        ("python", "python", "", "before its tool or file", "doctrine://python"),
    ):
        row = next(row for row in rows if row.startswith(f"{document} — "))
        assert f" — {title} — " in row
        assert (f"{when}: {name}" if name else when) in row
        assert row.endswith(f"→ {uri}")
        assert named(result.index)[uri.replace("…", name)] == when
    assert "MANIFESTO BODY" not in result.index


WHEN_TO_READ = (
    "A row only names a document: read it before you say what a rule holds, what to do or what is allowed, "
    "or do or refuse a request."
)


@pytest.mark.feature("compiled-start-says-when-to-read")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_compiled_start_says_when_to_read_right_before_its_index(tmp_path: Path, harness: str) -> None:
    compiled = _compile()(_doctrine(tmp_path), [("engineer", "Role")], harness)
    assert compiled.kernel.count(WHEN_TO_READ) == 1
    assert f"{WHEN_TO_READ}\n\n{compiled.index}\n\n" in compiled.kernel
    assert WHEN_TO_READ not in compiled.index


@pytest.mark.feature("compiled-start-says-when-to-read")
def test_a_compiled_start_with_nothing_on_demand_says_nothing_of_reading(tmp_path: Path) -> None:
    doctrine = parse({"version": 1, "kernel": {"security": {"text": "Keep the security floor."}}}, tmp_path)
    compiled = _compile()(doctrine, [("engineer", "Role")], "claude")
    assert compiled.index == ""
    assert WHEN_TO_READ not in compiled.kernel


@pytest.mark.feature("doctrine-compiler-core")
def test_trigger_rows_preserve_matcher_tokens_and_conditions(tmp_path: Path) -> None:
    result = _compile()(_doctrine(tmp_path), [("engineer", "Role")], "codex")
    trigger = result.triggers["ci.3"]
    assert trigger.tools == ("bash.kubectl", "mcp__serena")
    assert trigger.paths == ("stacks/**",)
    assert trigger.digest == "Inspect cluster state first."
    for row in result.triggers.values():
        for token in row.tools:
            tool_matcher.parse(token)


@pytest.mark.feature("doctrine-compiler-core")
def test_layer_then_id_order_and_last_override(tmp_path: Path) -> None:
    first = parse({"version": 1, "kernel": {"z": {"text": "OLD"}, "b": {"text": "B"}}}, tmp_path)
    second = parse({"version": 1, "kernel": {"z": {"text": "Z"}, "a": {"text": "A"}}}, tmp_path)
    result = _compile()([first, second], [("engineer", "Role")], "claude")
    assert "OLD" not in result.kernel
    assert result.kernel.index("\n\nB\n\n") < result.kernel.index("\n\nA\n\n") < result.kernel.index("\n\nZ\n\n")
    reordered = Doctrine(kernel=dict(reversed(list(second.kernel.items()))))
    assert result == _compile()([first, reordered], [("engineer", "Role")], "claude")


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("kind", ["kernel", "sections", "rules", "templates"])
def test_merged_loader_preserves_winning_layer_order(tmp_path: Path, kind: str) -> None:
    import yaml

    from hooks.doctrine import layers, loader

    selected = []
    for name, identifiers in (("first", ("z", "shared")), ("last", ("a", "shared"))):
        root = tmp_path / name
        root.mkdir()
        entries = {}
        for identifier in identifiers:
            text = f"{name}:{identifier}"
            entries[identifier] = {
                "kernel": {"text": text},
                "sections": {"level": "role", "digest": text},
                "rules": {
                    "level": "trigger",
                    "digest": text,
                    "triggers": {"tools": ["bash.python"], "paths": ["**/*.py"]},
                },
                "templates": {"path": f"{identifier}.md"},
            }[kind]
            (root / f"{identifier}.md").write_text(text)
        (root / "doctrine.yaml").write_text(yaml.safe_dump({"version": 1, kind: entries}))
        selected.append(layers.Layer(name, root))
    merged = loader.load(selected)
    compiled = _compile()(merged, [("engineer", "Role")], "claude")
    if kind in ("kernel", "sections"):
        text = compiled.kernel if kind == "kernel" else compiled.role
        assert "first:shared" not in text
        assert text.index("first:z") < text.index("last:a") < text.index("last:shared")
    elif kind == "rules":
        assert list(compiled.path_rules) == ["z", "a", "shared"]
        assert list(compiled.triggers) == ["z", "a", "shared"]
    else:
        assert list(compiled.instructions_files) == ["z", "a", "shared"]
        assert compiled.instructions_files["shared"] == "last:shared"
    if kind in ("sections", "rules"):
        assert compiled.index.index("z —") < compiled.index.index("a —") < compiled.index.index("shared —")
    assert compiled == _compile()(loader.load(selected), [("engineer", "Role")], "claude")


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("kind", ["kernel", "role", "index"])
def test_oversize_complete_inputs_are_rejected(tmp_path: Path, kind: str) -> None:
    doctrine = Doctrine()
    role = "Role"
    if kind == "kernel":
        doctrine = Doctrine(kernel={"large": KernelEntry("large", "k" * 12_000)})
    elif kind == "role":
        role = "r" * 4_001
    else:
        doctrine = parse(
            {"version": 1, "sections": {f"reference-{n}": {"title": "Reference"} for n in range(80)}}, tmp_path
        )
    with pytest.raises(ValueError, match=kind):
        _compile()(doctrine, [("engineer", role)], "claude")


@pytest.mark.feature("doctrine-compiler-core")
def test_role_files_and_unicode_budget_are_preserved(tmp_path: Path) -> None:
    role = tmp_path / "CLAUDE.md"
    body = "# Engineer\n\nDo the whole task.\n"
    role.write_text(body)
    result = _compile()(Doctrine(), [("engineer", role)], "claude")
    assert body in result.role
    with pytest.raises(ValueError, match="role budget exceeded: 4002 > 4000; sources: engineer=4002"):
        _compile()(Doctrine(), [("engineer", "🛰" * 2_001)], "claude")


@pytest.mark.feature("doctrine-compiler-core")
def test_role_selection_keeps_only_applicable_digests(tmp_path: Path) -> None:
    result = _compile()(_doctrine(tmp_path), [("master", "Master source")], "claude")
    assert "Deploy through CI." not in result.role
    assert "doctrine://ci/2" not in named(result.index)
    assert "doctrine://ci/4" in named(result.index)


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("value,expected", [(None, False), ("off", False), ("on", True)])
def test_disclosure_environment_default_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None, expected: bool
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_DISCLOSURE", raising=False)
    if value is not None:
        (tmp_path / ".env").write_text(f"AGENTIHOOKS_DISCLOSURE={value}\n")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    output = subprocess.check_output(
        [sys.executable, "-c", "from hooks.config import AGENTIHOOKS_DISCLOSURE; print(AGENTIHOOKS_DISCLOSURE)"],
        env=dict(os.environ),
        text=True,
    )
    assert output.strip() == str(expected)


@pytest.mark.feature("doctrine-compiler-core")
def test_disclosure_process_environment_overrides_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("AGENTIHOOKS_DISCLOSURE=on\n")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_DISCLOSURE", "off")
    output = subprocess.check_output(
        [sys.executable, "-c", "from hooks.config import AGENTIHOOKS_DISCLOSURE; print(AGENTIHOOKS_DISCLOSURE)"],
        env=dict(os.environ),
        text=True,
    )
    assert output.strip() == "False"


@pytest.mark.feature("doctrine-compiler-core")
def test_installer_resolver_respects_profile_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from scripts.profiles import native

    resolve = getattr(native, "_resolve_disclosure")
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", False, raising=False)
    assert resolve() is False
    (tmp_path / "profile.yml").write_text("disclosure: on\n")
    assert resolve([("engineer", tmp_path)]) is True
    (tmp_path / "profile.yml").write_text("disclosure: off\n")
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    assert resolve([("engineer", tmp_path)]) is False


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("on", [False, True])
def test_installer_resolver_keeps_the_value_for_a_list_of_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from hooks import config
    from scripts.profiles import native

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", on)
    (tmp_path / "profile.yml").write_text("disclosure:\n  skills: [handoff]\n")
    assert getattr(native, "_resolve_disclosure")([("engineer", tmp_path)]) is on


@pytest.mark.feature("doctrine-compiler-core")
def test_installer_resolver_chain_and_invalid_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.doctrine.schema import DoctrineError
    from scripts.profiles import native

    resolve = getattr(native, "_resolve_disclosure")
    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    first, last = tmp_path / "first", tmp_path / "last"
    first.mkdir()
    last.mkdir()
    dirs = [("first", first), ("last", last)]
    assert resolve(dirs) is True
    (first / "profile.yml").write_text("disclosure: off\n")
    assert resolve(dirs) is False
    (last / "profile.yml").write_text("disclosure: on\n")
    assert resolve(dirs) is True
    (last / "profile.yml").write_text("disclosure: sometimes\n")
    with pytest.raises(DoctrineError, match="disclosure"):
        resolve(dirs)


@pytest.mark.feature("doctrine-compiler-core")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_real_package_doctrine_contract(harness: str) -> None:
    from hooks.doctrine import layers, loader

    package = Path(__file__).resolve().parents[2] / "profiles" / "package"
    doctrine = loader.load([layers.Layer("package", package)])
    compiled = _compile()(doctrine, [("engineer", "Role")], harness)
    assert compiled == _compile()(doctrine, [("engineer", "Role")], harness)
    assert budget.measure("kernel", compiled.kernel) is None
    assert budget.measure("role", compiled.role) is None
    assert len(compiled.index) <= 2500
    addresses = named(compiled.index)
    for section in doctrine.sections.values():
        document, name = index.split(section, doctrine.documents)
        assert f"doctrine://{document}/{name}" in addresses
    assert "<!-- manifesto:" not in compiled.kernel
    for trigger in compiled.triggers.values():
        assert all(tool_matcher.parse(token) for token in trigger.tools)


@pytest.mark.feature("doctrine-compiler-core")
def test_real_master_compiles_within_role_budget() -> None:
    from hooks.doctrine import layers, loader

    package = Path(__file__).resolve().parents[2] / "profiles" / "package"
    profile = package / "roles" / "master"
    source = profile / "CLAUDE.md"
    doctrine = loader.load([layers.Layer("package", package), layers.Layer("package:master", profile)])
    compiled = _compile()(doctrine, [("master", source)], "claude")
    assert budget.measure("role", compiled.role) is None
    assert source.read_text() in compiled.role


@pytest.mark.feature("engineer-disclosure-rollout")
@pytest.mark.parametrize("environment", [False, True])
@pytest.mark.parametrize("inherited", ["on", "off"])
def test_nearer_mapping_restores_its_environment_without_changing_inheritance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment: bool, inherited: str
) -> None:
    from hooks import config
    from scripts.profiles import native

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", environment)
    engineer = tmp_path / "engineer"
    frontend = tmp_path / "frontend"
    engineer.mkdir()
    frontend.mkdir()
    (engineer / "profile.yml").write_text(f"disclosure: {inherited}\n")
    dirs = [("engineer", engineer), ("frontend", frontend)]
    resolve = getattr(native, "_resolve_disclosure")
    assert resolve(dirs) is (inherited == "on")
    (frontend / "profile.yml").write_text("name: frontend\n")
    assert resolve(dirs) is (inherited == "on")
    (frontend / "profile.yml").write_text("disclosure:\n  skills: [handoff]\n")
    assert resolve(dirs) is environment
