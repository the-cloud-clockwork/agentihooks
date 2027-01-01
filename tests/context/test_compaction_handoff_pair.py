import json
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import compaction_handoff, context_usage, doctrine_triggers, instructions_loaded, profile_chain

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
VARIABLE = "AGENTIHOOKS_COMPACTION_HANDOFF"


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr("hooks.config.COMPACTION_HANDOFF", True)
    monkeypatch.setattr(compaction_handoff, "scratch_root", lambda: tmp_path / "scratchpad")
    for name in ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK"):
        monkeypatch.delenv(name, raising=False)


def event(tmp_path: Path, **more: Any) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return {"session_id": SESSION, "cwd": str(repo), **more}


def files(tmp_path: Path) -> tuple[Path, Path]:
    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    return found


def profile_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    stamp = {"render": {"chain": ["anton", "brain"], "overlays": ["brain"]}}
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps(stamp))
    monkeypatch.setattr(doctrine_triggers, "session_home", lambda: home)
    return home


@pytest.mark.feature("compaction-handoff")
def test_the_pair_lies_in_the_scratch_folder_of_the_session(tmp_path: Path) -> None:
    data, markdown = files(tmp_path)
    assert (data.name, markdown.name) == ("compaction-handoff.json", "compaction-handoff.md")
    assert data.parent == markdown.parent
    assert data.parent.name == "session-0a1b2c3d"
    assert data.is_relative_to(tmp_path / "scratchpad")


@pytest.mark.feature("compaction-handoff")
def test_a_session_start_lays_the_markdown_once_and_never_writes_over_it(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    _, markdown = files(tmp_path)
    laid = markdown.read_text()
    for heading in ("## Intent", "## Orders in force", "## Pending work and next step", "## Key map"):
        assert heading in laid
    markdown.write_text("## Intent\nkeep the rig alive\n")
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert markdown.read_text() == "## Intent\nkeep the rig alive\n"


@pytest.mark.feature("compaction-handoff")
def test_an_order_he_typed_is_kept_word_for_word(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_home(tmp_path, monkeypatch)
    for text in ("do A period.  send ti and bring it back", "stop ther edont design anything yet"):
        compaction_handoff.order(event(tmp_path, prompt=text))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    data, _ = files(tmp_path)
    kept = json.loads(data.read_text())["orders"]
    assert [row["text"] for row in kept] == [
        "do A period.  send ti and bring it back",
        "stop ther edont design anything yet",
    ]
    assert all(row["at"] for row in kept)


@pytest.mark.feature("compaction-handoff")
def test_an_order_is_appended_to_its_own_file_and_the_json_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_home(tmp_path, monkeypatch)
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    data, _ = files(tmp_path)
    before = data.read_bytes()
    for text in ("first order", "second order\nwith two lines"):
        compaction_handoff.order(event(tmp_path, prompt=text))
    assert data.read_bytes() == before
    lines = (data.parent / compaction_handoff.ORDERS_NAME).read_text().splitlines()
    assert [json.loads(line)["text"] for line in lines] == ["first order", "second order\nwith two lines"]


@pytest.mark.feature("compaction-handoff")
def test_orders_the_json_held_before_stay_and_no_order_stands_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_home(tmp_path, monkeypatch)
    data, _ = files(tmp_path)
    data.parent.mkdir(parents=True)
    data.write_text(json.dumps({"orders": [{"at": "2026-12-31T15:59:45+00:00", "text": "an order of the first hour"}]}))
    compaction_handoff.order(event(tmp_path, prompt="a later order"))
    for _ in range(2):
        compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    kept = json.loads(data.read_text())["orders"]
    assert [row["text"] for row in kept] == ["an order of the first hour", "a later order"]


@pytest.mark.feature("compaction-handoff")
def test_two_sessions_of_one_swarm_task_keep_two_pairs(tmp_path: Path) -> None:
    seat = {"AGENTIHOOKS_SWARM": "rig", "AGENTIHOOKS_SWARM_TASK": "expert-22"}
    other = "9f8e7d6c-0000-4000-8000-000000000002"
    first = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), seat)
    second = compaction_handoff.pair(other, str(tmp_path / "repo"), seat)
    assert first and second and first[0] != second[0] and first[1] != second[1]
    shared = tmp_path / "scratchpad" / "repo" / "rig-expert-22"
    assert first[0].parent == shared / "session-0a1b2c3d"
    assert second[0].parent == shared / "session-9f8e7d6c"
    assert (first[0].name, first[1].name) == ("compaction-handoff.json", "compaction-handoff.md")


@pytest.mark.feature("compaction-handoff")
def test_two_sessions_under_one_agent_name_keep_two_pairs(tmp_path: Path) -> None:
    named = {"AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0002"}
    first = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), named)
    second = compaction_handoff.pair("9f8e7d6c-0000-4000-8000-000000000002", str(tmp_path / "repo"), named)
    assert first and second and first[0] != second[0]
    assert first[0].parent == tmp_path / "scratchpad" / "repo" / "engineer-a1b2c3-0002" / "session-0a1b2c3d"


@pytest.mark.feature("compaction-handoff")
def test_the_json_is_read_and_written_under_its_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    profile_home(tmp_path, monkeypatch)
    data, _ = files(tmp_path)
    seen: dict[str, bool] = {}

    def held(step: str) -> None:
        with Path(f"{data}.lock").open("a") as other:
            try:
                fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                seen[step] = True
            else:
                fcntl.flock(other.fileno(), fcntl.LOCK_UN)
                seen[step] = False

    read, write = compaction_handoff._read, compaction_handoff._write

    def reading(path: Path) -> dict[str, Any]:
        held("read")
        return read(path)

    def writing(path: Path, doc: dict[str, Any]) -> None:
        held("write")
        write(path, doc)

    monkeypatch.setattr(compaction_handoff, "_read", reading)
    monkeypatch.setattr(compaction_handoff, "_write", writing)
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    assert seen == {"read": True, "write": True}


@pytest.mark.feature("compaction-handoff")
def test_a_draft_another_process_left_does_not_stand_in_the_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_home(tmp_path, monkeypatch)
    data, _ = files(tmp_path)
    data.with_name(f"{data.name}.tmp").mkdir(parents=True)
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    assert json.loads(data.read_text())["compactions"][0]["trigger"] == "auto"
    assert not [path.name for path in data.parent.iterdir() if path.is_file() and path.name.endswith(".tmp")]


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_before_a_compaction_holds_the_primitives_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = profile_home(tmp_path, monkeypatch)
    rule, nested = tmp_path / "CLAUDE.md", tmp_path / "rule.md"
    for path, reasons in ((rule, ("session_start", "compact")), (nested, ("path_glob_match",))):
        path.write_text("x" * 10)
        for reason in reasons:
            instructions_loaded.record(
                {"session_id": SESSION, "file_path": str(path), "memory_type": "Project", "load_reason": reason}
            )
    context_usage.record_context_usage(SESSION, {"context_window_size": 1_000_000, "used_percentage": 60.0})
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.order(event(tmp_path, prompt="no session above 600k"))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto", transcript_path="/t/s.jsonl"))
    compaction_handoff.snapshot(event(tmp_path, trigger="manual"))
    data, markdown = files(tmp_path)
    doc = json.loads(data.read_text())
    assert doc["session"]["id"] == SESSION
    assert doc["session"]["cwd"] == str(tmp_path / "repo")
    assert doc["profile"] == {"home": str(home), "chain": ["anton", "brain"], "overlays": ["brain"]}
    assert {row["path"]: row["reason"] for row in doc["instructions"]} == {
        str(rule): "compact",
        str(nested): "path_glob_match",
    }
    assert [row["text"] for row in doc["orders"]] == ["no session above 600k"]
    assert [row["trigger"] for row in doc["compactions"]] == ["auto", "manual"]
    used = context_usage.used_tokens(SESSION)
    assert used and doc["compactions"][0]["context_tokens"] == used
    assert doc["numbers"]["compactions"] == 0
    assert doc["numbers"]["compact_at"] == 600_000
    assert doc["numbers"]["markdown_written_at"]
    assert doc["files"] == {"json": str(data), "markdown": str(markdown)}


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_names_the_window_the_harness_runs_with_beside_the_installed_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(context_usage.WINDOW_VARIABLE, "933000")
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    numbers = json.loads(files(tmp_path)[0].read_text())["numbers"]
    assert (numbers["compact_at"], numbers["harness_window"]) == (600_000, 933_000)
    monkeypatch.delenv(context_usage.WINDOW_VARIABLE)
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    numbers = json.loads(files(tmp_path)[0].read_text())["numbers"]
    assert (numbers["compact_at"], numbers["harness_window"]) == (600_000, None)


@pytest.mark.feature("compaction-handoff")
def test_the_summary_of_claude_is_pointed_at_the_pair_and_codex_is_told_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_home(tmp_path, monkeypatch)
    data, markdown = files(tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    told = compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    assert str(data) in told and str(markdown) in told
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    assert compaction_handoff.snapshot(event(tmp_path, trigger="auto")) == ""
    assert json.loads(data.read_text())["session"]["harness"] == "codex"
    assert len(json.loads(data.read_text())["compactions"]) == 2


@pytest.mark.feature("compaction-handoff")
def test_a_sub_agent_and_a_switched_off_feature_write_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_home(tmp_path, monkeypatch)
    helper = event(tmp_path, agent_id="a1", prompt="x", trigger="auto")
    for step in (compaction_handoff.start, compaction_handoff.order, compaction_handoff.snapshot):
        assert step(helper) == ""
    monkeypatch.setattr("hooks.config.COMPACTION_HANDOFF", False)
    for step in (compaction_handoff.start, compaction_handoff.order, compaction_handoff.snapshot):
        assert step(event(tmp_path, prompt="x", trigger="auto")) == ""
    assert not (tmp_path / "scratchpad").exists()


@pytest.mark.feature("compaction-handoff")
def test_the_key_map_names_every_key_the_hook_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_home(tmp_path, monkeypatch)
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    data, markdown = files(tmp_path)
    written = set(json.loads(data.read_text())) - {"version", "written_at"}
    laid = markdown.read_text()
    assert written == {
        *("session", "profile", "instructions", "orders", "numbers", "compactions", "files"),
        *("schedules", "subagents", "inbox", "tasks", "background", "gaps"),
    }
    assert all(f"| `{key}` |" in laid for key in written)


@pytest.mark.feature("compaction-handoff")
def test_the_hook_tells_what_a_step_returns_and_survives_a_failing_step(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **_how: told.append(text))
    monkeypatch.setattr(compaction_handoff, "snapshot", lambda _payload: "state lies in the pair")
    monkeypatch.setattr(compaction_handoff, "start", lambda _payload: "")

    for step in ("snapshot", "start"):
        hook_manager._compaction_handoff(step, {"session_id": SESSION})
    assert told == ["state lies in the pair"]
    for fault in (OSError("disk full"), AttributeError("no get"), TypeError("not a string")):

        def broken(_payload: dict[str, Any], fault: Exception = fault) -> str:
            raise fault

        monkeypatch.setattr(compaction_handoff, "order", broken)
        hook_manager._compaction_handoff("order", {"session_id": SESSION})


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_is_written_before_any_other_step_of_the_event_can_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_home(tmp_path, monkeypatch)

    def broken(*_given: Any) -> None:
        raise RuntimeError("connector down")

    monkeypatch.setattr(hook_manager.connectors, "compact", broken)
    with pytest.raises(RuntimeError):
        hook_manager.on_pre_compact(event(tmp_path, trigger="auto", hook_event_name="PreCompact"))
    data, _ = files(tmp_path)
    assert json.loads(data.read_text())["compactions"][0]["trigger"] == "auto"


@pytest.mark.feature("compaction-handoff")
def test_the_compaction_event_of_the_harness_writes_the_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_home(tmp_path, monkeypatch)
    hook_manager.on_pre_compact(event(tmp_path, trigger="auto", hook_event_name="PreCompact"))
    data, _ = files(tmp_path)
    assert json.loads(data.read_text())["compactions"][0]["trigger"] == "auto"


@pytest.mark.feature("compaction-handoff")
def test_the_switch_is_shipped_and_named_in_the_docs() -> None:
    shipped = json.loads((ROOT / "profiles/_base/env.defaults.json").read_text())
    assert shipped[VARIABLE] == "true"
    words = " ".join((ROOT / "docs/reference/compaction-handoff.md").read_text().split())
    assert f"`{VARIABLE}`" in words
    assert "compaction-handoff.json" in words and "compaction-handoff.md" in words
