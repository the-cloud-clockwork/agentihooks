"""One hour without a response is measured by code for each crew member of a quick swarm, and a member measured
unresponsive is replaced in place once, with a handoff; one the operator talks to or one inside a tool call is not."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import quick_root_cron, quick_swarm
from scripts.feature_checks import silent_member
from scripts.handoff import check
from scripts.quick import handoff, paths, registry, room, root_cron, silence, tick
from scripts.swarm import fresh_proof
from tests.quick import live_swarm

pytestmark = pytest.mark.unit
NOW = 1_800_000_000.0
HOUR = 3600.0


@dataclass
class Panes:
    """A herdr that answers what the test says of every pane."""

    state: str = "idle"
    text: str = ""
    shell: bool | None = False

    def status(self, pane_id: str) -> str:
        return self.state

    def typed(self, pane_id: str) -> str:
        return self.text

    def bare(self, pane_id: str) -> bool | None:
        return self.shell

    def screen(self, pane_id: str) -> str:
        return ""

    def prompt(self, pane_id: str, text: str) -> bool:
        return True

    def show(self, pane_id: str, text_file: Path) -> bool:
        return True


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A live quick swarm whose engineer last gave a sign of life at NOW."""
    for name in ("AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_QUICK_SEAT", "AGENTIHOOKS_QUICK_DIR", "HERDR_PANE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    quick = tmp_path / "quick"
    live_swarm.up(quick, os.environ)
    silence.keep(quick, "eng-1", "typed", NOW)
    return quick


def _engineer(folder: Path) -> registry.Seat:
    swarm = registry.load(folder)
    assert swarm is not None
    return swarm.seats[1]


def _state(folder: Path, after: float, panes: Panes | None = None) -> str:
    return silence.measure(folder, _engineer(folder), NOW + after, panes).state


@pytest.mark.feature("quick-silent-member-replaced")
def test_every_hook_event_is_a_sign_of_life_and_a_tool_call_stands_open_until_it_returns(folder: Path) -> None:
    silence.keep(folder, "eng-1", "worked", NOW + 5, "call-1")
    silence.keep(folder, "eng-1", "worked", NOW + 6, "call-2")
    assert silence.seen(folder, "eng-1") == NOW + 6
    silence.keep(folder, "eng-1", "done", NOW + 7, "call-1")
    assert list(paths.read_object(paths.seat_dir(folder, "eng-1") / "tools.json")) == ["call-2"]
    silence.keep(folder, "eng-1", "done", NOW + 8, "call-2")
    assert not (paths.seat_dir(folder, "eng-1") / "tools.json").exists()
    silence.keep(folder, "eng-1", "worked", NOW + 9, "call-3")
    silence.keep(folder, "eng-1", "answered", NOW + 10)
    assert not (paths.seat_dir(folder, "eng-1") / "tools.json").exists()
    assert silence.seen(folder, "eng-1") == NOW + 10


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_member_nothing_waits_for_is_idle_however_long_it_is_quiet(folder: Path) -> None:
    assert _state(folder, 10 * HOUR) == "idle"
    assert _state(folder, 10 * HOUR, Panes()) == "idle"


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_member_that_never_gave_a_sign_of_life_is_never_called_unresponsive(folder: Path) -> None:
    (paths.seat_dir(folder, "eng-1") / "seen.at").unlink()
    paths.opening(folder, "eng-1").write_text("seed")
    os.utime(paths.opening(folder, "eng-1"), (NOW, NOW))
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    assert _state(folder, 9 * HOUR) == "unknown" and _state(folder, 9 * HOUR, Panes()) == "unknown"
    assert silence.replace(folder, _engineer(folder), Panes(), NOW + 9 * HOUR, lambda quick, seat: "started") == ""
    assert silence.lines(folder, NOW + 9 * HOUR) == (
        "Crew, measured by code:\n- eng-1: no sign of life was kept of it yet."
    )


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_member_is_unresponsive_one_hour_after_a_room_message_it_never_read(folder: Path) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW + 600))
    assert _state(folder, 600 + HOUR, Panes()) == "responsive"
    assert _state(folder, 601 + HOUR, Panes()) == "unresponsive"
    assert _state(folder, 601 + HOUR) == "unresponsive"
    reading = silence.measure(folder, _engineer(folder), NOW + 601 + HOUR, Panes())
    assert (reading.since, reading.waits) == (NOW + 600, "a room message waits for it")


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_sign_of_life_after_the_message_starts_the_hour_again(folder: Path) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW + 600))
    silence.keep(folder, "eng-1", "worked", NOW + 3000, "call-1")
    silence.keep(folder, "eng-1", "done", NOW + 3001, "call-1")
    assert _state(folder, 3001 + HOUR, Panes()) == "responsive"
    assert _state(folder, 3002 + HOUR, Panes()) == "unresponsive"
    room.unread(folder, "eng-1")
    assert _state(folder, 3002 + HOUR, Panes()) == "idle"


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_nudge_that_was_never_answered_and_a_turn_that_never_ended_wait_too(folder: Path) -> None:
    (paths.seat_dir(folder, "eng-1") / "nudged.at").write_text(str(NOW + 60))
    reading = silence.measure(folder, _engineer(folder), NOW + 61 + HOUR, Panes())
    assert (reading.state, reading.waits) == ("unresponsive", "a nudge to it was never answered")
    silence.keep(folder, "eng-1", "typed", NOW + 100)
    assert _state(folder, 9 * HOUR, Panes()) == "idle"
    stuck = silence.measure(folder, _engineer(folder), NOW + 101 + HOUR, Panes(state="blocked"))
    assert (stuck.state, stuck.waits, stuck.since) == ("unresponsive", "its turn never ended", NOW + 100)
    assert _state(folder, 100 + HOUR, Panes(state="working")) == "responsive"


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_member_inside_a_tool_call_or_one_the_operator_talks_to_is_never_unresponsive(folder: Path) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    late = 5 * HOUR
    assert _state(folder, late, Panes(text="wait, do this first")) == "operator"
    silence.keep(folder, "eng-1", "worked", NOW + 1, "call-1")
    assert _state(folder, late, Panes(state="working")) == "busy"
    assert _state(folder, late, Panes(state="blocked")) == "unresponsive"
    assert _state(folder, late, Panes(state="idle")) == "unresponsive"
    assert _state(folder, late) == "busy"
    assert "eng-1: inside a tool call, no response for 299 minutes" in silence.lines(folder, NOW + late)
    silence.keep(folder, "eng-1", "seen", NOW + 2)
    assert _state(folder, late, Panes(state="working")) == "busy"
    silence.keep(folder, "eng-1", "done", NOW + 3, "call-1")
    assert _state(folder, late, Panes(state="working")) == "unresponsive"
    assert _state(folder, late) == "unresponsive"


@pytest.mark.feature("quick-silent-member-replaced")
@pytest.mark.parametrize("panes", [Panes(shell=None), Panes(shell=True), Panes(state="unknown")])
def test_a_pane_herdr_cannot_read_or_one_at_a_bare_shell_is_never_called_unresponsive(
    folder: Path, panes: Panes
) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    assert _state(folder, 5 * HOUR, panes) == "unknown"


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_crew_is_every_ready_agent_seat_but_the_master(folder: Path) -> None:
    swarm = registry.load(folder)
    assert swarm is not None and [seat.seat for seat in silence.crew(swarm)] == ["eng-1"]
    registry.set_state(folder, "eng-1", registry.PENDING)
    pending = registry.load(folder)
    assert pending is not None and silence.crew(pending) == []


@pytest.mark.feature("quick-silent-member-replaced")
def test_code_writes_a_valid_handoff_for_a_silent_member_and_keeps_one_it_wrote_itself(folder: Path) -> None:
    paths.opening(folder, "eng-1").write_text("seed")
    os.utime(paths.opening(folder, "eng-1"), (NOW, NOW))
    paths.plan(folder, "eng-1").write_text("- [x] read scripts/quick/tick.py\n- [ ] build\n")
    room.post(folder, "master", "eng-1", "report your plan", int(NOW + 60))
    reading = silence.measure(folder, _engineer(folder), NOW + 2 * HOUR, Panes())
    text = silence.handoff(folder, reading, NOW + 2 * HOUR)
    assert check.problems(text, handoff.resolver(folder)) == []
    assert "gave no response for 119 minutes while a room message waits for it" in text
    assert "- hypothesis: 1 of 2 stages of the plan are ticked" in text and "- seat:eng-1" in text
    assert "120 minutes before code replaced it" in text
    assert paths.handoff(folder, "eng-1").read_text() == text
    paths.handoff(folder, "eng-1").write_text("its own handoff")
    os.utime(paths.handoff(folder, "eng-1"), (NOW + 30, NOW + 30))
    assert silence.handoff(folder, reading, NOW + 2 * HOUR) == "its own handoff"
    os.utime(paths.handoff(folder, "eng-1"), (NOW - 30, NOW - 30))
    assert silence.handoff(folder, reading, NOW + 2 * HOUR) == text
    paths.handoff(folder, "eng-1").write_text("its own handoff")
    os.utime(paths.handoff(folder, "eng-1"), (NOW - 30, NOW - 30))
    paths.opening(folder, "eng-1").unlink()
    assert silence.handoff(folder, reading, NOW + 2 * HOUR) == "its own handoff"


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_silent_member_is_replaced_in_place_once_and_the_master_is_told(folder: Path) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    forced: list[str] = []

    def force(quick: Path, seat: str) -> str:
        forced.append(seat)
        return "started"

    late = NOW + 2 * HOUR
    assert silence.replace(folder, _engineer(folder), Panes(), late, force) == "replaced-started"
    assert silence.replace(folder, _engineer(folder), Panes(), late + 300, force) == ""
    assert silence.replace(folder, _engineer(folder), Panes(), late + HOUR, force) == ""
    assert forced == ["eng-1"]
    assert check.problems(paths.handoff(folder, "eng-1").read_text(), handoff.resolver(folder)) == []
    told = [line["text"] for line in room.unread(folder, "master")]
    assert told == [
        "eng-1 gave no response for 120 minutes while a room message waits for it, its last sign of life 120 "
        "minutes ago, and code replaced it in place on its pane with its handoff: started."
    ]
    assert not (paths.seat_dir(folder, "eng-1") / "seen.at").exists()
    assert silence.replace(folder, _engineer(folder), Panes(), late + 9 * HOUR, force) == ""
    silence.keep(folder, "eng-1", "typed", late + 9 * HOUR)
    assert silence.replace(folder, _engineer(folder), Panes(), late + 10 * HOUR, force) == ""
    assert silence.replace(folder, _engineer(folder), Panes(), late + 10 * HOUR + 1, force) == "replaced-started"
    assert forced == ["eng-1", "eng-1"]


@pytest.mark.feature("quick-silent-member-replaced")
@pytest.mark.parametrize(
    "panes", [Panes(text="wait"), Panes(state="working"), Panes(shell=None)], ids=["operator", "busy", "unknown"]
)
def test_a_busy_member_and_one_the_operator_talks_to_are_not_replaced(folder: Path, panes: Panes) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    silence.keep(folder, "eng-1", "worked", NOW + 1, "call-1")
    refused: list[str] = []
    assert (
        silence.replace(
            folder, _engineer(folder), panes, NOW + 5 * HOUR, lambda quick, seat: refused.append(seat) or "x"
        )
        == ""
    )
    assert refused == [] and room.waiting(folder, "master") == 0
    assert paths.read_text(paths.handoff(folder, "eng-1")) == ""


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_five_minute_check_replaces_the_silent_member_through_the_forced_relaunch(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.quick import completion, launch

    calls: list[tuple[str, str]] = []

    def force(quick: Path, seat: str, environ: Any, **kept: Any) -> str:
        calls.append((str(quick), seat))
        return "started"

    monkeypatch.setattr(launch, "force", force)
    monkeypatch.setattr(completion, "start", lambda quick, environ, at: "")
    monkeypatch.setattr(tick, "_track", lambda *given: None)
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    early = tick.checks(dict(os.environ), Panes(), NOW + 600)
    assert [row["seat"] for row in early] == ["master"] and calls == []
    rows = tick.checks(dict(os.environ), Panes(), NOW + 2 * HOUR)
    assert {"folder": str(folder), "seat": "eng-1", "outcome": "replaced-started"} in rows
    assert calls == [(str(folder), "eng-1")]
    assert tick.checks(dict(os.environ), Panes(), NOW + 2 * HOUR + 300)[-1]["seat"] == "master"
    assert len(calls) == 1

    def fails(quick: Path, seat: str, environ: Any, **kept: Any) -> str:
        raise OSError("herdr is gone")

    monkeypatch.setattr(launch, "force", fails)
    silence.keep(folder, "eng-1", "typed", NOW + 4 * HOUR)
    failed = tick.checks(dict(os.environ), Panes(), NOW + 6 * HOUR)
    assert [row["outcome"] for row in failed if row["seat"] == "eng-1"] == ["replaced-error-OSError"]
    assert failed[-1]["seat"] == "master"
    assert (paths.seat_dir(folder, "eng-1") / "successor.owed").exists()
    assert "no successor started in its pane: error-OSError." in room.unread(folder, "master")[-1]["text"]


@pytest.mark.feature("quick-silent-member-replaced")
def test_a_start_that_raises_owes_the_successor_and_counts_towards_the_end_of_the_tries(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.quick import completion, launch

    def force(quick: Path, seat: str, environ: Any, **kept: Any) -> str:
        registry.set_state(quick, seat, registry.PENDING)
        raise OSError("herdr is gone")

    def relaunch(quick: Path, seat: str, environ: Any, **kept: Any) -> str:
        raise OSError("herdr is gone")

    monkeypatch.setattr(launch, "force", force)
    monkeypatch.setattr(launch, "relaunch", relaunch)
    monkeypatch.setattr(completion, "start", lambda quick, environ, at: "")
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    late = NOW + 2 * HOUR
    dead = Panes(state="done", shell=True)

    def rows(panes: Panes, at: float) -> list[str]:
        return [row["outcome"] for row in tick.checks(dict(os.environ), panes, at) if row["seat"] == "eng-1"]

    assert rows(Panes(), late) == ["replaced-error-OSError"]
    assert (paths.seat_dir(folder, "eng-1") / "successor.owed").exists()
    assert rows(dead, late + 300) == ["successor-error-OSError"]
    assert rows(dead, late + 600) == ["successor-blocked"]


@pytest.mark.feature("quick-silent-member-replaced")
@pytest.mark.parametrize(
    ("outcome", "why"),
    [
        ("pane-busy", "its pane did not return to a bare shell"),
        ("failed-2", "its launch ended with exit 2"),
        ("no account has a free place", "no account has a free place"),
    ],
)
def test_a_replacement_whose_successor_did_not_start_says_so_with_the_command_and_owes_it(
    folder: Path, outcome: str, why: str
) -> None:
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    owed = paths.seat_dir(folder, "eng-1") / "successor.owed"
    late = NOW + 2 * HOUR
    assert silence.replace(folder, _engineer(folder), Panes(), late, lambda quick, seat: outcome) == (
        f"replaced-{outcome}"
    )
    assert [line["text"] for line in room.unread(folder, "master")] == [
        "eng-1 gave no response for 120 minutes while a room message waits for it, its last sign of life 120 "
        f"minutes ago. Code ended it and wrote its handoff, but no successor started in its pane: {why}. The five "
        "minute check starts it once its pane is a bare shell; to start it now run: "
        f"agentihooks quick relaunch eng-1 --folder {folder} --force"
    ]
    assert float(owed.read_text()) == late
    silence.keep(folder, "eng-1", "typed", late + HOUR)
    room.post(folder, "master", "eng-1", "report again", int(late + HOUR))
    held: list[bool] = []

    def started(quick: Path, seat: str) -> str:
        held.append(owed.exists())
        return "started"

    assert silence.replace(folder, _engineer(folder), Panes(), late + 3 * HOUR, started) == "replaced-started"
    assert held == [True] and not owed.exists()


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_five_minute_check_starts_the_successor_a_failed_replacement_owes(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.quick import completion, launch

    calls: list[tuple[str, str, float]] = []
    tracked: list[tuple[str, str]] = []
    outcomes = ["failed-2", "started"]

    def force(quick: Path, seat: str, environ: Any, **kept: Any) -> str:
        registry.set_state(quick, seat, registry.PENDING)
        return "pane-busy"

    def relaunch(quick: Path, seat: str, environ: Any, *, bare: Any, wait_s: float) -> str:
        calls.append((str(quick), seat, wait_s))
        outcome = outcomes.pop(0)
        if outcome == "started":
            registry.set_state(quick, seat, registry.READY)
        return outcome

    monkeypatch.setattr(launch, "force", force)
    monkeypatch.setattr(launch, "relaunch", relaunch)
    monkeypatch.setattr(completion, "start", lambda quick, environ, at: "")
    monkeypatch.setattr(tick, "_track", lambda quick, seat, outcome, base, herdr: tracked.append((seat, outcome)))
    room.post(folder, "master", "eng-1", "report your plan", int(NOW))
    owed = paths.seat_dir(folder, "eng-1") / "successor.owed"
    late = NOW + 2 * HOUR
    environ = dict(os.environ)

    def rows(panes: Panes, at: float) -> list[str]:
        return [row["outcome"] for row in tick.checks(environ, panes, at) if row["seat"] == "eng-1"]

    assert rows(Panes(), late) == ["replaced-pane-busy"]
    assert owed.exists() and calls == []
    assert ["no successor started in its pane" in line["text"] for line in room.unread(folder, "master")] == [True]
    assert rows(Panes(state="done"), late + 300) == []
    assert rows(Panes(state="done", shell=None), late + 400) == []
    assert calls == []
    dead = Panes(state="done", shell=True)
    assert rows(dead, late + 600) == ["successor-failed-2"]
    assert owed.exists() and room.waiting(folder, "master") == 0
    assert rows(dead, late + 900) == ["successor-started"]
    assert calls == [(str(folder), "eng-1", 0.0), (str(folder), "eng-1", 0.0)]
    assert tracked == [("eng-1", "pane-busy"), ("eng-1", "failed-2"), ("eng-1", "started")]
    assert not owed.exists()
    assert [line["text"] for line in room.unread(folder, "master")] == [
        "eng-1 has its successor now: the five minute check started it in its pane from its handoff."
    ]
    assert rows(dead, late + 1200) == [] and len(calls) == 2


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_check_starts_no_owed_successor_for_a_seat_that_failed_twice_the_same_way(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.quick import completion, launch, recovery

    calls: list[str] = []
    monkeypatch.setattr(launch, "relaunch", lambda quick, seat, environ, **kept: calls.append(seat) or "started")
    monkeypatch.setattr(completion, "start", lambda quick, environ, at: "")
    registry.set_state(folder, "eng-1", registry.PENDING)
    owed = paths.seat_dir(folder, "eng-1") / "successor.owed"
    owed.write_text(str(NOW))
    recovery.bump_streak(folder, "eng-1", "same reason")
    recovery.bump_streak(folder, "eng-1", "same reason")
    found = tick.checks(dict(os.environ), Panes(state="done", shell=True), NOW + 600)
    assert [row["outcome"] for row in found if row["seat"] == "eng-1"] == ["successor-blocked"]
    assert calls == [] and owed.exists() and room.waiting(folder, "master") == 0


@pytest.mark.feature("quick-silent-member-replaced")
def test_only_a_pending_crew_seat_with_the_stamp_owes_a_successor(folder: Path) -> None:
    owed = paths.seat_dir(folder, "eng-1") / "successor.owed"

    def seats() -> list[str]:
        swarm = registry.load(folder)
        assert swarm is not None
        return [seat.seat for seat in silence.owed(folder, swarm)]

    owed.write_text(str(NOW))
    assert seats() == [] and not owed.exists()
    registry.set_state(folder, "eng-1", registry.PENDING)
    assert seats() == []
    owed.write_text(str(NOW))
    (paths.seat_dir(folder, "master") / "successor.owed").write_text(str(NOW))
    registry.set_state(folder, "master", registry.PENDING)
    assert seats() == ["eng-1"] and owed.exists()


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_help_of_the_five_minute_check_names_the_replacement(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.quick import cli

    with pytest.raises(SystemExit):
        cli.main(["tick", "--help"], {})
    assert "the replacement of a silent crew member" in " ".join(capsys.readouterr().out.split())


@pytest.mark.feature("quick-silent-member-replaced")
def test_each_firing_is_followed_by_what_code_measured_of_the_crew(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet = "Crew, measured by code:\n- eng-1: last sign of life 10 minutes ago, nothing waits for it."
    assert silence.lines(folder, NOW + 600) == quiet
    room.post(folder, "master", "eng-1", "report your plan", int(NOW + 600))
    assert silence.lines(folder, NOW + 900) == (
        "Crew, measured by code:\n- eng-1: last sign of life 15 minutes ago, a room message waits for it."
    )
    silent = silence.lines(folder, NOW + 601 + HOUR)
    assert silent == (
        "Crew, measured by code:\n- eng-1: UNRESPONSIVE, no response for 60 minutes while a room message waits for "
        "it, last sign of life 70 minutes ago; the five minute check replaces it in place with its handoff, unless "
        "the operator talks to it or it works on a long command."
    )
    assert root_cron.following(folder, NOW + 601 + HOUR) == f"{root_cron.lines(folder)}\n{silent}"
    monkeypatch.setenv("HERDR_PANE_ID", live_swarm.MASTER_PANE)
    assert quick_root_cron.fired({"prompt": root_cron.PROMPT}, now=NOW + 601 + HOUR).endswith(silent)
    registry.set_state(folder, "eng-1", registry.PENDING)
    assert silence.lines(folder, NOW) == "Crew, measured by code: no ready crew member."


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_hooks_keep_the_signs_of_life_of_a_quick_member_and_of_nobody_else(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = paths.seat_dir(folder, "eng-1") / "seen.at"
    seen.unlink()
    quick_swarm.life("worked", {"tool_use_id": "call-1"})
    assert not seen.exists()
    for key, value in live_swarm.launched(folder).items():
        monkeypatch.setenv(key, value)
    hook_manager._quick_grace("worked", {"session_id": "s1", "tool_use_id": "call-1"})
    assert seen.exists() and list(paths.read_object(seen.with_name("tools.json"))) == ["call-1"]
    hook_manager._quick_grace("answered", {"session_id": "s1", "agent_id": "sub-1"})
    assert list(paths.read_object(seen.with_name("tools.json"))) == ["call-1"]
    hook_manager._quick_grace("done", {"session_id": "s1", "tool_use_id": "call-1"})
    assert not seen.with_name("tools.json").exists()
    assert not list(folder.glob("seats/*/done.at"))


@pytest.mark.feature("quick-silent-member-replaced")
@pytest.mark.parametrize("broken", ["life", "grace"])
def test_a_failure_while_the_time_or_the_sign_of_life_is_kept_is_logged_and_never_reaches_the_hook(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    logged: list[tuple[str, Any]] = []

    def fails(moment: str, payload: Any) -> None:
        raise OSError("the seat folder is gone")

    for name in ("AGENTIHOOKS_QUICK_SEAT", "AGENTIHOOKS_QUICK_DIR", "HERDR_PANE_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(quick_swarm, broken, fails)
    monkeypatch.setattr(hook_manager, "log", lambda message, data=None: logged.append((message, data)))
    hook_manager._quick_grace("worked", {"session_id": "s1"})
    assert logged == [("quick master time not kept", {"moment": "worked", "error": "the seat folder is gone"})]


@pytest.mark.feature("quick-silent-member-replaced")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["silent-member-replaced"] is silent_member.replaced
    assert silent_member.replaced() is True


@pytest.mark.feature("quick-silent-member-replaced")
@pytest.mark.parametrize(
    "broken",
    [
        lambda monkeypatch: monkeypatch.setattr(silence, "HOUR_S", 10 * 3600),
        lambda monkeypatch: monkeypatch.setattr(silence, "HOUR_S", 60),
        lambda monkeypatch: monkeypatch.setattr(silence, "_open", lambda folder, seat: {}),
        lambda monkeypatch: monkeypatch.setattr(silence, "_number", lambda path: 0.0),
        lambda monkeypatch: monkeypatch.setattr(silence, "owed", lambda folder, swarm: []),
    ],
    ids=["never-silent", "silent-too-soon", "busy-replaced", "replaced-again", "owed-forgotten"],
)
def test_the_check_fails_once_the_hour_or_the_protection_of_a_busy_member_is_lost(
    monkeypatch: pytest.MonkeyPatch, broken: Any
) -> None:
    broken(monkeypatch)
    assert silent_member.replaced() is False
