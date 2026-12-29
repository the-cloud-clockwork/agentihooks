"""No write leaves a doctrine file over the budget of what it holds."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import codex_patch, profile_chain, written
from hooks.hook_manager import BlockAction, on_pre_tool_use
from hooks.targets.normalizer import normalize_payload

pytestmark = pytest.mark.unit

GUIDE = "see docs/reference/doctrine.md#budgets"
ROOT = Path(__file__).resolve().parents[1]


def _checkout(root: Path) -> Path:
    (root / ".git").mkdir(parents=True)
    return root


def _put(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A registered bundle beside a linked profile of another repository."""
    root = _checkout(tmp_path / "bundle")
    linked = _checkout(tmp_path / "kernel") / "agentibrain" / "profiles" / "brain"
    linked.mkdir(parents=True)
    state = {"bundle": {"path": str(root)}, "linked_profiles": [{"name": "brain", "path": str(linked)}]}
    _put(profile_chain.state_path(), json.dumps(state))
    return root


def _refusal(tool: str, cwd: Path | None = None, **tool_input: Any) -> str:
    payload = {"session_id": "s1", "tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or "")}
    try:
        on_pre_tool_use(normalize_payload(payload))
    except BlockAction as refused:
        return str(refused)
    return ""


def _write(path: Path, content: str) -> str:
    return _refusal("Write", file_path=str(path), content=content)


def _over(kind: str, size: int, limit: int) -> str:
    return f"BLOCKED: {kind} would be {size} chars > limit {limit}; {GUIDE}"


def _digest(size: int) -> str:
    return f"version: 1\nsections:\n  rule/one:\n    digest: {'d' * size}\n"


def _skill(size: int) -> str:
    return f"---\nname: probe\ndescription: {'s' * size}\n---\n\n# Probe\n"


@pytest.mark.feature("budget-write-guard")
def test_an_edit_growing_a_digest_to_401_is_blocked(bundle: Path) -> None:
    path = _put(bundle / "doctrine.yaml", _digest(10))
    edit: dict[str, Any] = {"file_path": str(path), "old_string": "d" * 10}
    assert _over("digest", 401, 400) in _refusal("Edit", **edit, new_string="d" * 401)
    assert _refusal("Edit", **edit, new_string="d" * 400) == ""


@pytest.mark.feature("budget-write-guard")
def test_a_write_of_a_skill_description_of_1025_is_blocked(bundle: Path) -> None:
    path = bundle / ".claude" / "skills" / "probe" / "SKILL.md"
    assert _over("skill_description", 1_025, 1_024) in _write(path, _skill(1_025))
    assert _write(path, _skill(1_024)) == ""


@pytest.mark.parametrize("name", ["notes.md", "docs/rules.md", "scripts/templates.py", "README.md"])
@pytest.mark.feature("budget-write-guard")
def test_an_unrelated_file_passes(bundle: Path, name: str) -> None:
    assert _write(bundle / name, "x" * 30_000) == ""


@pytest.mark.feature("budget-write-guard")
def test_a_doctrine_shape_outside_every_layer_passes(bundle: Path, tmp_path: Path) -> None:
    elsewhere = _checkout(tmp_path / "elsewhere")
    assert _write(elsewhere / "templates" / "chart.yaml", "x" * 30_000) == ""


@pytest.mark.parametrize(
    ("name", "kind", "limit"),
    [
        (".claude/CLAUDE.md", "kernel", 12_000),
        ("profiles/anton/CLAUDE.md", "kernel", 12_000),
        ("profiles/anton/.claude/CLAUDE.md", "kernel", 12_000),
        ("profiles/engineer/CLAUDE.md", "role", 4_000),
        ("profiles/engineer/.claude/rules/one.md", "role", 4_000),
        (".claude/rules/one.md", "section", 8_000),
        ("manifestos/PROBE.md", "section", 8_000),
        ("templates/deep/handoff.md", "section", 8_000),
    ],
)
@pytest.mark.feature("budget-write-guard")
def test_each_file_is_held_to_its_kind(bundle: Path, name: str, kind: str, limit: int) -> None:
    assert _over(kind, limit + 1, limit) in _write(bundle / name, "x" * (limit + 1))
    assert _write(bundle / name, "x" * limit) == ""


@pytest.mark.feature("budget-write-guard")
def test_a_manifesto_is_held_section_by_section(bundle: Path) -> None:
    path = bundle / "manifestos" / "PROBE.md"
    heads = ("## 1. One\n", "### 1.1 Two\n")
    fits = "".join(head + "x" * (8_000 - len(head) - 1) + "\n" for head in heads)
    assert _write(path, fits) == ""
    refused = _write(path, fits + "x\n")
    assert _over("section", 8_002, 8_000) in refused
    assert "section 1.1" in refused


@pytest.mark.feature("budget-write-guard")
def test_the_kernel_repository_is_held(bundle: Path) -> None:
    kernel = bundle.parent / "kernel"
    assert "section would be" in _write(kernel / "agentibrain" / "templates" / "note.md", "x" * 8_001)
    assert "kernel would be" in _write(kernel / "agentibrain" / "profiles" / "brain" / "CLAUDE.md", "x" * 12_001)


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """A checkout of agentihooks at a place no state file names."""
    root = _checkout(tmp_path / "clone")
    _put(root / "profiles" / "package" / "doctrine.yaml", "version: 1\n")
    return root


@pytest.mark.feature("budget-write-guard")
def test_an_agentihooks_checkout_is_held_but_not_its_charts(package: Path) -> None:
    layer = package / "profiles" / "package"
    assert "role would be" in _write(layer / "roles" / "engineer" / "CLAUDE.md", "x" * 4_001)
    assert "section would be" in _write(layer / "templates" / "handoff.md", "x" * 8_001)
    assert _write(package / "deploy" / "helm" / "chart" / "templates" / "hub.yaml", "x" * 30_000) == ""


@pytest.mark.feature("budget-write-guard")
def test_the_instructions_file_is_held_with_its_head(package: Path) -> None:
    path = package / "hooks" / "mcp" / "_instructions.md"
    assert _over("instructions", 2_001, 2_000) in _write(path, "a\n\n" + "x" * 1_998)
    assert _over("instructions_head", 513, 512) in _write(path, "x" * 513 + "\n\nrest")
    assert _write(path, "x" * 512 + "\n\n" + "y" * 1_486) == ""


@pytest.mark.feature("budget-write-guard")
def test_a_worktree_of_the_bundle_is_held(bundle: Path, tmp_path: Path) -> None:
    worktree = tmp_path / "worktrees" / "one"
    folder = bundle / ".git" / "worktrees" / "one"
    _put(folder / "commondir", "../..\n")
    _put(worktree / ".git", f"gitdir: {folder}\n")
    assert "section would be" in _write(worktree / ".claude" / "rules" / "one.md", "x" * 8_001)


@pytest.mark.feature("budget-write-guard")
def test_a_link_is_held_from_either_end(bundle: Path, tmp_path: Path) -> None:
    rules = bundle / ".claude" / "rules"
    outside = _put(tmp_path / "outside.md", "x")
    inside = _put(rules / "one.md", "x")
    (rules / "linked.md").symlink_to(outside)
    (tmp_path / "home.md").symlink_to(inside)
    assert "section would be" in _write(rules / "linked.md", "x" * 8_001)
    assert "section would be" in _write(tmp_path / "home.md", "x" * 8_001)


@pytest.mark.feature("budget-write-guard")
def test_the_longest_section_of_a_repeated_number_is_judged(bundle: Path) -> None:
    text = "## 3. One\n" + "x" * 8_000 + "\n## 3. Two\nshort\n"
    assert "section 3" in _write(bundle / "manifestos" / "PROBE.md", text)


@pytest.mark.feature("budget-write-guard")
def test_a_file_already_over_may_shrink_but_not_grow(bundle: Path) -> None:
    path = _put(bundle / "templates" / "long.md", "x" * 9_000)
    assert _write(path, "x" * 8_999) == ""
    assert _over("section", 9_001, 8_000) in _write(path, "x" * 9_001)


@pytest.mark.feature("budget-write-guard")
def test_characters_count_as_the_harness_counts_them(bundle: Path) -> None:
    assert _over("section", 8_002, 8_000) in _write(bundle / "templates" / "faces.md", "😀" * 4_001)


@pytest.mark.feature("budget-write-guard")
def test_a_multi_edit_is_judged_on_all_its_edits(bundle: Path) -> None:
    path = _put(bundle / "templates" / "one.md", "ab")
    edits = [{"old_string": "a", "new_string": "x" * 4_000}, {"old_string": "b", "new_string": "y" * 4_001}]
    assert _over("section", 8_001, 8_000) in _refusal("MultiEdit", file_path=str(path), edits=edits)
    assert _refusal("MultiEdit", file_path=str(path), edits=edits[:1]) == ""


def _patch(monkeypatch: pytest.MonkeyPatch, cwd: Path, *lines: str) -> str:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    body = "\n".join(("*** Begin Patch", *lines, "*** End Patch"))
    return _refusal("apply_patch", cwd=cwd, command=body)


@pytest.mark.parametrize("size", [400, 401])
@pytest.mark.feature("budget-write-guard")
def test_a_codex_patch_of_a_digest_is_judged_on_the_file_it_leaves(
    bundle: Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    _put(bundle / "doctrine.yaml", _digest(10))
    _put(bundle / "notes.md", "old\n")
    refused = _patch(
        monkeypatch,
        bundle,
        *("*** Update File: notes.md", "@@", "-old", "+new"),
        *("*** Update File: doctrine.yaml", "@@", f"-    digest: {'d' * 10}", f"+    digest: {'d' * size}"),
    )
    assert (_over("digest", 401, 400) in refused) is (size == 401)
    assert bool(refused) is (size == 401)


@pytest.mark.feature("budget-write-guard")
def test_a_codex_patch_that_adds_a_file_is_judged(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add = "*** Add File: templates/new.md"
    assert _over("section", 8_001, 8_000) in _patch(monkeypatch, bundle, add, "+" + "x" * 8_000)
    assert _patch(monkeypatch, bundle, add, "+" + "x" * 7_999) == ""


@pytest.mark.feature("budget-write-guard")
def test_a_codex_move_is_judged_where_the_file_lands(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _put(bundle / "notes.md", "x" * 9_000 + "\nold\n")
    lines = ("*** Update File: notes.md", "*** Move to: templates/notes.md", "@@", "-old", "+new")
    assert "section would be 9005 chars" in _patch(monkeypatch, bundle, *lines)


@pytest.mark.feature("budget-write-guard")
def test_a_codex_patch_that_deletes_an_oversized_file_passes(bundle: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _put(bundle / "templates" / "long.md", "x" * 9_000)
    assert _patch(monkeypatch, bundle, "*** Delete File: templates/long.md") == ""


@pytest.mark.feature("budget-write-guard")
def test_the_refusal_names_a_heading_that_exists() -> None:
    assert "\n## Budgets\n" in (ROOT / "docs" / "reference" / "doctrine.md").read_text()


@pytest.mark.parametrize(
    ("lines", "left"),
    [
        (["@@ second", "-a", "+b"], "first\na\nsecond\nb\n"),
        (["@@ third", "-a", "+b"], None),
        (["@@", "-c", "+b"], None),
        (["@@", "+z"], "first\na\nsecond\na\nz\n"),
    ],
)
@pytest.mark.feature("budget-write-guard")
def test_the_hunks_of_a_patch_land_where_codex_puts_them(lines: list[str], left: str | None) -> None:
    assert codex_patch.applied("first\na\nsecond\na\n", lines) == left


def _left(cwd: Path, *lines: str) -> dict[str, str]:
    body = "\n".join(("*** Begin Patch", *lines, "*** End Patch"))
    found = written.results({"tool_name": "Edit", "tool_input": {"new_string": body}, "cwd": str(cwd)})
    return {one.path.name: one.after for one in found}


@pytest.mark.feature("budget-write-guard")
def test_the_operations_of_a_patch_are_played_in_order(tmp_path: Path) -> None:
    _put(tmp_path / "one.md", "old\n")
    again = (
        "*** Delete File: one.md",
        "*** Add File: one.md",
        "+new",
        "*** Update File: one.md",
        "@@",
        "-new",
        "+last",
    )
    assert _left(tmp_path, *again) == {"one.md": "last\n"}
    assert _left(tmp_path, "*** Update File: one.md", "@@", "-absent", "+new") == {}


@pytest.mark.feature("budget-write-guard")
def test_a_call_that_writes_no_file_leaves_nothing() -> None:
    assert written.results({"tool_name": "Read", "tool_input": {"file_path": "one.md"}}) == []
    assert written.results({"tool_name": "Edit", "tool_input": {}}) == []
