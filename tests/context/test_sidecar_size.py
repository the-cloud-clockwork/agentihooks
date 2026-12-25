"""No edit leaves a digest, the instructions or their opening paragraph of a sidecar over its limit."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import serena_binding, sidecar_size
from hooks.hook_manager import BlockAction, on_pre_tool_use
from scripts.profiles import sidecar

pytestmark = pytest.mark.unit

SERENA = "mcp__serena__"


def _yaml(digest: int = 10, rest: int = 10, opening: int = 10) -> str:
    return (
        f"version: 1\ninstructions: |\n  {'o' * opening}\n\n  {'r' * rest}\n"
        f"sections:\n  rule/one:\n    digest: {'d' * digest}\n"
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    (root / "profiles").mkdir(parents=True)
    (root / "profiles" / "doctrine.yaml").write_text(_yaml())
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.setattr(serena_binding, "activated_root", lambda _session, _agent: str(root))
    return root


def _refusal(tool: str, **tool_input: Any) -> str:
    try:
        sidecar_size.check({"tool_name": tool, "session_id": "s1", "tool_input": tool_input})
    except BlockAction as refused:
        return str(refused)
    return ""


@pytest.mark.parametrize(
    ("over", "fits", "reason"),
    [
        ({"digest": 401}, {"digest": 400}, "the digest of rule/one would hold 401 characters, over 400"),
        ({"rest": 1_989}, {"rest": 1_988}, "the instructions would hold 2001 characters, over 2000"),
        ({"opening": 513}, {"opening": 512}, "the opening paragraph of the instructions would hold 513 characters"),
    ],
)
@pytest.mark.feature("sidecar-size-guard")
def test_a_write_over_a_limit_is_refused_and_one_at_it_passes(
    repo: Path, over: dict[str, int], fits: dict[str, int], reason: str
) -> None:
    path = str(repo / "profiles" / "doctrine.yaml")
    assert reason in _refusal("Write", file_path=path, content=_yaml(**over))
    assert _refusal("Write", file_path=path, content=_yaml(**fits)) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_an_edit_is_judged_on_the_file_it_leaves(repo: Path) -> None:
    path = str(repo / "profiles" / "doctrine.yaml")
    assert "over 400" in _refusal("Edit", file_path=path, old_string="d" * 10, new_string="d" * 401)
    assert _refusal("Edit", file_path=path, old_string="d" * 10, new_string="d" * 400) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_a_text_already_over_its_limit_may_shrink_but_not_grow(repo: Path) -> None:
    path = repo / "profiles" / "doctrine.yaml"
    path.write_text(_yaml(digest=600))
    assert _refusal("Write", file_path=str(path), content=_yaml(digest=500)) == ""
    assert "601" in _refusal("Write", file_path=str(path), content=_yaml(digest=601))


@pytest.mark.parametrize("name", ["notes.yaml", "CLAUDE.md", "my-doctrine.yaml"])
@pytest.mark.feature("sidecar-size-guard")
def test_another_file_is_left_alone(repo: Path, name: str) -> None:
    assert _refusal("Write", file_path=str(repo / name), content=_yaml(digest=900)) == ""


@pytest.mark.parametrize("tool", ["replace_content", "replace_in_files"])
@pytest.mark.parametrize(
    ("mode", "needle", "repl"), [("literal", "d" * 10, "{}"), ("regex", r"(digest: )d+$", "$!1{}")]
)
@pytest.mark.feature("sidecar-size-guard")
def test_a_serena_replacement_is_judged_on_the_file_it_leaves(
    repo: Path, tool: str, mode: str, needle: str, repl: str
) -> None:
    def refusal(size: int) -> str:
        new = repl.format("x" * size)
        return _refusal(SERENA + tool, relative_path="profiles/doctrine.yaml", mode=mode, needle=needle, repl=new)

    assert "would hold 401 characters" in refusal(401)
    assert refusal(400) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_a_replacement_over_many_files_finds_the_sidecars_it_can_reach(repo: Path) -> None:
    call: dict[str, Any] = {"mode": "literal", "needle": "d" * 10, "repl": "x" * 401}
    assert "over 400" in _refusal(f"{SERENA}replace_in_files", **call)
    assert "over 400" in _refusal(f"{SERENA}replace_in_files", paths_include_glob="**/*.yaml", **call)
    assert _refusal(f"{SERENA}replace_in_files", paths_include_glob="**/*.py", **call) == ""
    assert _refusal(f"{SERENA}replace_in_files", dry_run=True, **call) == ""


@pytest.mark.parametrize("tool", ["replace_symbol_body", "insert_after_symbol", "insert_before_symbol"])
@pytest.mark.feature("sidecar-size-guard")
def test_a_symbol_edit_is_judged_on_its_body(repo: Path, tool: str) -> None:
    def refusal(size: int) -> str:
        body = f"  rule/two:\n    digest: >\n      {'x' * size}\n"
        return _refusal(SERENA + tool, relative_path="profiles/doctrine.yaml", name_path="sections", body=body)

    assert "the digest of rule/two would hold 401 characters" in refusal(401)
    assert refusal(400) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_a_symbol_edit_of_the_bare_text_is_judged_by_its_name(repo: Path) -> None:
    def refusal(size: int) -> str:
        call = {"relative_path": "profiles/doctrine.yaml", "name_path": "sections/rule/one/digest"}
        return _refusal(f"{SERENA}replace_symbol_body", **call, body=f'"{"x" * size}"')

    assert "the digest would hold 401 characters" in refusal(401)
    assert refusal(400) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_the_hook_refuses_the_edit(repo: Path) -> None:
    path = str(repo / "profiles" / "doctrine.yaml")
    payload = {
        "session_id": "s1",
        "tool_name": "Write",
        "tool_input": {"file_path": path, "content": _yaml(digest=401)},
    }
    with pytest.raises(BlockAction, match="the digest of rule/one"):
        on_pre_tool_use(payload)


@pytest.mark.feature("sidecar-size-guard")
def test_the_shipped_sidecar_fits() -> None:
    text = (sidecar.PACKAGE / sidecar.NAME).read_text()
    assert sidecar_size.sizes(text)
    assert _refusal("Write", file_path="/absent/doctrine.yaml", content=text) == ""


@pytest.mark.feature("sidecar-size-guard")
def test_the_registered_check_fails_once_the_guard_lets_a_long_digest_through(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import sidecar_guard
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["sidecar-size-guard"] is sidecar_guard.held
    assert fresh_proof._observe("sidecar-size-guard") is True
    monkeypatch.setitem(sidecar_size.BUDGETS, "digest", 401)
    assert fresh_proof._observe("sidecar-size-guard") is False
