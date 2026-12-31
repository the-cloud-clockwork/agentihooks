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
def test_an_order_he_typed_is_kept_word_for_word(tmp_path: Path) -> None:
    for text in ("do A period.  send ti and bring it back", "stop ther edont design anything yet"):
        compaction_handoff.order(event(tmp_path, prompt=text))
    data, _ = files(tmp_path)
    kept = json.loads(data.read_text())["orders"]
    assert [row["text"] for row in kept] == [
        "do A period.  send ti and bring it back",
        "stop ther edont design anything yet",
    ]
    assert all(row["at"] for row in kept)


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
    assert doc["numbers"]["compactions"] == 2
    assert doc["numbers"]["compact_at"] == 600_000
    assert doc["numbers"]["markdown_written_at"]
    assert doc["files"] == {"json": str(data), "markdown": str(markdown)}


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
    assert written == {"session", "profile", "instructions", "orders", "numbers", "compactions", "files"}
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
