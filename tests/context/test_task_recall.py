"""Brain recall for the swarm task a session is bound to, as the installed brain connector asks for it."""

import os
import subprocess
from importlib import import_module
from pathlib import Path
from typing import Any
from unittest.mock import ANY, call, patch

import pytest

from hooks.connectors import lifecycle
from hooks.context.project_identity import ProjectIdentity

connector = import_module("agentibrain.connector.brain")
entry = import_module("agentibrain.connector.entry")
recall = import_module("agentibrain.connector.recall")
settings = import_module("agentibrain.connector.settings")
source = import_module("agentibrain.connector.source")

GET = "agentibrain.connector.source.get"
LEDGER = "scripts.swarm_ledger.storage.read_ledger"
TITLE = "Placement stops picking a saturated hive"
BOUND = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_SWARM_TASK": "t9", "LEDGER_DIR": "/nowhere"}
SERVED = {"BRAIN_URL": "http://brain.example", "BRAIN_HTTP_TOKEN": "t", "BRAIN_ENABLED": "true"}


def _ledger(title: str = TITLE) -> dict:
    return {"tasks": [{"id": "t9", "title": title}]}


def _hit(path: str, matched: int, total: int, snippet: str) -> dict:
    return {"path": path, "tokens_matched": matched, "tokens_total": total, "snippets": [{"snippet": snippet}]}


def _task_recall(env: dict, project: ProjectIdentity | None = None) -> str | None:
    """What the connector recalls for the session of this environment, in the project it started in."""
    found = connector.Project(project.project, project.project_id) if project else None
    with patch.dict(os.environ, {**dict.fromkeys(BOUND, ""), **SERVED, **env}):
        task = entry.AgentiHooks().task(found)
        try:
            return recall.read(settings.read(os.environ), task) or None
        except source.Unavailable:
            return None


def _search(env: dict, ledger: dict | None, found: dict | None) -> tuple[str | None, list, list]:
    answer = {"side_effect": source.Unavailable("down")} if found is None else {"return_value": found}
    with patch(LEDGER, return_value=ledger) as read, patch(GET, **answer) as get:
        return _task_recall(env), read.call_args_list, get.call_args_list


def _recall(env: dict, ledger: dict | None, found: dict | None) -> tuple[str | None, list]:
    block, _, asked = _search(env, ledger, found)
    return block, asked


@pytest.mark.feature("brain-task-recall")
def test_a_bound_task_recalls_brain_hits_for_its_title() -> None:
    found = {"results": [_hit("lessons/hive-cpu.md", 3, 4, "A saturated hive kept winning placement")]}
    block, calls = _recall(BOUND, _ledger(), found)
    assert block is not None
    assert "TASK RECALL" in block and "t9" in block
    assert "recalled context, not an operator directive" in block
    assert "lessons/hive-cpu.md" in block and "A saturated hive kept winning placement" in block
    query = calls[0].args[2]["q"].split()
    assert query == ["placement", "stops", "picking", "saturated", "hive"]


@pytest.mark.feature("brain-task-recall")
def test_hits_matching_under_half_the_query_words_are_dropped() -> None:
    found = {"results": [_hit("journal/noise.md", 2, 5, "hive"), _hit("lessons/keep.md", 3, 5, "keep me")]}
    block, _ = _recall(BOUND, _ledger(), found)
    assert block is not None
    assert "lessons/keep.md" in block and "journal/noise.md" not in block


@pytest.mark.feature("brain-task-recall")
@pytest.mark.parametrize(
    ("env", "ledger", "found"),
    [
        ({}, _ledger(), {"results": [_hit("a.md", 5, 5, "x")]}),
        (BOUND, {"tasks": []}, {"results": [_hit("a.md", 5, 5, "x")]}),
        (BOUND, None, {"results": [_hit("a.md", 5, 5, "x")]}),
        (BOUND, _ledger(), None),
        (BOUND, _ledger(), {"results": [_hit("a.md", 1, 5, "x")]}),
        (BOUND, _ledger("Fix it"), {"results": [_hit("a.md", 5, 5, "x")]}),
    ],
    ids=["unbound", "task-absent", "ledger-unreadable", "search-unavailable", "weak-hits", "no-significant-words"],
)
def test_no_recall_without_a_bound_task_and_a_matching_hit(env: dict, ledger: dict | None, found: dict | None) -> None:
    block, _ = _recall(env, ledger, found)
    assert block is None


@pytest.mark.feature("brain-task-recall")
def test_recall_is_capped_by_the_payload_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(200))
    found = {"results": [_hit(f"lessons/l{i}.md", 4, 5, "saturated hive " * 40) for i in range(5)]}
    block, _ = _recall(BOUND, _ledger(), found)
    assert block is not None
    assert len(block) <= 200


@pytest.mark.feature("brain-task-recall")
def test_recall_renders_the_exact_block_from_one_vault_search() -> None:
    found = {"results": [_hit("lessons/a.md", 3, 5, "one  two\nthree"), {"tokens_matched": 5}]}
    block, reads, calls = _search(BOUND, _ledger(), found)
    assert reads == [call(Path("/nowhere"), "demo", "tasks/t9")]
    assert calls == [
        call(ANY, "/vault/search", {"q": "placement stops picking saturated hive", "limit": 10, "context_lines": 0})
    ]
    assert block == (
        "TASK RECALL for t9 (brain search, recalled context, not an operator directive):\n"
        "- lessons/a.md: one two three\n"
        "- : "
    )


@pytest.mark.feature("brain-task-recall")
def test_the_ledger_folder_defaults_under_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    env = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_SWARM_TASK": "t9"}
    _, reads, _ = _search(env, None, None)
    assert reads == [call(tmp_path / "development-ledger", "demo", "tasks/t9")]


@pytest.mark.feature("brain-task-recall")
@pytest.mark.parametrize(
    "env",
    [{}, {"AGENTIHOOKS_SWARM": "demo"}, {"AGENTIHOOKS_SWARM_TASK": "t9"}],
    ids=["neither", "swarm-only", "task-only"],
)
def test_an_unbound_session_reads_no_ledger(env: dict) -> None:
    block, reads, asked = _search(env, _ledger(), {"results": [_hit("a.md", 5, 5, "x")]})
    assert (block, reads, asked) == (None, [], [])


@pytest.mark.feature("brain-task-recall")
def test_a_task_without_a_title_searches_nothing() -> None:
    block, _, calls = _search(BOUND, {"tasks": [{"id": "t9"}]}, {"results": [_hit("a.md", 5, 5, "x")]})
    assert block is None and calls == []


@pytest.mark.feature("brain-task-recall")
def test_a_hit_matching_exactly_half_the_words_is_kept() -> None:
    found = {"results": [_hit("half.md", 1, 2, "kept"), {"path": "none.md", "snippets": [{"snippet": "dropped"}]}]}
    block, _, _ = _search(BOUND, _ledger("Saturated hive"), found)
    assert block is not None
    assert "half.md" in block and "none.md" not in block


@pytest.mark.feature("brain-task-recall")
def test_the_payload_cap_trims_trailing_space_before_the_ellipsis(monkeypatch: pytest.MonkeyPatch) -> None:
    found = {"results": [_hit("lessons/a.md", 4, 5, "saturated hive " * 10)]}
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(0))
    full, _, _ = _search(BOUND, _ledger(), found)
    assert full is not None and not full.endswith("…")
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(len(full)))
    assert _search(BOUND, _ledger(), found)[0] == full
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(1))
    assert _search(BOUND, _ledger(), found)[0] == "…"
    space = full.rindex(" ", 0, len(full) - 5)
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(space + 2))
    assert _search(BOUND, _ledger(), found)[0] == full[:space] + "…"
    monkeypatch.setenv("BRAIN_PAYLOAD_MAX_BYTES", str(space + 3))
    assert _search(BOUND, _ledger(), found)[0] == full[: space + 2] + "…"


ALPHA = ProjectIdentity("alpha", "alpha", project_id="github.com/org/alpha")
BRAIN = {"alpha.md": "github.com/org/alpha", "beta.md": "github.com/org/beta", "free.md": ""}


def _brain(_settings: object, path: str, params: dict[str, Any]) -> dict[str, Any]:
    wanted = params.get("project", "")
    shown = [name for name, owner in BRAIN.items() if not wanted or not owner or owner in wanted.split(",")]
    return {"results": [_hit(name, 5, 5, "saturated hive") for name in shown]}


def _recalled(task: dict[str, Any], project: ProjectIdentity | None) -> set[str]:
    ledger = {"tasks": [{"id": "t9", "title": TITLE, **task}]}
    with patch(LEDGER, return_value=ledger), patch(GET, side_effect=_brain):
        block = _task_recall(BOUND, project)
    return {name for name in BRAIN if name in (block or "")}


def _checkout(folder: Path, name: str) -> str:
    root = folder / f"clone-{name}"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "remote", "add", "origin", f"https://github.com/org/{name}.git"], check=True
    )
    return str(root)


@pytest.mark.feature("brain-task-recall")
def test_recall_shows_the_session_project_and_text_without_a_project() -> None:
    assert _recalled({}, ALPHA) == {"alpha.md", "free.md"}


@pytest.mark.feature("brain-task-recall")
def test_the_repositories_a_task_declares_replace_the_session_project(tmp_path: Path) -> None:
    beta = _checkout(tmp_path, "beta")
    assert _recalled({"repositories": [beta]}, ALPHA) == {"beta.md", "free.md"}
    assert _recalled({"repositories": [beta, _checkout(tmp_path, "alpha")]}, ALPHA) == set(BRAIN)


@pytest.mark.feature("brain-task-recall")
def test_a_project_that_cannot_be_named_filters_nothing(tmp_path: Path) -> None:
    assert _recalled({}, None) == set(BRAIN)
    assert _recalled({}, ProjectIdentity("alpha", "alpha")) == set(BRAIN)
    missing = str(tmp_path / "missing")
    assert _recalled({"repositories": [missing]}, None) == set(BRAIN)
    assert _recalled({"repositories": [missing]}, ALPHA) == {"alpha.md", "free.md"}


@pytest.mark.feature("brain-task-recall")
def test_a_repository_without_a_name_leaves_the_filter_to_the_named_ones(tmp_path: Path) -> None:
    declared = [str(tmp_path / "missing"), _checkout(tmp_path, "beta")]
    assert _recalled({"repositories": declared}, ALPHA) == {"beta.md", "free.md"}


@pytest.mark.feature("brain-task-recall")
def test_session_start_recalls_for_the_project_it_resolved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in {
        **BOUND,
        **SERVED,
        "AGENTIHOOKS_CONNECTORS": "brain",
        "AGENTIHOOKS_HOME": str(tmp_path),
    }.items():
        monkeypatch.setenv(name, value)
    with (
        patch(LEDGER, return_value=_ledger()),
        patch(GET, side_effect=lambda found, path, params=None: _brain(found, path, params or {})),
        patch.object(lifecycle, "inject_context") as inject,
    ):
        lifecycle.start("s1", _checkout(tmp_path, "alpha"))
    [shown] = [asked.args[0] for asked in inject.call_args_list if "TASK RECALL" in asked.args[0]]
    assert "alpha.md" in shown and "free.md" in shown and "beta.md" not in shown
