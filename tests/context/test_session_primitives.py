import ast
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import (
    compaction_gate,
    compaction_handoff,
    context_usage,
    doctrine_triggers,
    profile_chain,
)
from hooks.lifecycle import helpers
from hooks.lifecycle.lease import read_lease
from scripts.inbox.store import Item

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SESSION = "0a1b2c3d-0000-4000-8000-000000000001"
KEYS = ("schedules", "subagents", "inbox", "tasks", "background", "gaps")
OUTPUT = "/tmp/claude-1000/-work/0a1b2c3d/tasks/bbhx4le7y.output"
STARTED = {"backgroundTaskId": "bbhx4le7y", "backgroundOutputPath": OUTPUT, "stdout": "", "stderr": ""}
ENDED = (
    "<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>toolu_01</tool-use-id>\n"
    "<output-file>" + OUTPUT + "</output-file>\n<status>{status}</status>\n<summary>watch ended</summary>\n"
    "</task-notification>"
)


class Mail:
    def __init__(self, items: list[Item]) -> None:
        self.items, self.asked = items, []

    def open_mail(self, receiver: str) -> list[Item]:
        self.asked.append(receiver)
        return self.items


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import inbox_delivery

    home = tmp_path / "home"
    home.mkdir()
    (home / profile_chain.RENDER_STAMP).write_text(json.dumps({"render": {"chain": ["anton"], "overlays": []}}))
    monkeypatch.setattr(doctrine_triggers, "session_home", lambda: home)
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr(context_usage, "AGENTIHOOKS_HOME", tmp_path / "state")
    monkeypatch.setattr("hooks.config.COMPACTION_HANDOFF", True)
    monkeypatch.setattr("hooks.config.COMPACTION_GATE", True)
    monkeypatch.setattr(compaction_handoff, "scratch_root", lambda: tmp_path / "scratchpad")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    for name in ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_SWARM", "AGENTIHOOKS_SWARM_TASK", "AGENTIHOOKS_QUICK_SEAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("hooks.context.session_crons.jobs", lambda now=None: {})
    monkeypatch.setattr("scripts.scheduler.Scheduler", lambda: Held([]))
    monkeypatch.setattr("scripts.inbox.cli.identity", lambda _environ=None: SESSION)
    monkeypatch.setattr(inbox_delivery, "connect", lambda _environ: Mail([]))


def event(tmp_path: Path, **more: Any) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return {"session_id": SESSION, "cwd": str(repo), **more}


def files(tmp_path: Path) -> tuple[Path, Path]:
    found = compaction_handoff.pair(SESSION, str(tmp_path / "repo"), {})
    assert found is not None
    return found


def written(tmp_path: Path) -> dict[str, Any]:
    compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    return json.loads(files(tmp_path)[0].read_text())


def kept(tmp_path: Path) -> dict[str, Any]:
    return json.loads(files(tmp_path)[0].read_text())


def called(tmp_path: Path, name: str, given: dict[str, Any], answer: object = None) -> None:
    compaction_handoff.tool(event(tmp_path, tool_name=name, tool_input=given, tool_response=answer))


class Held:
    def __init__(self, entries: list[dict[str, Any]]) -> None:
        self.entries, self.read = entries, 0

    def records(self) -> list[dict[str, Any]]:
        self.read += 1
        return self.entries


def entry(owner: str, kind: str = "cron", **more: Any) -> dict[str, Any]:
    return {
        "id": f"{kind}-{owner}",
        "kind": kind,
        "state": "ready",
        "owner": owner,
        "payload": "check the deploy",
        "due": 1798740000.0,
        "slots": [{"kind": "inbox", "address": owner, "id": "s1", "signal": None}],
        "expression": "0 9 * * *",
        "timezone": "UTC",
        "delay": 600,
        **more,
    }


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_holds_the_session_crons_and_the_schedules_the_session_owns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "antoncore-main")
    job = {"cron": "7 * * * *", "prompt": "hourly session check", "recurring": True, "at": time.time()}
    monkeypatch.setattr("hooks.context.session_crons.jobs", lambda now=None: {"45bc747a": job})
    held = Held(
        [
            entry(SESSION),
            entry("another-session"),
            entry("antoncore-main", "timer"),
            entry(SESSION, "stopwatch"),
            entry(SESSION, "timer", id="fired", state="done"),
            entry(SESSION, "interval", id="internal"),
        ]
    )
    monkeypatch.setattr("scripts.scheduler.Scheduler", lambda: held)

    schedules = written(tmp_path)["schedules"]

    assert [(row["kind"], row["id"]) for row in schedules] == [
        ("session cron", "45bc747a"),
        ("cron", f"cron-{SESSION}"),
        ("timer", "timer-antoncore-main"),
        ("stopwatch", f"stopwatch-{SESSION}"),
    ]
    assert schedules[0]["cron"] == "7 * * * *" and schedules[0]["prompt"] == "hourly session check"
    assert schedules[1]["expression"] == "0 9 * * *" and schedules[1]["timezone"] == "UTC"
    assert schedules[1]["payload"] == "check the deploy" and schedules[1]["due"] == "2026-12-31T18:00:00+00:00"
    assert schedules[3]["limit"] == 600 and held.read == 1


@pytest.mark.feature("compaction-handoff")
def test_a_workflow_schedule_is_named_as_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = {"kind": "workflow", "name": "nightly-report", "case": "", "project": "antoncore"}
    scheduled = entry(SESSION, expression="0 3 * * *", payload="workflow nightly-report", slots=[target])
    monkeypatch.setattr("scripts.scheduler.Scheduler", lambda: Held([scheduled]))

    (row,) = written(tmp_path)["schedules"]

    assert row["kind"] == "workflow schedule" and row["workflow"] == "nightly-report"
    assert row["expression"] == "0 3 * * *"


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_holds_the_live_sub_agents_and_no_ended_one(tmp_path: Path) -> None:
    live = helpers.folder(SESSION) / "a1b2c3"
    old = helpers.folder(SESSION) / "d4e5f6"
    live.parent.mkdir(parents=True)
    for record in (live, old):
        record.write_text("")
    stale = time.time() - helpers.TTL_S - 60
    os.utime(old, (stale, stale))

    subagents = written(tmp_path)["subagents"]

    assert [row["id"] for row in subagents] == ["a1b2c3"]
    assert subagents[0]["started_at"].endswith("+00:00")


@pytest.mark.feature("compaction-handoff")
def test_the_snapshot_holds_the_open_inbox_items_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = "restart the hive " * 60
    mail = Mail(
        [
            Item("in-1", "master@rig", SESSION, long, "read", 1798740000000, 1798740000000),
            Item("in-2", "slave@rig", SESSION, "for your information", "pending", 1798740060000, 1798740060000),
        ]
    )
    monkeypatch.setattr("hooks.context.inbox_delivery.connect", lambda _environ: mail)

    inbox = written(tmp_path)["inbox"]

    assert mail.asked == [SESSION]
    assert [(row["id"], row["sender"], row["state"]) for row in inbox] == [
        ("in-1", "master@rig", "read"),
        ("in-2", "slave@rig", "pending"),
    ]
    assert inbox[0]["at"] == "2026-12-31T18:00:00+00:00"
    assert long.startswith(inbox[0]["text"].removesuffix(" [cut]")) and len(inbox[0]["text"]) < 400


@pytest.mark.feature("compaction-handoff")
def test_a_source_that_does_not_answer_leaves_a_gap_and_the_rest_is_still_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(*_given: Any) -> Any:
        raise ConnectionError("the message server does not answer")

    job = {"cron": "7 * * * *", "prompt": "hourly session check", "recurring": True, "at": time.time()}
    monkeypatch.setattr("hooks.context.session_crons.jobs", lambda now=None: {"45bc747a": job})
    monkeypatch.setattr("scripts.scheduler.Scheduler", gone)
    monkeypatch.setattr("hooks.context.inbox_delivery.connect", gone)
    compaction_handoff.order(event(tmp_path, prompt="never push to main"))

    doc = written(tmp_path)

    assert set(doc["gaps"]) == {"schedules", "inbox"}
    assert "the message server does not answer" in doc["gaps"]["inbox"]
    assert [row["id"] for row in doc["schedules"]] == ["45bc747a"]
    assert doc["inbox"] == [] and doc["subagents"] == []
    assert [row["text"] for row in doc["orders"]] == ["never push to main"]
    assert doc["compactions"][0]["trigger"] == "auto"


@pytest.mark.feature("compaction-handoff")
def test_a_source_that_answers_leaves_no_gap(tmp_path: Path) -> None:
    doc = written(tmp_path)

    assert doc["gaps"] == {}
    assert all(doc[key] == [] for key in ("schedules", "subagents", "inbox", "tasks", "background"))


@pytest.mark.feature("compaction-handoff")
def test_a_background_command_is_kept_from_the_call_that_started_it(tmp_path: Path) -> None:
    command = "while true; do gh run list --limit 1; sleep 60; done"
    called(tmp_path, "Bash", {"command": command, "description": "Watch the run", "run_in_background": True}, STARTED)
    called(tmp_path, "Bash", {"command": "ls"}, {"stdout": "a", "stderr": ""})

    (row,) = kept(tmp_path)["background"]

    assert (row["id"], row["kind"], row["command"]) == ("bbhx4le7y", "command", command)
    assert row["description"] == "Watch the run" and row["output"] == OUTPUT
    assert row["started_at"].endswith("+00:00")


@pytest.mark.feature("compaction-handoff")
def test_a_codex_background_process_is_kept_by_its_session_number(tmp_path: Path) -> None:
    called(tmp_path, "Bash", {"command": "npm run dev"}, "Process running with session ID 4242\nOutput:\nready")
    called(tmp_path, "Bash", {"command": "ls"}, "Process exited with code 0\nOutput:\na")

    (row,) = kept(tmp_path)["background"]

    assert (row["id"], row["kind"], row["command"]) == ("4242", "command", "npm run dev")


@pytest.mark.feature("compaction-handoff")
def test_a_monitor_is_kept_with_the_time_it_expires(tmp_path: Path) -> None:
    given = {"description": "New inbox items", "command": "tail -f inbox.log", "timeout_ms": 1_800_000}
    called(tmp_path, "Monitor", given, {"taskId": "b0cms2cdi", "timeoutMs": 1_800_000, "persistent": False})
    called(tmp_path, "Monitor", {**given, "description": "Kept"}, {"taskId": "b1", "persistent": True})

    timed, lasting = kept(tmp_path)["background"]

    assert (timed["id"], timed["kind"], timed["command"]) == ("b0cms2cdi", "monitor", "tail -f inbox.log")
    assert timed["expires_at"] > timed["started_at"]
    assert lasting["id"] == "b1" and lasting["expires_at"] is None


@pytest.mark.parametrize("status", ["completed", "failed", "killed"])
@pytest.mark.feature("compaction-handoff")
def test_a_background_command_is_dropped_when_its_notification_says_it_ended(tmp_path: Path, status: str) -> None:
    called(tmp_path, "Bash", {"command": "sleep 600", "run_in_background": True}, STARTED)
    called(tmp_path, "Monitor", {"command": "tail -f a.log"}, {"taskId": "b0cms2cdi", "timeoutMs": 60_000})

    compaction_handoff.notice(event(tmp_path, prompt="<task-notification>\n<task-id>bbhx4le7y</task-id>\nnew line"))
    assert [row["id"] for row in kept(tmp_path)["background"]] == ["bbhx4le7y", "b0cms2cdi"]

    compaction_handoff.notice(event(tmp_path, prompt=ENDED.format(task="bbhx4le7y", status=status)))
    assert [row["id"] for row in kept(tmp_path)["background"]] == ["b0cms2cdi"]


@pytest.mark.feature("compaction-handoff")
def test_a_stopped_background_command_is_dropped(tmp_path: Path) -> None:
    called(tmp_path, "Bash", {"command": "sleep 600", "run_in_background": True}, STARTED)

    called(tmp_path, "TaskStop", {"task_id": "bbhx4le7y"}, {"message": "stopped"})

    assert kept(tmp_path)["background"] == []


@pytest.mark.feature("compaction-handoff")
def test_an_expired_monitor_is_left_out_of_the_snapshot(tmp_path: Path) -> None:
    called(tmp_path, "Monitor", {"command": "tail -f a.log"}, {"taskId": "old", "timeoutMs": 1})
    called(tmp_path, "Monitor", {"command": "tail -f b.log"}, {"taskId": "new", "timeoutMs": 3_600_000})
    time.sleep(1.1)

    assert [row["id"] for row in written(tmp_path)["background"]] == ["new"]


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        (
            "TodoWrite",
            {
                "todos": [
                    {"content": "Rotate the token", "status": "in_progress", "activeForm": "Rotating"},
                    {"content": "Write the test", "status": "completed", "activeForm": "Writing"},
                    {"content": "Land it", "status": "pending", "activeForm": "Landing"},
                ]
            },
        ),
        (
            "update_plan",
            {
                "plan": [
                    {"step": "Rotate the token", "status": "in_progress"},
                    {"step": "Write the test", "status": "completed"},
                    {"step": "Land it", "status": "pending"},
                ]
            },
        ),
    ],
)
@pytest.mark.feature("compaction-handoff")
def test_the_task_list_keeps_what_is_not_done(tmp_path: Path, tool: str, given: dict[str, Any]) -> None:
    called(tmp_path, tool, given, {})

    assert [(row["text"], row["state"]) for row in kept(tmp_path)["tasks"]] == [
        ("Rotate the token", "in_progress"),
        ("Land it", "pending"),
    ]


@pytest.mark.feature("compaction-handoff")
def test_a_created_task_is_kept_until_it_is_completed_or_deleted(tmp_path: Path) -> None:
    called(tmp_path, "TaskCreate", {"subject": "Rotate the token", "description": "all six"}, {"task": {"id": "1"}})
    called(tmp_path, "TaskCreate", {"subject": "Land it"}, {"task": {"id": "2"}})
    called(tmp_path, "TaskCreate", {"subject": "Tell the master"}, "Task #3 created successfully: Tell the master")
    called(tmp_path, "TaskUpdate", {"taskId": "1", "status": "in_progress"}, {})
    assert [(row["id"], row["text"], row["state"]) for row in kept(tmp_path)["tasks"]] == [
        ("1", "Rotate the token", "in_progress"),
        ("2", "Land it", "pending"),
        ("3", "Tell the master", "pending"),
    ]

    called(tmp_path, "TaskUpdate", {"taskId": "1", "status": "completed"}, {})
    called(tmp_path, "TaskUpdate", {"taskId": "3", "status": "deleted"}, {})

    assert [row["id"] for row in kept(tmp_path)["tasks"]] == ["2"]


@pytest.mark.feature("compaction-handoff")
def test_a_call_that_holds_no_primitive_writes_nothing_and_a_sub_agent_is_not_kept(tmp_path: Path) -> None:
    called(tmp_path, "Read", {"file_path": "/work/a.py"}, {"file": {}})
    called(tmp_path, "Bash", {"command": "ls"}, {"stdout": "a", "stderr": ""})
    compaction_handoff.notice(event(tmp_path, prompt="the hourly check fired"))
    started = {"command": "sleep 600", "run_in_background": True}
    payload = event(tmp_path, tool_name="Bash", tool_input=started, tool_response=STARTED, agent_id="a1b2c3")
    compaction_handoff.tool(payload)

    assert not files(tmp_path)[0].exists()


@pytest.mark.feature("compaction-handoff")
def test_the_key_map_and_the_docs_name_every_primitive_the_hook_writes(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    doc = written(tmp_path)
    laid = files(tmp_path)[1].read_text()
    page = (ROOT / "docs/reference/compaction-handoff.md").read_text()

    assert set(KEYS) <= set(doc)
    assert all(f"| `{key}` |" in laid for key in KEYS)
    assert all(f"`{key}`" in page for key in KEYS)


@pytest.mark.feature("compaction-handoff")
def test_the_brief_prints_the_primitives_within_its_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mail = Mail([Item(f"in-{n}", "master@rig", SESSION, "word " * 900, "read", 1, 1) for n in range(60)])
    monkeypatch.setattr("hooks.context.inbox_delivery.connect", lambda _environ: mail)
    called(tmp_path, "Bash", {"command": "sleep 600", "run_in_background": True}, STARTED)
    called(tmp_path, "TodoWrite", {"todos": [{"content": "Land it", "status": "pending"}]}, {})
    doc = written(tmp_path)
    assert [row["id"] for row in doc["inbox"]] == [f"in-{n}" for n in range(20)]
    assert doc["numbers"]["open_inbox_items"] == 60

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert brief is not None and len(brief) <= compaction_gate.BUDGET
    assert '"id": "bbhx4le7y"' in brief and '"text": "Land it"' in brief
    assert '"id": "in-0"' in brief and '"id": "in-19"' in brief
    assert "Left out of this print" not in brief
    assert "## Instruction files" in brief


@pytest.mark.feature("compaction-handoff")
def test_a_full_brief_leaves_rows_out_and_says_where_they_stand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mail = Mail([Item(f"in-{n}", "master@rig", SESSION, "word " * 900, "read", 1, 1) for n in range(20)])
    monkeypatch.setattr("hooks.context.inbox_delivery.connect", lambda _environ: mail)
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    markdown.write_text("# Compaction handoff\n" + "the deploy stays green\n" * 500)
    for number in range(40):
        compaction_handoff.order(event(tmp_path, prompt=f"order {number}: " + "keep the limit " * 20))
    called(tmp_path, "Bash", {"command": "sleep 600", "run_in_background": True}, STARTED)
    written(tmp_path)

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert brief is not None and len(brief) <= compaction_gate.BUDGET
    assert "## Instruction files" in brief and '"id": "bbhx4le7y"' in brief
    assert '"id": "in-19"' not in brief
    assert f"Left out of this print, read them in {data}:" in brief and "of `inbox`" in brief


@pytest.mark.feature("compaction-handoff")
def test_a_pair_that_holds_nothing_is_removed_with_its_pin_when_the_session_ends(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    pin = tmp_path / "state" / "compaction-handoff" / SESSION
    assert markdown.exists() and pin.exists()

    compaction_handoff.end(event(tmp_path, reason="other"))

    assert not markdown.exists() and not data.parent.exists() and not pin.exists()


@pytest.mark.parametrize("held", ["order", "markdown", "json", "other file"])
@pytest.mark.feature("compaction-handoff")
def test_a_pair_that_holds_something_is_kept_when_the_session_ends(tmp_path: Path, held: str) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    if held == "order":
        compaction_handoff.order(event(tmp_path, prompt="never push to main"))
    elif held == "markdown":
        markdown.write_text("# Compaction handoff\n\n## Intent\n\nKeep the deploy green.\n")
    elif held == "json":
        compaction_handoff.snapshot(event(tmp_path, trigger="auto"))
    else:
        (data.parent / "notes.md").write_text("mine")

    compaction_handoff.end(event(tmp_path, reason="other"))

    assert data.parent.is_dir()
    assert (tmp_path / "state" / "compaction-handoff" / SESSION).exists() or held == "other file"
    assert markdown.exists() or held == "other file"


@pytest.mark.feature("compaction-handoff")
def test_a_session_holds_the_lease_of_its_pair_folder_from_its_start(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.start(event(tmp_path, source="resume"))

    folder = files(tmp_path)[0].parent
    lease = read_lease(folder, "scratch")

    assert folder.parent.parent == tmp_path / "scratchpad"
    assert lease is not None and [holder.session_id for holder in lease.holders] == [SESSION]


@pytest.mark.feature("compaction-handoff")
def test_a_seat_session_takes_the_lease_of_the_seat_folder_and_leaves_it_at_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "expert@323133-0609")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig-grade-swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "expert-22")
    compaction_handoff.start(event(tmp_path, source="startup"))
    found = compaction_handoff.own_pair(SESSION, str(tmp_path / "repo"), os.environ)
    assert found is not None
    folder = found[0].parent
    seat = folder.parent
    assert seat.parent.parent == tmp_path / "scratchpad" and folder.name == "session-0a1b2c3d"
    lease = read_lease(seat, "scratch")
    assert lease is not None and [holder.session_id for holder in lease.holders] == [SESSION]

    compaction_handoff.end(event(tmp_path, reason="other"))

    assert not folder.exists() and seat.is_dir() and read_lease(seat, "scratch") is not None


@pytest.mark.feature("compaction-handoff")
def test_the_hook_runs_the_new_steps_and_survives_a_failing_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = {"command": "sleep 600", "run_in_background": True}
    payload = event(tmp_path, tool_name="Bash", tool_input=started, tool_response=STARTED)
    hook_manager._compaction_handoff("tool", payload)
    assert [row["id"] for row in kept(tmp_path)["background"]] == ["bbhx4le7y"]

    hook_manager._compaction_handoff("notice", event(tmp_path, prompt=ENDED.format(task="bbhx4le7y", status="killed")))
    assert kept(tmp_path)["background"] == []

    def broken(_payload: dict[str, Any]) -> str:
        raise OSError("disk full")

    for step in ("tool", "notice", "end"):
        monkeypatch.setattr(compaction_handoff, step, broken)
        hook_manager._compaction_handoff(step, payload)


@pytest.mark.feature("compaction-handoff")
def test_the_hook_handlers_hand_tool_calls_untyped_prompts_and_the_end_to_the_pair() -> None:
    tree = ast.parse((ROOT / "hooks/hook_manager.py").read_text())
    steps: dict[str, set[str]] = {}
    for function in (node for node in tree.body if isinstance(node, ast.FunctionDef)):
        for node in ast.walk(function):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_compaction_handoff":
                steps.setdefault(function.name, set()).update(
                    str(part.value) for part in ast.walk(node.args[0]) if isinstance(part, ast.Constant)
                )

    assert "tool" in steps["_scheduled_prompt"]
    assert "end" in steps["on_session_end"]
    assert {"order", "notice"} <= steps["_prompt_steps"]


@pytest.mark.feature("compaction-handoff")
def test_the_live_check_holds_the_primitives_and_the_cleanup() -> None:
    from scripts.feature_checks import compaction_handoff as live

    assert live.primitives_held() is True


@pytest.mark.feature("compaction-handoff")
def test_a_schedule_no_time_can_hold_leaves_a_gap_and_the_snapshot_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.scheduler.Scheduler", lambda: Held([entry(SESSION, due=float("inf"))]))

    doc = written(tmp_path)

    assert "OverflowError" in doc["gaps"]["schedules"]
    assert doc["schedules"] == [] and doc["compactions"][0]["trigger"] == "auto"


@pytest.mark.feature("compaction-handoff")
def test_two_sources_of_one_key_that_fail_both_stand_in_its_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(now: float | None = None) -> dict[str, Any]:
        raise OSError("the cron file is unreadable")

    def gone() -> Held:
        raise ConnectionError("the scheduler does not answer")

    monkeypatch.setattr("hooks.context.session_crons.jobs", lost)
    monkeypatch.setattr("scripts.scheduler.Scheduler", gone)

    gap = written(tmp_path)["gaps"]["schedules"]

    assert "the cron file is unreadable" in gap and "the scheduler does not answer" in gap


@pytest.mark.feature("compaction-handoff")
def test_a_markdown_that_cannot_be_read_is_kept_when_the_session_ends(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    _, markdown = files(tmp_path)
    markdown.unlink()
    markdown.mkdir()

    compaction_handoff.end(event(tmp_path, reason="other"))

    assert markdown.is_dir() and (tmp_path / "state" / "compaction-handoff" / SESSION).exists()


@pytest.mark.feature("compaction-handoff")
def test_the_pin_keeps_the_transcript_of_the_session_beside_its_folder(tmp_path: Path) -> None:
    compaction_handoff.order(event(tmp_path, prompt="never push to main"))
    pin = tmp_path / "state" / "compaction-handoff" / SESSION
    folder = files(tmp_path)[0].parent
    assert pin.read_text().splitlines() == [str(folder)]

    talk = tmp_path / "talk.jsonl"
    compaction_handoff.start(event(tmp_path, source="resume", transcript_path=str(talk)))
    compaction_handoff.start(event(tmp_path, source="resume", transcript_path=str(tmp_path / "other.jsonl")))

    assert pin.read_text().splitlines() == [str(folder), str(talk)]
    assert compaction_handoff.own_pair(SESSION, "/elsewhere", {}) == files(tmp_path)


@pytest.mark.feature("compaction-handoff")
def test_every_background_command_is_kept_and_the_brief_leaves_the_oldest_out(tmp_path: Path) -> None:
    for number in range(60):
        answer = {"backgroundTaskId": f"b{number:02d}", "backgroundOutputPath": OUTPUT}
        called(tmp_path, "Bash", {"command": "x" * 2000, "run_in_background": True}, answer)
    data = files(tmp_path)[0]

    background = written(tmp_path)["background"]
    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert [row["id"] for row in background] == [f"b{number:02d}" for number in range(60)]
    assert all(len(row["command"]) < 400 for row in background)
    assert brief is not None and len(brief) <= compaction_gate.BUDGET
    assert '"id": "b59"' in brief and '"id": "b00"' not in brief
    assert f"Left out of this print, read them in {data}:" in brief and "of `background`" in brief


@pytest.mark.feature("compaction-handoff")
def test_one_order_longer_than_the_brief_is_cut_and_the_rest_still_prints(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    compaction_handoff.order(event(tmp_path, prompt="keep the limit " * 2000))
    written(tmp_path)
    orders = files(tmp_path)[0].with_name("compaction-handoff.orders.jsonl")

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert brief is not None and len(brief) <= compaction_gate.BUDGET
    assert "keep the limit keep the limit" in brief
    assert f"[cut here, the whole text stands in {orders}]" in brief
    assert "## State the hooks keep" in brief and '"trigger": "auto"' in brief
    assert "## Instruction files" in brief


PREPARED = "Prepared by the harness with no compaction after it: 1, the last at 2026-12-31T18:05:53+00:00."


def clock(monkeypatch: pytest.MonkeyPatch, time: str) -> None:
    monkeypatch.setattr(compaction_handoff, "_now", lambda: f"{time}+00:00")


def used(percent: float) -> int | None:
    context_usage.record_context_usage(SESSION, {"context_window_size": 1_000_000, "used_percentage": percent})
    return context_usage.used_tokens(SESSION)


@pytest.mark.feature("compaction-handoff")
def test_a_compaction_the_harness_prepared_and_never_made_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:05:53")
    doc = written(tmp_path)

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert [row["trigger"] for row in doc["compactions"]] == ["auto"]
    assert "confirmed_at" not in doc["compactions"][0] and doc["numbers"]["compactions"] == 0
    assert brief is not None and "No compaction is recorded yet." in brief and PREPARED in brief


@pytest.mark.feature("compaction-handoff")
def test_the_session_start_after_a_compaction_confirms_the_row_the_harness_prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:05:53")
    prepared = used(52.0)
    written(tmp_path)
    clock(monkeypatch, "2026-12-31T18:40:00")
    cut = used(60.0)

    compaction_handoff.start(event(tmp_path, source="compact"))

    doc = kept(tmp_path)
    (row,) = doc["compactions"]
    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert (row["at"], row["confirmed_at"]) == ("2026-12-31T18:05:53+00:00", "2026-12-31T18:40:00+00:00")
    assert prepared != cut and (row["context_tokens"], row["context_tokens_at_cut"]) == (prepared, cut)
    assert doc["numbers"]["compactions"] == 1
    assert brief is not None and f"Last compaction: 2026-12-31T18:40:00+00:00, auto, {cut} tokens at the cut" in brief
    assert "Prepared by the harness" not in brief


@pytest.mark.feature("compaction-handoff")
def test_a_later_compaction_leaves_the_row_that_never_happened_out_of_the_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:05:53")
    written(tmp_path)
    clock(monkeypatch, "2026-12-31T19:00:00")
    written(tmp_path)
    compaction_handoff.start(event(tmp_path, source="compact"))
    assert compaction_gate.check("Bash", {"command": "git push origin HEAD"}, SESSION)
    assert compaction_gate.check("Bash", {"command": "agentihooks compaction brief"}, SESSION) is None

    doc = kept(tmp_path)
    first, second = doc["compactions"]
    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    assert "confirmed_at" not in first and "gate_lifted_at" not in first
    assert second["confirmed_at"] and second["refused"] == 1 and second["gate_lifted_at"]
    assert doc["numbers"]["compactions"] == 1
    assert brief is not None and "Last compaction: 2026-12-31T19:00:00+00:00" in brief and PREPARED in brief


@pytest.mark.feature("compaction-handoff")
def test_the_state_is_written_again_when_the_compaction_is_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:05:53")
    assert written(tmp_path)["inbox"] == []
    mail = Mail([Item("in-late", "master@rig", SESSION, "land it today", "read", 1, 1)])
    monkeypatch.setattr("hooks.context.inbox_delivery.connect", lambda _environ: mail)
    clock(monkeypatch, "2026-12-31T18:40:00")

    compaction_handoff.start(event(tmp_path, source="compact"))

    doc = kept(tmp_path)
    assert [row["id"] for row in doc["inbox"]] == ["in-late"] and doc["numbers"]["open_inbox_items"] == 1
    assert doc["written_at"] == "2026-12-31T18:40:00+00:00"


@pytest.mark.feature("compaction-handoff")
def test_a_compaction_no_event_announced_is_recorded_and_counted_by_its_session_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:40:00")
    compaction_handoff.start(event(tmp_path, source="compact"))
    clock(monkeypatch, "2026-12-31T20:10:00")
    compaction_handoff.start(event(tmp_path, source="compact"))

    doc = kept(tmp_path)

    assert [(row["at"], row["confirmed_at"], row["trigger"]) for row in doc["compactions"]] == [
        ("2026-12-31T18:40:00+00:00", "2026-12-31T18:40:00+00:00", None),
        ("2026-12-31T20:10:00+00:00", "2026-12-31T20:10:00+00:00", None),
    ]
    assert doc["numbers"]["compactions"] == 2 and doc["session"]["id"] == SESSION


@pytest.mark.parametrize("source", ["startup", "resume", "clear"])
@pytest.mark.feature("compaction-handoff")
def test_a_plain_session_start_confirms_no_row(tmp_path: Path, source: str) -> None:
    written(tmp_path)

    compaction_handoff.start(event(tmp_path, source=source))

    doc = kept(tmp_path)
    assert "confirmed_at" not in doc["compactions"][0] and doc["numbers"]["compactions"] == 0


PUSH = {"command": "git push origin HEAD"}
BRIEF = {"command": "agentihooks compaction brief"}


@pytest.mark.feature("compaction-handoff")
def test_the_gate_writes_on_the_compaction_that_happened_and_never_on_a_prepared_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, "2026-12-31T18:05:53")
    written(tmp_path)
    clock(monkeypatch, "2026-12-31T18:40:00")
    compaction_handoff.start(event(tmp_path, source="compact"))
    clock(monkeypatch, "2026-12-31T18:41:00")
    written(tmp_path)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None

    doc = kept(tmp_path)
    first, second = doc["compactions"]
    assert first["confirmed_at"] and first["refused"] == 1 and first["gate_lifted_at"]
    assert not {"confirmed_at", "refused", "gate_lifted_at"} & set(second)
    assert doc["numbers"]["compactions"] == 1


@pytest.mark.feature("compaction-handoff")
def test_the_gate_closes_though_the_confirmation_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_given: Any) -> None:
        raise OSError("no space left on device")

    compaction_handoff.start(event(tmp_path, source="startup"))
    monkeypatch.setattr(compaction_handoff, "_write", full)

    with pytest.raises(OSError):
        compaction_handoff.start(event(tmp_path, source="compact"))

    assert compaction_gate.check("Bash", PUSH, SESSION)


def boundary(**more: Any) -> str:
    cut = {"trigger": "auto", "preTokens": 600_412, "postTokens": 91_300, "precomputed": True}
    return json.dumps({"type": "system", "subtype": "compact_boundary", "compactMetadata": cut, **more}) + "\n"


@pytest.mark.parametrize(
    ("recorded", "counted"),
    [(boundary(), 1), (boundary(isSidechain=True, agentId="a1"), 0), ("", 0)],
    ids=["its own", "of a sub agent", "none"],
)
@pytest.mark.feature("compaction-handoff")
def test_only_a_compaction_the_record_of_the_session_holds_is_counted(
    tmp_path: Path, recorded: str, counted: int
) -> None:
    record = tmp_path / f"{SESSION}.jsonl"
    record.write_text(boundary() + json.dumps({"type": "user"}) + "\n")
    compaction_handoff.snapshot(event(tmp_path, trigger="auto", transcript_path=str(record)))
    compaction_handoff.start(event(tmp_path, source="compact", transcript_path=str(record)))
    with record.open("a") as lines:
        lines.write(recorded)
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None

    doc = kept(tmp_path)
    (row,) = doc["compactions"]
    assert doc["numbers"]["compactions"] == counted and compaction_handoff.happened(row) is bool(counted)
    assert row["refused"] == 1 and row["gate_lifted_at"]
    assert (row.get("pre_tokens"), row.get("post_tokens"), row.get("prepared_ahead")) == (
        (600_412, 91_300, True) if counted else (None, None, None)
    )
    assert row.get("not_in_record") is (None if counted else True)


@pytest.mark.feature("compaction-handoff")
def test_a_session_without_a_record_keeps_the_compaction_its_start_confirmed(tmp_path: Path) -> None:
    written(tmp_path)
    compaction_handoff.start(event(tmp_path, source="compact", transcript_path=str(tmp_path / "gone.jsonl")))
    assert compaction_gate.check("Bash", PUSH, SESSION)
    assert compaction_gate.check("Bash", BRIEF, SESSION) is None

    doc = kept(tmp_path)
    assert doc["numbers"]["compactions"] == 1 and compaction_handoff.happened(doc["compactions"][0])


@pytest.mark.feature("compaction-handoff")
def test_what_the_agent_wrote_inside_the_key_map_section_is_printed_and_keeps_the_pair(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    markdown.write_text(compaction_handoff.TEMPLATE + "\nNever roll the hive before the backup.\n")

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    compaction_handoff.end(event(tmp_path, reason="other"))

    assert brief is not None and "Never roll the hive before the backup." in brief
    assert "It still is the empty template" not in brief and markdown.exists()


@pytest.mark.feature("compaction-handoff")
def test_an_untouched_markdown_with_an_older_key_map_still_counts_as_empty(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    head = compaction_handoff.TEMPLATE.split("## Key map")[0]
    markdown.write_text(head + OLDER_MAP)

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    compaction_handoff.end(event(tmp_path, reason="other"))

    assert brief is not None and "It still is the empty template" in brief
    assert not markdown.exists() and not data.parent.exists()


OLDER_MAP = "## Key map\n\n| JSON key | Holds | After a compaction |\n|---|---|---|\n| `session` | An older row | - |\n"


@pytest.mark.parametrize(
    "laid",
    [
        "# Compaction handoff\n\n## Intent\n\nKeep the deploy green.\n",
        "# Compaction handoff\n\n## Intent\n\nKeep the deploy green.\n\n" + OLDER_MAP,
        "# Compaction handoff\n\n## Intent\n\nKeep the deploy green.\n" + "the deploy stays green\n" * 900 + OLDER_MAP,
    ],
    ids=["no key map", "an older key map", "a long text with an older key map"],
)
@pytest.mark.feature("compaction-handoff")
def test_the_brief_prints_the_key_map_of_this_code_whatever_the_markdown_holds(tmp_path: Path, laid: str) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    files(tmp_path)[1].write_text(laid)
    rows = [line for line in compaction_handoff.TEMPLATE.splitlines() if line.startswith("| `")]

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})

    assert brief is not None and len(brief) <= compaction_gate.BUDGET
    assert "Keep the deploy green." in brief and "An older row" not in brief
    assert len(rows) == 13 and all(brief.count(row) == 1 for row in rows)


@pytest.mark.feature("compaction-handoff")
def test_what_the_agent_wrote_below_the_key_map_is_printed_and_keeps_the_pair(tmp_path: Path) -> None:
    compaction_handoff.start(event(tmp_path, source="startup"))
    data, markdown = files(tmp_path)
    markdown.write_text(compaction_handoff.TEMPLATE + "\n## Late notes\n\nNever roll the hive before the backup.\n")

    brief = compaction_gate.brief(SESSION, str(tmp_path / "repo"), {})
    compaction_handoff.end(event(tmp_path, reason="other"))

    assert brief is not None and "Never roll the hive before the backup." in brief
    assert "It still is the empty template" not in brief and markdown.exists()


@pytest.mark.feature("compaction-handoff")
def test_the_key_map_and_the_docs_say_which_row_is_a_compaction_that_happened() -> None:
    laid = compaction_handoff.TEMPLATE.splitlines()
    row = next(line for line in laid if line.startswith("| `compactions` |"))
    page = (ROOT / "docs/reference/compaction-handoff.md").read_text()

    assert "`confirmed_at`" in row and "`confirmed_at`" in page and "`context_tokens_at_cut`" in page


@pytest.mark.feature("compaction-handoff")
def test_the_live_check_holds_that_only_a_confirmed_compaction_counts() -> None:
    from scripts.feature_checks import compaction_handoff as feature

    assert feature.confirmed_held() is True
    assert feature.confirmed_held in feature.PARTS
