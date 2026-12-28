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
