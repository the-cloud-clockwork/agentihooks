"""The Session Root Cron of a quick swarm master: its one text, the file of session crons the hook writes, the tell at
start and stop while that file holds none, the reminders kept in the quick folder and the lines that follow a firing."""

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import quick_root_cron, quick_swarm, session_crons
from scripts.events.redis_state import RedisStateStore
from scripts.feature_checks import session_root_cron
from scripts.quick import cli, registry, root_cron, seeds
from scripts.quick.member import Member
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import QuickSlot
from scripts.swarm import fresh_proof
from tests.quick import live_swarm
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
CALL = {"cron": "*/30 * * * *", "recurring": True, "prompt": root_cron.PROMPT}
OWN = ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_QUICK_SEAT", "AGENTIHOOKS_QUICK_DIR", "AGENTIHOOKS_TARGET")
OUTSIDE = ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_QUICK_SWARM", "HERDR_PANE_ID")
SPACED = "  " + root_cron.PROMPT.replace(". 2. ", ".\n2. ") + " "
CREW = "Crew, measured by code:\n- eng-1: no sign of life was kept of it yet."


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A live quick swarm on this host; this session holds no seat of it yet."""
    for name in (*OWN, *OUTSIDE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    quick = tmp_path / "quick"
    live_swarm.up(quick, os.environ)
    return quick


@pytest.fixture
def master(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This session is the master of the quick swarm, known by its pane."""
    monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
    return folder


def _create(job: str = "j1", **changed: Any) -> bool:
    payload = {"tool_name": "CronCreate", "tool_input": {**CALL, **changed}, "tool_response": {"id": job}}
    return session_crons.record(payload)


@pytest.mark.feature("quick-session-root-cron")
def test_the_cron_is_named_fires_every_30_minutes_and_carries_his_three_checks() -> None:
    assert root_cron.NAME == "Session Root Cron"
    assert root_cron.EXPR == "*/30 * * * *"
    assert root_cron.PROMPT.startswith("Session Root Cron of this quick swarm master, every 30 minutes. ")
    assert "1. Check for crew members idle or unresponsive." in root_cron.PROMPT
    assert "2. Check for monitors stale or stuck." in root_cron.PROMPT
    assert (
        "3. Every crew member that is not responsive for longer than one hour is replaced in place on its pane, "
        "with its handoff for the next agent." in root_cron.PROMPT
    )
    assert not set("'\"`$\\\n") & set(root_cron.PROMPT)
    assert root_cron.CALL == (
        f'CronCreate with cron "*/30 * * * *", recurring true and this prompt, word for word: {root_cron.PROMPT}'
    )


@pytest.mark.feature("quick-session-root-cron")
@pytest.mark.parametrize(
    ("changed", "named"),
    [
        ({}, True),
        ({"prompt": SPACED}, True),
        ({"recurring": None}, True),
        ({"recurring": False}, False),
        ({"cron": "*/5 * * * *"}, False),
        ({"prompt": f"{root_cron.PROMPT} And deploy every hour."}, False),
        ({"prompt": "Session Root Cron"}, False),
    ],
    ids=["exact", "spaces", "recurring-default", "one-shot", "other-pace", "more-words", "name-alone"],
)
def test_only_the_call_word_for_word_is_the_session_root_cron(changed: dict[str, Any], named: bool) -> None:
    assert root_cron.named({**CALL, **changed}) is named


@pytest.mark.feature("quick-session-root-cron")
def test_a_created_session_cron_is_kept_in_the_file_and_a_deleted_one_leaves_it(master: Path) -> None:
    assert session_crons.jobs() == {}
    assert _create("j1") and _create("j2", cron="7 * * * *", prompt="look  at\nthe deploy", recurring=False)
    kept = json.loads(session_crons.path().read_text())["jobs"]
    assert kept["j1"]["prompt"] == root_cron.PROMPT and kept["j1"]["recurring"] is True
    assert kept["j2"] | {"at": 0} == {"cron": "7 * * * *", "prompt": "look at the deploy", "recurring": False, "at": 0}
    assert session_crons.held(root_cron.named)
    assert session_crons.record({"tool_name": "CronDelete", "tool_input": {"id": "j1"}, "tool_response": {"id": "j1"}})
    assert list(session_crons.jobs()) == ["j2"] and not session_crons.held(root_cron.named)


@pytest.mark.feature("quick-session-root-cron")
def test_a_listing_replaces_the_file_with_what_the_harness_holds(master: Path) -> None:
    _create("gone")
    listed = {"jobs": [{"id": "j9", "cron": "*/30 * * * *", "prompt": root_cron.PROMPT, "durable": False}]}
    assert session_crons.record({"tool_name": "CronList", "tool_input": {}, "tool_response": listed})
    assert list(session_crons.jobs()) == ["j9"] and session_crons.held(root_cron.named)
    assert session_crons.record({"tool_name": "CronList", "tool_input": {}, "tool_response": json.dumps({"jobs": []})})
    assert session_crons.jobs() == {}
    assert not session_crons.record({"tool_name": "CronList", "tool_input": {}, "tool_response": "No scheduled jobs."})


@pytest.mark.feature("quick-session-root-cron")
def test_the_answer_of_the_tool_is_read_as_fields_as_json_and_as_its_sentence(master: Path) -> None:
    sentence = "Scheduled recurring task c927650a (*/30 * * * *). Next run: Dec 31 2:30pm."
    for answer in ({"id": "c927650a"}, '{"id": "c927650a"}', sentence):
        session_crons.path().unlink(missing_ok=True)
        payload = {"tool_name": "CronCreate", "tool_input": CALL, "tool_response": answer}
        assert session_crons.record(payload) and list(session_crons.jobs()) == ["c927650a"]
    for unscheduled in ("refused", "Could not schedule: task limit reached", "Cancelled job c927650a."):
        assert not session_crons.record({"tool_name": "CronCreate", "tool_input": CALL, "tool_response": unscheduled})
    assert not session_crons.record({"tool_name": "Bash", "tool_input": CALL, "tool_response": {"id": "x"}})


@pytest.mark.feature("quick-session-root-cron")
def test_the_file_of_another_process_and_an_expired_job_read_as_no_session_cron(
    master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create("j1")
    at = json.loads(session_crons.path().read_text())["jobs"]["j1"]["at"]
    assert session_crons.held(root_cron.named, at + session_crons.KEPT_S - 1)
    assert not session_crons.held(root_cron.named, at + session_crons.KEPT_S)
    kept = json.loads(session_crons.path().read_text())
    kept["jobs"]["j1"]["at"] = "soon"
    session_crons.path().write_text(json.dumps(kept))
    assert session_crons.jobs() == {}
    _create("j2")
    monkeypatch.setattr(session_crons, "_born", lambda pid: "another start")
    assert session_crons.jobs() == {}


@pytest.mark.feature("quick-session-root-cron")
def test_the_file_is_dropped_at_session_end_and_kept_through_a_clear(master: Path) -> None:
    _create("j1")
    session_crons.forget({"reason": "clear"})
    assert session_crons.held(root_cron.named)
    session_crons.forget({"reason": "other"})
    assert not session_crons.path().exists()


@pytest.mark.feature("quick-session-root-cron")
def test_a_master_with_no_session_root_cron_is_told_the_exact_call_at_start_and_at_stop(master: Path) -> None:
    told = (
        "Session Root Cron is not set in this session, and every quick swarm master runs it. Set it now, before "
        f"anything else: {root_cron.CALL}"
    )
    assert quick_root_cron.missing({"session_id": "s1"}) == told
    assert quick_root_cron.stop({"session_id": "s1"}) == told
    assert hook_manager._stop_block_for({"session_id": "s1"}) == told


@pytest.mark.feature("quick-session-root-cron")
def test_a_master_that_holds_it_hears_nothing(master: Path) -> None:
    _create("j1")
    assert quick_root_cron.missing({"session_id": "s1"}) == ""
    assert quick_root_cron.stop({"session_id": "s1"}) == ""
    assert hook_manager._stop_block_for({"session_id": "s1"}) is None


@pytest.mark.feature("quick-session-root-cron")
def test_the_stop_is_refused_once_and_never_for_a_master_whose_handoff_waits(master: Path) -> None:
    assert quick_root_cron.stop({"session_id": "s1", "stop_hook_active": True}) == ""
    registry.set_state(master, "master", registry.PENDING)
    assert quick_root_cron.stop({"session_id": "s1"}) == ""
    assert quick_root_cron.missing({"session_id": "s1"}) != ""


@pytest.mark.feature("quick-session-root-cron")
def test_only_the_master_of_a_quick_swarm_is_told(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert quick_root_cron.missing({"session_id": "outside"}) == ""
    assert quick_root_cron.stop({"session_id": "outside"}) == ""
    for key, value in live_swarm.launched(folder).items():
        monkeypatch.setenv(key, value)
    assert quick_root_cron.missing({"session_id": "worker"}) == ""
    assert quick_root_cron.stop({"session_id": "worker"}) == ""
    assert hook_manager._stop_block_for({"session_id": "worker"}) is None


@pytest.mark.feature("quick-session-root-cron")
def test_a_sub_agent_of_the_master_is_never_told(master: Path) -> None:
    assert quick_root_cron.missing({"session_id": "s1", "agent_id": "a1"}) == ""
    assert quick_root_cron.stop({"session_id": "s1", "agent_id": "a1"}) == ""


@pytest.mark.feature("quick-session-root-cron")
def test_a_harness_with_no_session_cron_is_named_and_runs_the_durable_seat_cron(
    master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    _create("j1")
    told = (
        "Session Root Cron: codex has no session cron, so this quick swarm master runs it as the durable cron of its "
        "seat. Set it now, before anything else: agentihooks quick root-cron --durable"
    )
    assert quick_root_cron.missing({"session_id": "s1"}, now=5000.0) == told
    root_cron.keep_durable(master, 5000.0)
    assert quick_root_cron.missing({"session_id": "s1"}, now=5000.0) == ""
    assert quick_root_cron.missing({"session_id": "s1"}, now=5000.0 + root_cron.DURABLE_FRESH_S) == ""
    assert quick_root_cron.missing({"session_id": "s1"}, now=5001.0 + root_cron.DURABLE_FRESH_S) == told


@pytest.mark.feature("quick-session-root-cron")
def test_the_session_start_hook_tells_the_master_and_a_firing_is_followed_by_the_reminders(
    master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr("hooks.common.inject_context", lambda text, **kept: told.append(text))
    hook_manager._quick_root_cron_start({"session_id": "s1"})
    assert told == [quick_root_cron.SET.format(name="Session Root Cron", call=root_cron.CALL)]
    root_cron.add(master, "watch the deploy of the api")
    hook_manager._quick_root_cron_fired({"session_id": "s1", "prompt": root_cron.PROMPT})
    assert told[1] == f"Reminders added to the Session Root Cron:\n1. watch the deploy of the api\n{CREW}"
    hook_manager._quick_root_cron_fired({"session_id": "s1", "prompt": "anything else"})
    assert len(told) == 2


@pytest.mark.feature("quick-session-root-cron")
def test_a_firing_keeps_its_time_and_reaches_only_the_master(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert quick_root_cron.fired({"prompt": root_cron.PROMPT}, now=7.0) == ""
    assert root_cron.fired_at(folder) == 0.0
    monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
    assert quick_root_cron.fired({"prompt": "Session Root Cron"}, now=7.0) == ""
    said = 'No reminder is added to the Session Root Cron; add one with agentihooks quick root-cron add "<reminder>".'
    assert quick_root_cron.fired({"prompt": f"{root_cron.PROMPT}\n"}, now=7.0) == f"{said}\n{CREW}"
    assert root_cron.fired_at(folder) == 7.0


@pytest.mark.feature("quick-session-root-cron")
def test_reminders_are_kept_in_the_quick_folder_in_order_once_each(folder: Path) -> None:
    assert root_cron.reminders(folder) == []
    assert root_cron.add(folder, " watch  the deploy\nof the api ") == ["watch the deploy of the api"]
    assert root_cron.add(folder, "watch the deploy of the api") == ["watch the deploy of the api"]
    root_cron.add(folder, "answer the review")
    assert root_cron.file(folder) == folder / "root-cron.md"
    assert root_cron.file(folder).read_text() == "- watch the deploy of the api\n- answer the review\n"
    root_cron.file(folder).write_text("- watch the deploy of the api\n\nthe operator's own line\n")
    assert root_cron.reminders(folder) == ["watch the deploy of the api", "the operator's own line"]
    assert root_cron.remove(folder, 1) == ["the operator's own line"]
    for refused in (lambda: root_cron.remove(folder, 2), lambda: root_cron.remove(folder, 0)):
        with pytest.raises(ValueError, match="no reminder"):
            refused()
    with pytest.raises(ValueError, match="needs words"):
        root_cron.add(folder, "  ")


@pytest.mark.feature("quick-session-root-cron")
def test_the_command_prints_the_call_and_the_reminders_and_changes_them(
    master: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["root-cron", "add", "watch the deploy"], dict(os.environ)) == 0
    assert cli.main(["root-cron"], dict(os.environ)) == 0
    unfired = "The Session Root Cron has not fired at this master yet."
    shown = f"{root_cron.CALL}\n{unfired}\nReminders added to the Session Root Cron:\n1. watch the deploy\n{CREW}\n"
    assert capsys.readouterr().out == shown * 2
    assert cli.main(["root-cron", "remove", "1"], dict(os.environ)) == 0
    assert "No reminder is added" in capsys.readouterr().out
    assert cli.main(["root-cron", "remove", "1"], dict(os.environ)) == 2
    assert cli.main(["root-cron", "remove", "one"], dict(os.environ)) == 2
    assert "agentihooks quick:" in capsys.readouterr().err


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> Scheduler:
    """The scheduler of this host, kept in memory; whoever adds a cron is called probe."""
    double = Scheduler(RedisStateStore(StoreDouble(), "scheduler"), machine="proof")
    monkeypatch.setattr(commands, "connect", lambda: double)
    monkeypatch.setattr("scripts.scheduler.cli._owner", lambda: "probe")
    return double


@pytest.mark.feature("quick-session-root-cron")
def test_the_durable_way_adds_the_seat_cron_of_the_master_once_and_keeps_its_time(
    master: Path, scheduler: Scheduler, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["root-cron", "--durable"], dict(os.environ)) == 0
    assert cli.main(["root-cron", "--durable"], dict(os.environ)) == 0
    held = [
        (view["payload"], view["expression"], view["targets"][0]["seat"])
        for view in commands.entries(scheduler, "cron")
    ]
    assert held == [(root_cron.PROMPT, "*/30 * * * *", "master")]
    assert f"already runs as the durable cron of {live_swarm.MASTER}" in capsys.readouterr().out
    assert root_cron.durable(master, time.time())
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    assert quick_root_cron.missing({"session_id": "s1"}) == ""


@pytest.mark.feature("quick-session-root-cron")
def test_a_durable_cron_the_scheduler_refuses_keeps_no_time_and_takes_no_reminder(
    master: Path, scheduler: Scheduler, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.scheduler.cli.cron", lambda argv: 1)
    assert cli.main(["root-cron", "--durable"], dict(os.environ)) == 1
    assert not root_cron.durable(master, time.time())
    assert cli.main(["root-cron", "add", "watch the deploy", "--durable"], dict(os.environ)) == 2
    assert root_cron.reminders(master) == [] and commands.entries(scheduler, "cron") == []


@pytest.mark.feature("quick-session-root-cron")
def test_a_start_that_told_the_master_keeps_its_first_block_from_telling_it_twice(master: Path) -> None:
    assert quick_root_cron.start({"session_id": "s1", "source": "compact"}) == ""
    assert quick_root_cron.start({"session_id": "s1", "source": "startup"}).endswith(root_cron.CALL)
    first = quick_swarm.refocus("s1", "prompt", os.environ)
    assert first.startswith("QUICK SWARM") and "Session Root Cron" not in first
    assert quick_swarm.refocus("s1", "compact", os.environ).endswith(root_cron.CALL)
    _create("j1")
    assert quick_root_cron.start({"session_id": "s2", "source": "startup"}) == ""
    assert "Session Root Cron" not in quick_swarm.refocus("s2", "prompt", os.environ)


@pytest.mark.feature("quick-session-root-cron")
def test_a_durable_firing_brings_the_reminders_into_the_room_and_keeps_the_cron_alive(
    master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.quick import room, tick

    monkeypatch.setattr(tick, "tell", lambda *given, **named: "idle")
    monkeypatch.setattr("scripts.scheduler.slots.first_delivery", lambda state, owner, delivery: True)
    root_cron.add(master, "watch the deploy")
    event = {"owner": "master", "payload": root_cron.PROMPT, "fired_at": 100.0}
    QuickSlot(str(master), "master").deliver(event, "d1", None)  # pyright: ignore[reportArgumentType]
    QuickSlot(str(master), "eng-1").deliver({**event, "fired_at": 900.0}, "d2", None)  # pyright: ignore[reportArgumentType]
    QuickSlot(str(master), "master").deliver({**event, "payload": "check in"}, "d3", None)  # pyright: ignore[reportArgumentType]
    texts = [line["text"] for line in room.unread(master, "master")]
    fired = f"{root_cron.PROMPT}\nReminders added to the Session Root Cron:\n1. watch the deploy\n{CREW}"
    assert texts == [fired, "check in"]
    assert [line["text"] for line in room.unread(master, "eng-1")] == [root_cron.PROMPT]
    assert root_cron.fired_at(master) == 100.0
    assert root_cron.durable(master, 100.0 + root_cron.DURABLE_FRESH_S)
    assert not root_cron.durable(master, 101.0 + root_cron.DURABLE_FRESH_S)


@pytest.mark.feature("quick-session-root-cron")
def test_the_first_block_of_a_master_brings_the_call_and_an_engineer_block_does_not(
    master: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = quick_swarm.refocus("s1", "prompt", os.environ)
    assert first.startswith("QUICK SWARM") and first.endswith(f"anything else: {root_cron.CALL}")
    _create("j1")
    compacted = quick_swarm.refocus("s1", "compact", os.environ)
    assert compacted.startswith("QUICK SWARM") and "Session Root Cron" not in compacted
    monkeypatch.delenv("HERDR_PANE_ID")
    for key, value in live_swarm.launched(master).items():
        monkeypatch.setenv(key, value)
    assert "Session Root Cron" not in quick_swarm.refocus("s2", "prompt", os.environ)


@pytest.mark.feature("quick-session-root-cron")
def test_the_opening_of_every_master_puts_the_cron_among_its_first_five_things(folder: Path) -> None:
    swarm = registry.load(folder)
    assert swarm is not None
    opening = seeds.opening(Member(folder, swarm, swarm.seats[0])).splitlines()
    assert opening[3] == seeds.ROOT_CRON and root_cron.CALL in opening[3]
    assert "agentihooks quick root-cron --durable" in opening[3]
    assert "Session Root Cron" not in seeds.opening(Member(folder, swarm, swarm.seats[1]))


@pytest.mark.feature("quick-session-root-cron")
@pytest.mark.parametrize("skill", ["quick-swarm-init", "quick-swarm-master", "quick-swarm-handoff"])
def test_each_quick_skill_names_the_cron_and_the_master_skill_lists_it_in_the_first_five(skill: str) -> None:
    text = (Path(__file__).parents[2] / "profiles/package/skills" / skill / "SKILL.md").read_text()
    assert "Session Root Cron" in text and "`agentihooks quick root-cron" in text
    if skill == "quick-swarm-master":
        first = text.split("## The first five things of every master")[1].split("## ")[0]
        assert "3. Set the Session Root Cron and check it." in first
        assert (
            "on the first launch, as a\nsuccessor after a handoff, after a relaunch and after taking the seat" in first
        )
    if skill == "quick-swarm-init":
        assert "3. Set the Session Root Cron, the first thing you do as master:" in text


@pytest.mark.feature("quick-session-root-cron")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["session-root-cron-told"] is session_root_cron.told
    assert session_root_cron.told() is True


@pytest.mark.feature("quick-session-root-cron")
@pytest.mark.parametrize(
    "broken",
    [
        lambda monkeypatch: monkeypatch.setattr(quick_root_cron, "told", lambda found, now=None: ""),
        lambda monkeypatch: monkeypatch.setattr(quick_root_cron, "told", lambda found, now=None: root_cron.CALL),
        lambda monkeypatch: monkeypatch.setattr(session_crons, "held", lambda match, now=None: True),
        lambda monkeypatch: monkeypatch.setattr(session_crons, "held", lambda match, now=None: False),
        lambda monkeypatch: monkeypatch.setattr(quick_root_cron, "stop", lambda payload: ""),
    ],
    ids=["tells-nobody", "tells-everybody", "always-held", "never-held", "silent-stop"],
)
def test_the_check_fails_once_the_tell_is_lost_or_reaches_another_session(
    monkeypatch: pytest.MonkeyPatch, broken: Any
) -> None:
    broken(monkeypatch)
    assert session_root_cron.told() is False
