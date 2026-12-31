from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from hooks import common, hook_manager
from hooks.context import swarm_refocus, worker_mode
from scripts.swarm_ledger import ledger_hook
from scripts.swarm_ledger.repository import sqlite
from tests.swarm_ledger import legacy_page

NAME = "engineer@abc123-1234"


@pytest.fixture
def prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    doc = {
        "title": "Prompt read proof",
        "overview": "Current swarm intent",
        "phases": [{"id": "phase", "title": "Current phase", "done": False}],
        "followups": [],
        "tasks": [{"id": "task", "title": "Current task", "claimed_by": NAME, "phase": "phase"}],
        "_meta": {
            "members": {NAME: {"role": "member", "handled_rev": 0, "claims": ["tasks/task"]}},
            "events": [
                {"rev": 1, "by": "operator", "kind": "comment", "target": "tasks/task", "text": "Keep the guard"}
            ],
        },
    }
    legacy_page.store(tmp_path, "proof", doc)
    monkeypatch.setattr(ledger_hook, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(ledger_hook, "SESSIONS", tmp_path / ".sessions")
    ledger_hook.write_session(tmp_path / ".sessions" / "prompt.json", ledger_hook.new_session("proof", NAME, "member"))
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "task")
    monkeypatch.setattr(swarm_refocus, "STATE_DIR", tmp_path / "refocus")
    monkeypatch.setattr(worker_mode, "active", lambda *args: False)
    monkeypatch.setattr(hook_manager, "_EVENT_STARTED", None)
    monkeypatch.setattr(hook_manager, "guard_model_limit", lambda payload: None)
    contexts: list[str] = []
    monkeypatch.setattr(common, "inject_context", lambda text, **kwargs: contexts.append(text))
    snapshots: list[list[str]] = []
    read_only = sqlite.read_only

    @contextmanager
    def counted(directory: object) -> Iterator[Any]:
        statements: list[str] = []
        snapshots.append(statements)
        with read_only(directory) as connection:
            if connection is not None:
                connection.set_trace_callback(statements.append)
            yield connection

    monkeypatch.setattr(sqlite, "read_only", counted)

    def steps(budget: Any, payload: dict[str, Any], session_id: str) -> None:
        budget.run("swarm_ledger", hook_manager._swarm_ledger, payload)
        budget.run("refocus", hook_manager._inject_refocus, session_id, "prompt")

    monkeypatch.setattr(hook_manager, "_prompt_steps", steps)
    return {"folder": tmp_path, "doc": doc, "contexts": contexts, "snapshots": snapshots, "steps": steps}


def submit() -> None:
    hook_manager.on_user_prompt_submit(
        {"session_id": "prompt", "hook_event_name": "UserPromptSubmit", "prompt": "work"}
    )


@pytest.mark.feature("prompt-ledger-one-read")
@pytest.mark.parametrize("due", [False, True])
def test_one_prompt_reads_one_selective_snapshot(
    prompt: dict[str, Any], due: bool, capfd: pytest.CaptureFixture[str]
) -> None:
    if not due:
        swarm_refocus.refocus_context("prompt", "prompt")
        prompt["snapshots"].clear()
        prompt["contexts"].clear()
    submit()
    counts = [len(statements) for statements in prompt["snapshots"]]
    with capfd.disabled():
        print(f"prompt ledger snapshot reads={len(counts)} SQL statements per snapshot={counts} refocus_due={due}")
    assert len(counts) == 1
    assert any("Keep the guard" in context for context in prompt["contexts"])
    assert any("Current swarm intent" in context for context in prompt["contexts"]) == due


@pytest.mark.feature("prompt-ledger-one-read")
@pytest.mark.parametrize("change", ["member", "closed", "task", "order"])
def test_the_next_prompt_reads_current_ledger_state(prompt: dict[str, Any], change: str) -> None:
    submit()
    doc = prompt["doc"]
    if change == "member":
        doc["_meta"]["members"] = {}
    elif change == "closed":
        doc["phases"][0]["done"] = True
    elif change == "task":
        peer = "engineer@abc123-5678"
        doc["tasks"][0]["claimed_by"] = peer
        doc["_meta"]["members"][NAME]["claims"] = []
        doc["_meta"]["members"][peer] = {"role": "member", "handled_rev": 0, "claims": []}
    else:
        doc["_meta"]["events"].append(
            {"rev": 2, "by": "operator", "kind": "comment", "target": "tasks/task", "text": "New order"}
        )
    legacy_page.store(prompt["folder"], "proof", doc)
    prompt["snapshots"].clear()
    prompt["contexts"].clear()
    submit()
    assert len(prompt["snapshots"]) == 1
    assert any("New order" in context for context in prompt["contexts"]) == (change == "order")
    assert bool(prompt["contexts"]) == (change == "order")


@pytest.mark.feature("prompt-ledger-one-read")
@pytest.mark.parametrize("failure", [hook_manager.BlockAction, RuntimeError])
def test_a_failed_prompt_releases_its_snapshot(
    prompt: dict[str, Any], monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    def fail(budget: Any, payload: dict[str, Any], session_id: str) -> None:
        hook_manager._swarm_ledger(payload)
        raise failure("refuse here")

    monkeypatch.setattr(hook_manager, "_prompt_steps", fail)
    with pytest.raises(failure, match="refuse here"):
        submit()
    doc = prompt["doc"]
    doc["_meta"]["events"].append(
        {"rev": 2, "by": "operator", "kind": "comment", "target": "tasks/task", "text": "After refusal"}
    )
    legacy_page.store(prompt["folder"], "proof", doc)
    prompt["snapshots"].clear()
    prompt["contexts"].clear()
    steps: Callable[..., None] = prompt["steps"]
    monkeypatch.setattr(hook_manager, "_prompt_steps", steps)
    submit()
    assert len(prompt["snapshots"]) == 1
    assert any("After refusal" in context for context in prompt["contexts"])


@pytest.mark.feature("prompt-ledger-one-read")
@pytest.mark.parametrize("change", ["member", "closed"])
def test_a_missing_gate_does_not_skip_due_refocus(prompt: dict[str, Any], change: str) -> None:
    doc = prompt["doc"]
    if change == "member":
        doc["_meta"]["members"] = {}
    else:
        doc["phases"][0]["done"] = True
    legacy_page.store(prompt["folder"], "proof", doc)
    prompt["snapshots"].clear()
    submit()
    assert len(prompt["snapshots"]) == 1
    assert any("Current swarm intent" in context for context in prompt["contexts"])
    assert not any("Keep the guard" in context for context in prompt["contexts"])


@pytest.mark.feature("prompt-ledger-one-read")
def test_a_refocus_decode_failure_does_not_skip_operator_orders(
    prompt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assembled = sqlite.assembled

    def decode(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = assembled(*args, **kwargs)
        if result.get("overview"):
            raise ValueError("unreadable refocus")
        return result

    monkeypatch.setattr(sqlite, "assembled", decode)
    submit()
    assert len(prompt["snapshots"]) == 1
    assert any("Keep the guard" in context for context in prompt["contexts"])
    assert not any("Current swarm intent" in context for context in prompt["contexts"])


@pytest.mark.feature("prompt-ledger-one-read")
def test_a_prompt_without_due_refocus_fetches_no_whole_collections(
    prompt: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm_refocus.refocus_context("prompt", "prompt")
    prompt["snapshots"].clear()
    fetched = sqlite.fetched
    keys: list[tuple[list[Any], ...]] = []

    def named(connection: Any, slug: str, parts: tuple[list[Any], ...]) -> Any:
        keys.append(parts)
        return fetched(connection, slug, parts)

    monkeypatch.setattr(sqlite, "fetched", named)
    submit()
    assert len(prompt["snapshots"]) == 1
    assert keys
    assert all(len(part) > 1 for request in keys for part in request)


@pytest.mark.feature("prompt-ledger-one-read")
def test_a_master_prompt_shares_its_due_intent_read(prompt: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    monkeypatch.setattr(swarm_refocus, "_open_lanes", lambda *args: [])
    submit()
    assert len(prompt["snapshots"]) == 1
    assert any("Keep the guard" in context for context in prompt["contexts"])
    assert any("Current swarm intent" in context for context in prompt["contexts"])


@pytest.mark.feature("prompt-ledger-one-read")
def test_the_fresh_session_probe_checks_installed_prompt_sharing(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import nullcontext

    from scripts.feature_checks import prompt_ledger_read
    from scripts.feature_checks.registered import prompt_ledger_one_read
    from scripts.swarm_ledger import prompt_read

    assert prompt_ledger_one_read.check is prompt_ledger_read.holds
    assert prompt_ledger_one_read.check()
    monkeypatch.setattr(prompt_read, "one_prompt", lambda pending: nullcontext())
    assert not prompt_ledger_one_read.check()


@pytest.mark.feature("prompt-ledger-one-read")
def test_due_refocus_reuses_the_operator_target_rows(prompt: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    fetched = sqlite.fetched
    keys: list[tuple[list[Any], ...]] = []

    def named(connection: Any, slug: str, parts: tuple[list[Any], ...]) -> Any:
        keys.append(parts)
        return fetched(connection, slug, parts)

    monkeypatch.setattr(sqlite, "fetched", named)
    submit()
    targets = [part for request in keys for part in request if part and part[0] == "tasks"]
    assert len(prompt["snapshots"]) == 1
    assert targets == [sqlite.key_parts("tasks/task")]
    assert any("Keep the guard" in context for context in prompt["contexts"])
    assert any("Current swarm intent" in context for context in prompt["contexts"])
