"""Refusal trace: each refusal a guard makes is recorded once with the guard's name, and counted per guard."""

import json
import sys
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path
from traceback import walk_stack
from types import FrameType, SimpleNamespace

import pytest

from hooks.context import conditions, refusal_trace
from hooks.hook_manager import BlockAction
from scripts import trace_cli
from scripts.trace_cli import main as trace

pytestmark = [pytest.mark.unit]

SID = "sess-refusal-1"
PAYLOAD = {"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "Bash"}
GUARD = {"file": "pre-bash.guard.sh", "path": "/x/pre-bash.guard.sh"}


@pytest.fixture(autouse=True)
def event(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import hook_process

    monkeypatch.setattr(hook_process, "active", True)
    refusal_trace.begin(dict(PAYLOAD))


def _rows(session: str = SID) -> list[dict]:
    path = refusal_trace.folder() / f"{session}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


def _guard_refuses() -> None:
    raise BlockAction("BLOCKED: not here")


def _blocked() -> BlockAction:
    try:
        try:
            _guard_refuses()
        except BlockAction as inner:
            raise BlockAction(f"{inner}\n\nbuffered context") from inner
    except BlockAction as outer:
        return outer
    raise AssertionError("the guard did not refuse")


def _emit(decision: str | None) -> None:
    refusal_trace.decision("PermissionRequest", decision, "the question tool is off")


def _prompt_guard(decision: str | None = "deny") -> None:
    _emit(decision)


def _past(rows: list[tuple[str, str, str]]) -> None:
    refusal_trace.folder().mkdir(parents=True, exist_ok=True)
    for session, at, guard in rows:
        with (refusal_trace.folder() / f"{session}.jsonl").open("a") as file:
            file.write(json.dumps({"at": at, "guard": guard, "event": "PreToolUse", "tool": "Bash"}) + "\n")


@pytest.mark.feature("guard-refusal-record")
def test_a_condition_that_refuses_is_recorded_by_its_file() -> None:
    conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "not on this\n branch"})])
    [row] = _rows()
    assert (row["guard"], row["event"], row["tool"], row["step"]) == (
        "condition pre-bash.guard.sh",
        "PreToolUse",
        "Bash",
        "pre",
    )
    assert row["text"] == "not on this branch"
    assert row["at"].endswith("Z")


@pytest.mark.feature("guard-refusal-record")
def test_a_condition_that_denies_in_its_answer_is_recorded_too() -> None:
    owner = {"file": "pre-write.owner.py", "path": "/x/pre-write.owner.py"}
    answer = json.dumps({"decision": "deny", "reason": "ask the owner"})
    conditions.merge("pre", dict(PAYLOAD), [(owner, {"returncode": 0, "stdout": answer})])
    [row] = _rows()
    assert (row["guard"], row["text"]) == ("condition pre-write.owner.py", "ask the owner")


@pytest.mark.feature("guard-refusal-record")
def test_a_condition_that_allows_leaves_no_row() -> None:
    conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 0, "stdout": ""})])
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_a_secret_in_the_reason_is_not_written() -> None:
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": f"no file may hold {key}"})])
    [row] = _rows()
    assert key not in row["text"]
    assert row["text"].startswith("no file may hold [REDACTED:")


@pytest.mark.feature("guard-refusal-record")
def test_a_block_is_recorded_by_the_function_that_raised_it_through_a_second_raise() -> None:
    refusal_trace.block("PreToolUse", _blocked())
    [row] = _rows()
    assert row["guard"] == "test_refusal_trace._guard_refuses"
    assert (row["event"], row["tool"], row["step"]) == ("PreToolUse", "Bash", "")
    assert row["text"] == "BLOCKED: not here buffered context"


@pytest.mark.feature("guard-refusal-record")
def test_the_block_that_carries_a_condition_out_is_not_counted_again() -> None:
    conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    refusal_trace.block("PreToolUse", _blocked())
    _prompt_guard()
    assert [row["guard"] for row in _rows()] == ["condition pre-bash.guard.sh"]


@pytest.mark.feature("guard-refusal-record")
def test_a_block_and_the_deny_it_emits_make_one_row() -> None:
    refusal_trace.block("PreToolUse", _blocked())
    _prompt_guard()
    assert [row["guard"] for row in _rows()] == ["test_refusal_trace._guard_refuses"]


@pytest.mark.feature("guard-refusal-record")
def test_the_next_event_is_recorded_again() -> None:
    refusal_trace.block("PreToolUse", _blocked())
    refusal_trace.begin(dict(PAYLOAD))
    refusal_trace.block("PreToolUse", _blocked())
    assert len(_rows()) == 2


@pytest.fixture
def without_trampoline_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    """In a mutated copy the trampoline adds its own frames below the caller; leave them out of the stack."""
    if not hasattr(refusal_trace.decision, "__wrapped__"):
        return
    trampoline = refusal_trace.decision.__code__.co_filename

    def frame(depth: int) -> FrameType:
        frames = (found for found, _ in walk_stack(sys._getframe(1)) if found.f_code.co_filename != trampoline)
        return next(islice(frames, depth, None))

    monkeypatch.setattr(refusal_trace, "sys", SimpleNamespace(_getframe=frame))


@pytest.mark.feature("guard-refusal-record")
@pytest.mark.usefixtures("without_trampoline_frames")
def test_a_deny_that_leaves_as_a_decision_is_recorded_by_its_caller() -> None:
    _prompt_guard()
    [row] = _rows()
    assert (row["guard"], row["event"], row["text"]) == (
        "test_refusal_trace._prompt_guard",
        "PermissionRequest",
        "the question tool is off",
    )


@pytest.mark.feature("guard-refusal-record")
@pytest.mark.parametrize("decision", ["allow", "ask", None])
def test_a_decision_that_does_not_deny_leaves_no_row(decision: str | None) -> None:
    _prompt_guard(decision)
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_a_refusal_without_a_session_is_still_recorded() -> None:
    refusal_trace.begin({"hook_event_name": "Stop"})
    refusal_trace.block("Stop", _blocked())
    [row] = _rows("unknown")
    assert (row["event"], row["tool"]) == ("Stop", "")


@pytest.mark.feature("guard-refusal-record")
def test_a_record_that_cannot_be_written_never_stops_the_refusal(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    occupied = tmp_path / "a-file"
    occupied.write_text("")
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(occupied))
    refusal_trace.block("PreToolUse", _blocked())
    refused = conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    _prompt_guard()
    assert (refused.decisions, _rows()) == (["deny"], [])


@pytest.mark.feature("guard-refusal-record")
@pytest.mark.parametrize("part", ["_write", "_raised_in", "_named"])
def test_a_record_that_breaks_in_any_way_leaves_the_refusal_as_it_was(
    monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("the record broke")

    monkeypatch.setattr(refusal_trace, part, broken)
    refusal_trace.block("PreToolUse", _blocked())
    refusal_trace.begin(dict(PAYLOAD))
    refused = conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    refusal_trace.begin(dict(PAYLOAD))
    _prompt_guard()
    assert refused.decisions == ["deny"]


@pytest.mark.feature("guard-refusal-record")
def test_two_conditions_that_refuse_one_call_are_two_rows_and_the_block_that_carries_them_none() -> None:
    owner = {"file": "pre-bash.owner.sh", "path": "/x/pre-bash.owner.sh"}
    refused = {"returncode": 2, "stderr": "no"}
    conditions.merge("pre", dict(PAYLOAD), [(GUARD, refused), (owner, refused)])
    refusal_trace.block("PreToolUse", _blocked())
    assert [row["guard"] for row in _rows()] == ["condition pre-bash.guard.sh", "condition pre-bash.owner.sh"]


@pytest.mark.feature("guard-refusal-record")
def test_refusals_are_counted_per_guard_with_the_last_time() -> None:
    _past(
        [
            ("s1", "2026-12-25T10:00:00Z", "condition a.sh"),
            ("s2", "2026-12-25T12:00:00Z", "condition a.sh"),
            ("s1", "2026-12-25T11:00:00Z", "venv_guard.check"),
        ]
    )
    assert refusal_trace.counts() == {
        "condition a.sh": {"count": 2, "last": "2026-12-25T12:00:00Z"},
        "venv_guard.check": {"count": 1, "last": "2026-12-25T11:00:00Z"},
    }
    assert refusal_trace.counts(since="2026-12-25T11:30:00Z") == {
        "condition a.sh": {"count": 1, "last": "2026-12-25T12:00:00Z"},
    }


@pytest.mark.feature("guard-refusal-record")
def test_trace_refusals_lists_each_guard_with_its_count_and_last_time(capsys: pytest.CaptureFixture[str]) -> None:
    _past(
        [
            ("s1", "2026-12-25T11:00:00Z", "venv_guard.check"),
            ("s1", "2026-12-25T10:00:00Z", "condition a.sh"),
            ("s2", "2026-12-25T12:00:00Z", "condition a.sh"),
        ]
    )
    assert trace(["refusals"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "condition a.sh\t2\t2026-12-25T12:00:00Z",
        "venv_guard.check\t1\t2026-12-25T11:00:00Z",
    ]


@pytest.mark.feature("guard-refusal-record")
def test_trace_refusals_keeps_only_the_last_hours(capsys: pytest.CaptureFixture[str]) -> None:
    _past([("s1", "2020-01-01T00:00:00Z", "condition old.sh")])
    refusal_trace.block("PreToolUse", _blocked())
    assert trace(["refusals", "--hours", "1"]) == 0
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith("test_refusal_trace._guard_refuses\t1\t")


@pytest.mark.feature("guard-refusal-record")
def test_a_deny_at_the_start_step_is_not_a_refusal() -> None:
    payload = {"session_id": SID, "hook_event_name": "SessionStart"}
    refused = conditions.merge("start", payload, [(GUARD, {"returncode": 2, "stderr": "no"})])
    assert refused.decisions == ["deny"]
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_a_post_deny_the_target_can_rewrite_is_still_a_refusal() -> None:
    refused = conditions.merge("post", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    assert refused.decisions == ["deny"]
    [row] = _rows()
    assert (row["guard"], row["step"]) == ("condition pre-bash.guard.sh", "post")


@pytest.mark.feature("guard-refusal-record")
def test_a_post_deny_the_target_cannot_rewrite_is_not_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    refused = conditions.merge("post", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    assert refused.decisions == ["deny"]
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_an_ask_a_target_cannot_honor_is_recorded_by_its_condition_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    answer = json.dumps({"decision": "ask", "reason": "confirm with the operator"})
    refused = conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 0, "stdout": answer})])
    assert refused.decision == "ask"
    [row] = _rows()
    assert (row["guard"], row["text"]) == ("condition pre-bash.guard.sh", "confirm with the operator")
    refusal_trace.block("PreToolUse", _blocked())
    assert [r["guard"] for r in _rows()] == ["condition pre-bash.guard.sh"]


@pytest.mark.feature("guard-refusal-record")
def test_an_ask_a_target_honors_is_not_a_refusal() -> None:
    answer = json.dumps({"decision": "ask", "reason": "confirm with the operator"})
    refused = conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 0, "stdout": answer})])
    assert refused.decision == "ask"
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_a_refusal_outside_a_hook_process_is_not_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import hook_process

    monkeypatch.setattr(hook_process, "active", False)
    refused = conditions.merge("pre", dict(PAYLOAD), [(GUARD, {"returncode": 2, "stderr": "no"})])
    assert refused.decisions == ["deny"]
    assert _rows() == []


@pytest.mark.feature("guard-refusal-record")
def test_trace_refusals_help_names_the_verb_and_that_hours_zero_keeps_every_row(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert "refusals" in trace_cli.VERBS
    with pytest.raises(SystemExit):
        trace(["refusals", "--help"])
    out = capsys.readouterr().out
    assert "each guard that refused" in out.lower()
    assert "every row still kept" in out
    assert "14 days" in out


def _stored(home: Path, session: str) -> dict[str, str]:
    """The one row of a session at its literal place under the home, after its time was checked as UTC and now."""
    [line] = (home / "refusals" / f"{session}.jsonl").read_text().splitlines()
    row = json.loads(line)
    assert abs(datetime.now(timezone.utc) - datetime.fromisoformat(row.pop("at"))) < timedelta(minutes=1)
    return row


def _home() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME)


@pytest.mark.feature("guard-refusal-record")
def test_the_stored_row_of_a_block_holds_the_event_that_was_blocked() -> None:
    refusal_trace.block("PermissionRequest", _blocked())
    assert _stored(_home(), SID) == {
        "guard": "test_refusal_trace._guard_refuses",
        "event": "PermissionRequest",
        "tool": "Bash",
        "step": "",
        "text": "BLOCKED: not here buffered context",
    }


@pytest.mark.feature("guard-refusal-record")
@pytest.mark.usefixtures("without_trampoline_frames")
def test_the_stored_row_of_a_deny_holds_every_field_and_the_block_after_it_adds_none() -> None:
    _prompt_guard()
    refusal_trace.block("PermissionRequest", _blocked())
    assert _stored(_home(), SID) == {
        "guard": "test_refusal_trace._prompt_guard",
        "event": "PermissionRequest",
        "tool": "Bash",
        "step": "",
        "text": "the question tool is off",
    }


@pytest.mark.feature("guard-refusal-record")
@pytest.mark.usefixtures("without_trampoline_frames")
def test_the_stored_row_of_an_unparsed_payload_holds_every_field_of_that_payload() -> None:
    def parser() -> None:
        refusal_trace.unparsed("not\nvalid JSON", {"session_id": "late", "tool_name": "Write"}, "PreToolUse")

    parser()
    assert _stored(_home(), "late") == {
        "guard": "test_refusal_trace.parser",
        "event": "PreToolUse",
        "tool": "Write",
        "step": "",
        "text": "not valid JSON",
    }


@pytest.mark.feature("guard-refusal-record")
def test_a_condition_on_a_payload_that_names_no_event_or_tool_stores_them_empty() -> None:
    refusal_trace.condition({"session_id": SID}, "pre-bash.guard.sh", "pre", "no")
    assert _stored(_home(), SID) == {
        "guard": "condition pre-bash.guard.sh",
        "event": "",
        "tool": "",
        "step": "pre",
        "text": "no",
    }


@pytest.mark.feature("guard-refusal-record")
def test_a_session_name_is_made_safe_for_the_file_and_keeps_its_letters() -> None:
    refusal_trace.begin({**PAYLOAD, "session_id": "Team A/7"})
    refusal_trace.block("PreToolUse", _blocked())
    assert [path.name for path in (_home() / "refusals").iterdir()] == ["Team_A_7.jsonl"]


@pytest.mark.feature("guard-refusal-record")
def test_a_secret_is_not_written_when_the_secret_scan_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.SECRETS_MODE", "off")
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    refusal_trace.block("PreToolUse", BlockAction(f"no file may hold {key}"))
    row = _stored(_home(), SID)
    assert key not in row["text"]
    assert row["text"].startswith("no file may hold [REDACTED:")


@pytest.mark.feature("guard-refusal-record")
def test_a_refusal_is_recorded_when_the_home_does_not_exist_yet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    home = tmp_path / "new" / "home"
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(home))
    refusal_trace.block("PreToolUse", _blocked())
    assert _stored(home, SID)["guard"] == "test_refusal_trace._guard_refuses"


@pytest.mark.feature("guard-refusal-record")
def test_a_block_that_was_never_raised_is_recorded_under_an_unknown_guard() -> None:
    refusal_trace.block("PreToolUse", BlockAction("no"))
    assert _stored(_home(), SID)["guard"] == "unknown"


@pytest.mark.feature("guard-refusal-record")
def test_a_record_that_cannot_be_written_is_named_in_the_hook_log_with_its_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    occupied = tmp_path / "a-file"
    occupied.write_text("")
    hook_log = tmp_path / "hooks.log"
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", str(occupied))
    monkeypatch.setattr("hooks.common.LOG_ENABLED", True)
    monkeypatch.setattr("hooks.common.LOG_FILE", str(hook_log))
    refusal_trace.block("PreToolUse", _blocked())
    [entry] = [json.loads(line) for line in hook_log.read_text().splitlines()]
    assert entry["message"] == "refusal trace record failed"
    assert list(entry["payload"]) == ["error"]
    assert str(occupied / "refusals") in entry["payload"]["error"]


@pytest.mark.feature("guard-refusal-record")
def test_a_record_that_breaks_is_logged_with_what_broke_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("the record broke")

    monkeypatch.setattr(refusal_trace, "_write", broken)
    refusal_trace.block("PreToolUse", _blocked())
    [record] = [record for record in caplog.records if record.name == "hooks.context.refusal_trace"]
    assert record.getMessage() == "refusal trace record failed"
    assert record.exc_info and str(record.exc_info[1]) == "the record broke"


@pytest.mark.feature("guard-refusal-record")
def test_a_stored_row_without_a_time_is_counted_and_one_without_a_guard_is_not() -> None:
    _past([("s1", "", "condition a.sh"), ("s1", "2026-12-25T10:00:00Z", "")])
    assert refusal_trace.counts() == {"condition a.sh": {"count": 1, "last": ""}}


@pytest.mark.feature("guard-refusal-record")
def test_a_refusal_at_the_first_moment_of_the_window_is_counted() -> None:
    at = "2026-12-25T10:00:00Z"
    _past([("s1", at, "condition a.sh")])
    assert refusal_trace.counts(since=at) == {"condition a.sh": {"count": 1, "last": at}}


@pytest.mark.feature("guard-refusal-record")
def test_the_start_of_the_window_is_that_many_hours_ago_in_utc() -> None:
    start = refusal_trace.hours_ago(2)
    assert start.endswith("Z")
    assert abs(datetime.now(timezone.utc) - timedelta(hours=2) - datetime.fromisoformat(start)) < timedelta(minutes=1)
