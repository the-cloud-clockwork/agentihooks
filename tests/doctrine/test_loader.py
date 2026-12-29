from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import is_dataclass
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from hooks.doctrine import cite, layers, loader, schema

pytestmark = pytest.mark.feature("doctrine-core-loader")


def _core(name: str) -> ModuleType:
    return {"cite": cite, "layers": layers, "loader": loader, "schema": schema}[name]


def _write(root: Path, data: dict[str, object]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "doctrine.yaml").write_text(yaml.safe_dump({"version": 1, **data}))


@pytest.mark.feature("doctrine-core-loader")
def test_schema_records_are_dataclasses() -> None:
    schema = _core("schema")
    for name in ("Doctrine", "Document", "Section", "KernelEntry", "RuleEntry", "TemplateEntry", "FrontDoor"):
        assert is_dataclass(getattr(schema, name))


@pytest.mark.feature("doctrine-core-loader")
def test_document_cite_names_resolve_registered_ids(tmp_path: Path) -> None:
    for name in ("dev", "delivery"):
        (tmp_path / f"{name}.md").write_text("# Manifesto\n")
    found = schema.parse(
        {
            "version": 1,
            "documents": {
                "dev": {"file": "dev.md", "cite": "Development Manifesto"},
                "shipping": {"file": "delivery.md", "cite": "Delivery Requirements"},
            },
        },
        tmp_path,
    )
    assert found.documents["dev"].file == tmp_path / "dev.md"
    assert found.documents["dev"].cite == "Development Manifesto"
    assert cite.resolve("Development Manifesto §4.4", found) == "dev.4.4"
    assert cite.resolve("Delivery Requirements §8.2", found) == "shipping.8.2"


@pytest.mark.feature("doctrine-core-loader")
@pytest.mark.parametrize(
    ("citation", "identifier"),
    [
        ("Development Manifesto §4.4", "dev.4.4"),
        ("Delivery Requirements §8.2", "delivery.8.2"),
    ],
)
def test_builtin_document_cite_names(citation: str, identifier: str) -> None:
    assert cite.resolve(citation) == identifier


@pytest.mark.feature("doctrine-core-loader")
def test_section_human_version_and_supersedes_are_preserved(tmp_path: Path) -> None:
    data = yaml.safe_load("version: 1\nsections:\n  ci.3.1:\n    version: 2026-10-15\n    supersedes: [ci.3]\n")
    found = schema.parse(data, tmp_path).sections["ci.3.1"]
    assert found.version == "2026-10-15"
    assert found.supersedes == ("ci.3",)


@pytest.mark.feature("doctrine-core-loader")
def test_original_disclosure_and_enforcement_spellings(tmp_path: Path) -> None:
    found = schema.parse(
        {
            "version": 1,
            "sections": {
                "ci.3.1": {
                    "disclosure": "trigger",
                    "digest": "Use a worktree",
                    "enforced_by": ["branch_guard"],
                }
            },
        },
        tmp_path,
    ).sections["ci.3.1"]
    assert found.disclosure == found.level == "trigger"
    assert found.enforced_by == found.enforcements == ("branch_guard",)


@pytest.mark.feature("doctrine-core-loader")
def test_kernel_source_heading_and_disclosure_are_preserved(tmp_path: Path) -> None:
    (tmp_path / "persona.md").write_text("## Response Persona\nUse the fleet doctrine.\n")
    found = schema.parse(
        {
            "version": 1,
            "kernel": {
                "kernel.persona": {
                    "file": "persona.md",
                    "heading": "Response Persona",
                    "disclosure": "always",
                }
            },
        },
        tmp_path,
    ).kernel["kernel.persona"]
    assert found.file == found.path == tmp_path / "persona.md"
    assert found.heading == "Response Persona"
    assert found.disclosure == "always"


@pytest.mark.feature("doctrine-core-loader")
def test_template_kind_is_preserved(tmp_path: Path) -> None:
    (tmp_path / "handoff.md").write_text("Handoff\n")
    found = schema.parse(
        {
            "version": 1,
            "templates": {
                "template.handoff": {
                    "path": "handoff.md",
                    "kind": "handoff",
                }
            },
        },
        tmp_path,
    ).templates["template.handoff"]
    assert found.kind == "handoff"


@pytest.mark.feature("doctrine-core-loader")
def test_original_skills_front_door_retains_role_scopes(tmp_path: Path) -> None:
    found = schema.parse(
        {
            "version": 1,
            "skills": {
                "front_door": [
                    {"name": "dev-cycle", "roles": ["engineer", "qa", "planner"]},
                    {"name": "worktree"},
                    {"name": "handoff"},
                ]
            },
        },
        tmp_path,
    ).front_door
    assert found.skills == ("dev-cycle", "worktree", "handoff")
    assert found.skill_roles == {"dev-cycle": ("engineer", "qa", "planner"), "worktree": (), "handoff": ()}


@pytest.mark.feature("doctrine-core-loader")
def test_original_sequence_entries_load_through_profile_sidecar(tmp_path: Path) -> None:
    from scripts.profiles import sidecar

    for name in ("ci.md", "persona.md", "python.md", "handoff.md"):
        (tmp_path / name).write_text("## 3.1 Worktree Doctrine\nUse a worktree.\n")
    _write(
        tmp_path,
        {
            "documents": {"ci": {"file": "ci.md", "cite": "CI Manifesto"}},
            "sections": [
                {
                    "id": "ci.3.1",
                    "heading": "3.1",
                    "title": "Worktree Doctrine",
                    "disclosure": "trigger",
                    "digest": "Use a worktree",
                    "triggers": {"tools": ["bash.git"]},
                }
            ],
            "kernel": [
                {"id": "kernel.persona", "file": "persona.md", "heading": "Response Persona", "disclosure": "always"}
            ],
            "rules": [{"id": "rule.python-files", "file": "python.md", "disclosure": "trigger", "paths": ["**/*.py"]}],
            "templates": [{"id": "template.handoff", "file": "handoff.md", "kind": "handoff"}],
            "skills": {"front_door": [{"name": "worktree"}]},
        },
    )
    found = loader.load([layers.Layer("package", tmp_path)])
    assert found.sections["ci.3.1"].heading == "3.1"
    assert found.rules["rule.python-files"].paths == ("**/*.py",)
    assert found.rules["rule.python-files"].disclosure == "trigger"
    assert found.templates["template.handoff"].file == tmp_path / "handoff.md"
    assert sidecar.load(tmp_path, frozenset()) is not None


@pytest.mark.feature("doctrine-core-loader")
def test_two_layers_same_id_later_wins_and_front_door_unions(tmp_path: Path) -> None:
    layers, loader = _core("layers"), _core("loader")
    for name in ("first", "last"):
        _write(
            tmp_path / name,
            {
                "documents": {"ci": {"title": name}},
                "sections": {"ci.3.1": {"digest": name, "level": "always"}},
                "kernel": {"floor": {"text": name}},
                "rules": {"guard": {"text": name}},
                "templates": {"handoff": {"path": "template.md"}},
                "front_door": {
                    "kernel": ["floor", name],
                    "rules": [name],
                    "templates": [name],
                    "skills": ["worktree", name],
                },
            },
        )
        (tmp_path / name / "template.md").write_text(name)
    found = loader.load([layers.Layer(name, tmp_path / name) for name in ("first", "last")])
    assert found.documents["ci"].title == "last"
    assert found.sections["ci.3.1"].digest == "last"
    assert found.kernel["floor"].text == "last"
    assert found.rules["guard"].text == "last"
    assert found.templates["handoff"].path == tmp_path / "last" / "template.md"
    assert found.front_door.kernel == ("floor", "first", "last")
    assert found.front_door.rules == ("first", "last")
    assert found.front_door.templates == ("first", "last")
    assert found.front_door.skills == ("worktree", "first", "last")


@pytest.mark.feature("doctrine-core-loader")
@pytest.mark.parametrize("kind", ["documents", "sections", "kernel", "rules", "templates"])
def test_winning_entries_retain_source_layer_and_rank(tmp_path: Path, kind: str) -> None:
    for name in ("first", "last"):
        entry = {
            "documents": {"title": name},
            "sections": {"level": "always", "digest": name},
            "kernel": {"text": name},
            "rules": {"text": name},
            "templates": {"path": "template.md"},
        }[kind]
        _write(tmp_path / name, {kind: {"shared": entry, f"only-{name}": entry}})
        (tmp_path / name / "template.md").write_text(name)
    selected = [layers.Layer(name, tmp_path / name) for name in ("first", "last")]
    found = loader.load(selected)
    entries = getattr(found, kind)
    assert entries["shared"].layer == "last"
    assert entries["shared"].layer_rank == 1
    assert entries["only-first"].layer == "first"
    assert entries["only-first"].layer_rank == 0
    assert entries["only-last"].layer == "last"
    assert found.layer_names == ("first", "last")
    assert loader.load(selected) is found
    assert list(entries) == ["only-first", "only-last", "shared"]
    assert sorted(entries, key=lambda identifier: (entries[identifier].layer_rank, identifier)) == [
        "only-first",
        "only-last",
        "shared",
    ]
    reversed_layers = loader.load(list(reversed(selected)))
    assert getattr(reversed_layers, kind)["shared"].layer == "first"
    assert getattr(reversed_layers, kind)["shared"].layer_rank == 1
    assert reversed_layers.layer_names == ("last", "first")


@pytest.mark.parametrize(
    "entry",
    [
        {"sections": {"ci.3.1": {"level": "secret"}}},
        {"surprise": []},
        {"documents": {"ci": {"surprise": "x"}}},
        {"sections": {"ci.3.1": {"surprise": "x"}}},
        {"kernel": {"floor": {"surprise": "x"}}},
        {"rules": {"guard": {"surprise": "x"}}},
        {"templates": {"handoff": {"surprise": "x"}}},
        {"front_door": {"surprise": []}},
    ],
)
@pytest.mark.feature("doctrine-core-loader")
def test_unknown_disclosure_and_keys_are_rejected(tmp_path: Path, entry: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="unknown"):
        _core("schema").parse({"version": 1, **entry}, tmp_path)


@pytest.mark.parametrize("level", ["always", "role", "trigger"])
@pytest.mark.parametrize("digest", [None, "", " \n "])
@pytest.mark.feature("doctrine-core-loader")
def test_eager_sections_require_a_digest(tmp_path: Path, level: str, digest: str | None) -> None:
    section = {"level": level, **({"digest": digest} if digest is not None else {})}
    with pytest.raises(ValueError, match="digest.*required"):
        _core("schema").parse({"version": 1, "sections": {"ci.3.1": section}}, tmp_path)


@pytest.mark.parametrize("level", ["always", "role", "trigger", "request"])
@pytest.mark.feature("doctrine-core-loader")
def test_disclosure_levels_and_roles_are_preserved(tmp_path: Path, level: str) -> None:
    parsed = _core("schema").parse(
        {
            "version": 1,
            "sections": {
                "ci.3.1": {
                    "level": level,
                    "roles": ["engineer"],
                    "digest": "Check the branch",
                }
            },
        },
        tmp_path,
    )
    assert parsed.sections["ci.3.1"].level == level
    assert parsed.sections["ci.3.1"].roles == ("engineer",)


@pytest.mark.feature("doctrine-core-loader")
def test_request_section_may_omit_digest(tmp_path: Path) -> None:
    assert _core("schema").parse({"version": 1, "sections": {"ci.3.1": {}}}, tmp_path).sections["ci.3.1"].digest == ""


@pytest.mark.feature("doctrine-core-loader")
def test_package_content_shapes_pass_core_and_profile_validation(tmp_path: Path) -> None:
    from scripts.profiles import sidecar

    (tmp_path / "fastmcp.md").write_text("# FastMCP Manifesto\n## 0 Scope\n")
    (tmp_path / "worktrees.md").write_text("# Worktrees\n")
    data: dict[str, object] = {
        "front_door": ["worktree", "handoff"],
        "documents": {"fastmcp": {"path": "fastmcp.md", "title": "FastMCP Manifesto"}},
        "sections": {
            "fastmcp.0": {
                "document": "fastmcp",
                "title": "Scope",
                "level": "trigger",
                "digest": "Use the installed API",
                "triggers": {
                    "paths": ["**/hooks/mcp/**"],
                    "tools": ["bash.fastmcp"],
                    "content": ["^(from|import) fastmcp"],
                },
            }
        },
        "rules": {
            "rule.worktrees": {
                "path": "worktrees.md",
                "heading": "Worktrees",
                "level": "trigger",
                "digest": "Use an isolated tree",
                "triggers": {"tools": ["bash.git"]},
            }
        },
    }
    _write(tmp_path, data)
    parsed = _core("loader").load([_core("layers").Layer("package", tmp_path)])
    assert parsed.front_door.skills == ("worktree", "handoff")
    assert parsed.sections["fastmcp.0"].triggers == ("bash.fastmcp",)
    assert parsed.sections["fastmcp.0"].paths == ("**/hooks/mcp/**",)
    assert parsed.sections["fastmcp.0"].content == ("^(from|import) fastmcp",)
    assert parsed.rules["rule.worktrees"].path == tmp_path / "worktrees.md"
    assert parsed.rules["rule.worktrees"].heading == "Worktrees"
    assert parsed.rules["rule.worktrees"].level == "trigger"
    assert sidecar.load(tmp_path, frozenset()) is not None


@pytest.mark.feature("doctrine-core-loader")
def test_package_layer_loads_without_bundle(tmp_path: Path) -> None:
    layers, loader = _core("layers"), _core("loader")
    selected = layers.roots(None, [("engineer", tmp_path)])
    assert [(item.name, item.root) for item in selected] == [
        ("package", layers.PACKAGE_FEATURES_DIR),
        ("engineer", tmp_path),
    ]
    assert loader.load(selected).sections["skill/handoff"].digest
    assert [item.name for item in layers.roots(tmp_path / "bundle", [("engineer", tmp_path)])] == [
        "package",
        "bundle",
        "engineer",
    ]


@pytest.mark.feature("doctrine-core-loader")
def test_manifesto_roles_default_to_sections_and_allow_override(tmp_path: Path) -> None:
    layers, loader = _core("layers"), _core("loader")
    source = tmp_path / "ci.md"
    source.write_text("---\nroles: [engineer]\n---\n# CI Manifesto\n## 3.1 Worktrees\n")
    _write(
        tmp_path,
        {
            "documents": {"ci": {"path": "ci.md", "title": "CI Manifesto"}},
            "sections": {
                "ci.3.1": {"document": "ci"},
                "ci.4": {"document": "ci", "roles": ["master"]},
                "ci.5": {"document": "ci", "roles": []},
            },
        },
    )
    found = loader.load([layers.Layer("bundle", tmp_path)])
    assert found.documents["ci"].roles == ("engineer",)
    assert found.sections["ci.3.1"].roles == ("engineer",)
    assert found.sections["ci.4"].roles == ("master",)
    assert found.sections["ci.5"].roles == ()
    source.write_text(source.read_text().replace("engineer", "qa"))
    assert loader.load([layers.Layer("bundle", tmp_path)]).sections["ci.3.1"].roles == ("qa",)


@pytest.mark.feature("doctrine-core-loader")
@pytest.mark.parametrize("later_document", [False, True])
def test_role_defaults_use_the_merged_documents(tmp_path: Path, later_document: bool) -> None:
    layers, loader = _core("layers"), _core("loader")
    first, last = tmp_path / "first", tmp_path / "last"
    first.mkdir()
    last.mkdir()
    (first / "ci.md").write_text("---\nroles: [engineer]\n---\n# CI Manifesto\n")
    (last / "ci.md").write_text("---\nroles: [qa]\n---\n# CI Manifesto\n")
    _write(first, {"documents": {"ci": {"path": "ci.md"}}, "sections": {"ci.3.1": {}, "ci.4": {"roles": []}}})
    _write(
        last,
        {"documents": {"ci": {"path": "ci.md"}}}
        if later_document
        else {
            "sections": {"ci.3.1": {}, "ci.4": {"roles": []}},
        },
    )
    found = loader.load([layers.Layer("package", first), layers.Layer("bundle", last)])
    assert found.sections["ci.3.1"].roles == (("qa",) if later_document else ("engineer",))
    assert found.sections["ci.4"].roles == ()


@pytest.mark.feature("doctrine-core-loader")
def test_mtime_cache_reuses_and_invalidates_sources(tmp_path: Path) -> None:
    layers, loader = _core("layers"), _core("loader")
    _write(tmp_path, {"sections": {"ci.3.1": {"digest": "first"}}})
    selected = [layers.Layer("bundle", tmp_path)]
    first = loader.load(selected)
    assert loader.load(selected) is first
    source = tmp_path / "doctrine.yaml"
    before = source.stat()
    source.write_text(source.read_text().replace("first", "later"))
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000))
    assert loader.load(selected).sections["ci.3.1"].digest == "later"
    source.unlink()
    assert not loader.load(selected).sections


@pytest.mark.feature("doctrine-core-loader")
def test_canonical_named_citation_resolves() -> None:
    assert _core("cite").resolve("CI Manifesto §3.1") == "ci.3.1"


@pytest.mark.parametrize("number", ["§3.1", " §9 "])
@pytest.mark.feature("doctrine-core-loader")
def test_bare_section_is_ambiguous(number: str) -> None:
    cite = _core("cite")
    with pytest.raises(cite.Ambiguous, match="ambiguous"):
        cite.resolve(number)


@pytest.mark.feature("doctrine-core-loader")
def test_core_imports_without_fastmcp() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.abc
import sys
class Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'fastmcp' or fullname.startswith('fastmcp.'):
            raise RuntimeError(fullname)
sys.meta_path.insert(0, Refuse())
import hooks.doctrine
import hooks.doctrine.schema, hooks.doctrine.layers, hooks.doctrine.loader, hooks.doctrine.cite
""",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
