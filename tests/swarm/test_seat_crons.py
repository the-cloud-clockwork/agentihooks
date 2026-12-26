from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.scheduler import commands
from scripts.scheduler.lease import LEASE_SECONDS, Busy, Holder, acquire, held, renew
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import cli, safety_nudge, seat_crons
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.adapters import safety_nudge as nudge_adapter
from tests.swarm import test_cli

if TYPE_CHECKING:
    from scripts.swarm.store import RedisStore
    from tests.swarm.test_tick import FakeRuntime

    Env = tuple[RedisStore, Any, FakeRuntime]

SLUG = "sw"
SEAT = "master@sw"
SLAVE_SEAT = "slave@sw"
BACKEND_SEAT = "master-2@sw"
FRONT = "master@a1b2c3-0001"
BACKEND = "master@a1b2c3-0002"
LOOP = "3,23,53 * * * *"
DRIFT = "7,37 * * * *"
SHEET = "11,41 * * * *"
EMAIL = "13,43 * * * *"
NUDGE = "17 * * * *"
CREW = "9,39 * * * *"
STALL = "5,35 * * * *"
RESOURCES = "27,57 * * * *"
COMPLETION = "19,49 * * * *"
ALWAYS = sorted([NUDGE, COMPLETION])
DUTIES = sorted([EMAIL, RESOURCES])
DECLARED = frozenset({"jq", "top", "kubectl"})
WORKSTATION = {
    EMAIL: "Progress email due check: from ~/dev/tcc-ecosystem/agentihooks run bash /home/iamroot/dev/tcc-ecosystem/"
    "agentihooks-bundle/profiles/master/.claude/skills/swarm-progress-notification-email/scripts/due_check.sh "
    "/home/iamroot/.swarm-progress-notification-email/agentihooks.",
    RESOURCES: "Resource check: 1) Workstation: top sampled over a few seconds, docker stats. 3) Compare with the "
    "previous check's numbers kept in the master seat scratch folder resource-check file.",
}
EMAIL_TEXT = (
    "Progress email due check (seat cron): run `bash "
    '"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/swarm-progress-notification-email/scripts/due_check.sh" repo`. '
    "On no stop. On yes follow the swarm-progress-notification-email skill steps from lock acquire through mark sent. "
    "Write nothing to the operator."
)
HOOKS = {name: getattr(seat_crons, name) for name in ("on_start", "on_stop", "on_join")}
env, run = test_cli.env, test_cli.run


@pytest.fixture(autouse=True)
def fake_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real seat cron hooks, over one fake scheduler and swarm store per test in place of this host's."""
    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler.core import Scheduler
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    for name, hook in HOOKS.items():
        monkeypatch.setattr(seat_crons, name, hook)
    monkeypatch.setattr(
        seat_crons, "scheduler", lambda slug=SLUG: Scheduler(RedisStateStore(redis, "scheduler"), machine="proof")
    )
    monkeypatch.setattr(seat_crons, "swarms", lambda: RedisStore(redis))


@pytest.fixture(autouse=True)
def duty_tools(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The executables the seat duties declare, on this host's path until a test takes one away."""
    found = set(DECLARED)
    real = shutil.which

    def which(name: str, *args: Any, **kwargs: Any) -> str | None:
        if name in DECLARED:
            return f"/usr/bin/{name}" if name in found else None
        return real(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", which)
    return found


def aimed(seat: str = "") -> list[dict[str, Any]]:
    """The open crons on the test scheduler aimed at the seat's inbox, or at the front door and its slave seat."""
    targets = [{"kind": "inbox", "address": one} for one in ([seat] if seat else [SEAT, SLAVE_SEAT])]
    views: list[dict[str, Any]] = commands.entries(seat_crons.scheduler(SLUG), "cron")
    return [view for view in views if any(target in view["targets"] for target in targets)]


def schedules(seat: str = "") -> list[str]:
    return sorted(view["expression"] for view in aimed(seat))


def ids(seat: str = "") -> list[str]:
    return sorted(view["id"] for view in aimed(seat))


def payload(expression: str) -> str:
    return next(view["payload"] for view in aimed() if view["expression"] == expression)


def by_hand(expression: str, seat: str = SEAT, owner: str = "master@323133-0991") -> str:
    """A cron a master added by hand with agentihooks cron add, owned by the master and aimed at the seat."""
    made = commands.add_cron(seat_crons.scheduler(SLUG), owner, InboxSlot(seat), "by hand", expression=expression)
    return made["id"]


def join(env: Env, monkeypatch: pytest.MonkeyPatch, name: str, role: str = "orchestrator") -> None:
    store = env[0]
    monkeypatch.setattr(ledger, "send", lambda *args, **kwargs: {})
    monkeypatch.setattr(nudge_adapter, "record_master", lambda environ: None)
    monkeypatch.setattr(seat_crons, "swarms", lambda: store)
    ledger.cmd_join(SimpleNamespace(slug=SLUG, name=name, role=role))


def created(repo: str = "/work/repo") -> None:
    assert run(SLUG, "create", "--repo", repo) == 0


def closable(env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A started swarm whose fake ledger takes the close summary and mark and whose snapshot lands in the test folder."""
    fake = env[1]
    fake.summarize = lambda slug, note, by: None
    fake.mark_closed = lambda slug, by: None
    monkeypatch.setattr(cli.snapshot, "path", lambda slug: tmp_path / slug / "snapshot.json")
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    created()
    run(SLUG, "start")


@pytest.mark.feature("master-seat-durable-crons")
def test_start_puts_the_standing_seat_crons_on_the_scheduler(env: Env) -> None:
    created()
    assert schedules() == []
    assert run(SLUG, "start") == 0
    views = aimed()
    assert sorted(view["expression"] for view in views) == ALWAYS
    assert {view["expression"]: view["owner"] for view in views} == {
        COMPLETION: "agentihooks master seat crons",
        NUDGE: "agentihooks master safety nudge",
    }
    assert {view["timezone"] for view in views} == {"UTC"}
    assert payload(COMPLETION).startswith("Task completion check (seat cron), your main duty")
    assert payload(NUDGE).startswith(f"{safety_nudge.TEXT}, read agentihooks swarm sw status")
    assert all(view["payload"].endswith("Write nothing to the operator.") for view in views)


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_a_swarms_seat_cron_document_is_held_for_its_front_door_seat() -> None:
    on = seat_crons.document(seat_crons.swarms(), SLUG)
    assert on.holder == Holder(on.machine, SEAT)


@pytest.mark.feature("scheduler-lease-names-its-holder")
@pytest.mark.parametrize("path", ["ensure", "cancel", "drop_retired", "cancel_slave"])
def test_every_lock_on_a_swarms_document_names_its_front_door_seat(tmp_path: Path, path: str) -> None:
    from scripts.swarm.store import SwarmConfig

    on = seat_crons.document(seat_crons.swarms(), SLUG)
    if path == "ensure":
        seat_crons.ensure(on, SwarmConfig(SLUG, "/work/repo", 2, 1), tmp_path)
    elif path == "cancel":
        seat_crons.cancel(on, SLUG)
    elif path == "drop_retired":
        seat_crons.drop_retired(on, SLAVE_SEAT)
    else:
        seat_crons.cancel_slave(on, SLAVE_SEAT)
    assert json.loads(on.read(seat_crons.LOCK))["last_lease"]["seat"] == SEAT


@pytest.mark.feature("master-seat-durable-crons")
def test_a_second_start_keeps_the_same_seat_crons(env: Env) -> None:
    created()
    run(SLUG, "start")
    first = ids()
    assert run(SLUG, "start") == 0
    assert ids() == first and len(first) == 2


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("seated", [True, False])
def test_the_front_door_master_join_ensures_one_set(env: Env, monkeypatch: pytest.MonkeyPatch, seated: bool) -> None:
    created()
    if seated:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
    join(env, monkeypatch, FRONT)
    first = ids()
    join(env, monkeypatch, FRONT)
    assert schedules() == ALWAYS and ids() == first


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize(
    ("name", "role", "seat"),
    [(BACKEND, "orchestrator", BACKEND_SEAT), (FRONT, "member", SEAT), ("boss", "orchestrator", "")],
)
def test_only_the_front_door_master_join_puts_seat_crons(
    env: Env, monkeypatch: pytest.MonkeyPatch, name: str, role: str, seat: str
) -> None:
    created()
    if seat:
        SeatRegistry(env[0].redis).occupy(seat, name, 1)
    join(env, monkeypatch, name, role)
    assert aimed() == [] and aimed(BACKEND_SEAT) == []


@pytest.mark.feature("master-seat-durable-crons")
def test_hand_made_seat_crons_are_replaced_by_the_ones_the_code_owns(env: Env) -> None:
    created()
    hand = [by_hand(NUDGE), by_hand(COMPLETION, SLAVE_SEAT), by_hand(COMPLETION, SLAVE_SEAT)]
    crew, other = by_hand(CREW), by_hand(NUDGE, "master@other")
    run(SLUG, "start")
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, CREW]) and crew in ids()
    assert [seat_crons.scheduler(SLUG).get(cron).state for cron in hand] == ["cancelled"] * 3
    assert ids("master@other") == [other]


@pytest.mark.feature("master-loop-stall-drive-crons-retired")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_running_swarm_gets_no_master_loop_or_stall_drive_cron_and_loses_a_live_one(
    env: Env, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    created()
    plan = Path.home() / ".agentihooks" / "swarm" / SLUG / "master" / "stall-plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("1. Measure done tasks against added tasks.\n")
    live = [
        code_owned(LOOP, "Master loop (seat cron): read the status"),
        by_hand(LOOP, SLAVE_SEAT, seat_crons.OWNER),
        by_hand(STALL),
        by_hand(STALL, SLAVE_SEAT, seat_crons.OWNER),
    ]
    other = by_hand(LOOP, "master@other")
    if via == "start":
        assert run(SLUG, "start") == 0
    else:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
        join(env, monkeypatch, FRONT)
    assert schedules() == ALWAYS
    assert [seat_crons.scheduler(SLUG).get(cron).state for cron in live] == ["cancelled"] * 4
    assert ids("master@other") == [other]


def code_owned(expression: str, text: str) -> str:
    """A seat cron the code put on the scheduler with a text it no longer holds."""
    made = commands.add_cron(seat_crons.scheduler(SLUG), seat_crons.OWNER, InboxSlot(SEAT), text, expression=expression)
    return made["id"]


@pytest.mark.feature("master-seat-durable-crons")
def test_a_seat_cron_the_code_owns_with_an_older_text_is_replaced_once(env: Env) -> None:
    created()
    old, hand = code_owned(COMPLETION, "Task completion check (seat cron): an older text"), by_hand(NUDGE)
    run(SLUG, "start")
    first = ids()
    assert old not in first and seat_crons.scheduler(SLUG).get(old).state == "cancelled"
    assert payload(COMPLETION).startswith("Task completion check (seat cron), your main duty")
    assert hand not in first and payload(NUDGE).startswith(safety_nudge.TEXT)
    assert schedules() == ALWAYS
    run(SLUG, "start")
    assert ids() == first


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_start_or_join_on_a_swarm_holding_old_drift_check_crons_cancels_them(
    env: Env, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    created()
    old = [by_hand(DRIFT, owner=seat_crons.OWNER), by_hand(DRIFT)]
    crew = by_hand(CREW)
    other = by_hand(DRIFT, "master@other", seat_crons.OWNER)
    if via == "start":
        assert run(SLUG, "start") == 0
    else:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
        join(env, monkeypatch, FRONT)
    assert schedules() == sorted([*ALWAYS, CREW]) and crew in ids()
    assert [seat_crons.scheduler(SLUG).get(cron).state for cron in old] == ["cancelled", "cancelled"]
    assert ids("master@other") == [other]


@pytest.mark.feature("master-seat-durable-crons")
def test_a_fresh_swarm_gets_no_drift_check_cron(env: Env) -> None:
    created()
    state = Path.home() / ".swarm-progress-notification-email" / "repo" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))
    assert run(SLUG, "start") == 0
    assert schedules() == sorted([*ALWAYS, EMAIL])


@pytest.mark.feature("progress-sheet-seat-cron-retired")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_present_progress_sheet_script_adds_no_progress_sheet_cron_and_cancels_a_live_one(
    env: Env, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    created()
    script = Path.home() / ".agentihooks" / "swarm" / SLUG / "master" / "progress-sheet" / "progress_sheet.py"
    script.parent.mkdir(parents=True)
    script.write_text("")
    live = [code_owned(SHEET, "Progress sheet (seat cron): run it"), by_hand(SHEET, SLAVE_SEAT, seat_crons.OWNER)]
    if via == "start":
        assert run(SLUG, "start") == 0
    else:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
        join(env, monkeypatch, FRONT)
    assert schedules() == ALWAYS
    assert [seat_crons.scheduler(SLUG).get(cron).state for cron in live] == ["cancelled", "cancelled"]


@pytest.mark.feature("master-seat-durable-crons")
def test_the_progress_email_cron_follows_its_enabled_state(env: Env) -> None:
    created()
    state = Path.home() / ".swarm-progress-notification-email" / "repo" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))
    run(SLUG, "start")
    assert EMAIL in schedules()
    assert payload(EMAIL) == EMAIL_TEXT
    state.write_text(json.dumps({"enabled": False, "cadence_hours": None}))
    run(SLUG, "start")
    assert schedules() == ALWAYS


@pytest.mark.feature("progress-email-check-any-machine")
def test_every_computer_writes_one_email_check_and_replaces_one_that_names_a_folder(env: Env, tmp_path: Path) -> None:
    created()
    old = by_hand(EMAIL, SLAVE_SEAT, seat_crons.OWNER), by_hand(EMAIL, SLAVE_SEAT)
    on, config = seat_crons.scheduler(SLUG), env[0].config(SLUG)
    held: list[list[str]] = []
    for computer in ("iamroot", "worker"):
        migrated(seat_crons.place(config, tmp_path / computer))
        seat_crons.ensure(on, config, tmp_path / computer)
        held.append([view["id"] for view in aimed() if view["expression"] == EMAIL])
    assert len(held[0]) == 1 and held[0] == held[1]
    assert [on.get(cron).state for cron in old] == ["cancelled", "cancelled"]
    assert payload(EMAIL) == EMAIL_TEXT


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("text", ["not json", "[]", "null", json.dumps({"enabled": "yes"}), json.dumps({"enabled": 1})])
def test_an_unreadable_or_unset_email_state_wants_no_email_cron(env: Env, text: str) -> None:
    created()
    state = Path.home() / ".swarm-progress-notification-email" / "repo" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(text)
    assert run(SLUG, "start") == 0
    assert schedules() == ALWAYS


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("argv", [("stop",), ("stop", "--now"), ("close", "--now")])
def test_stop_and_close_leave_no_seat_cron(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, argv: tuple[str, ...]
) -> None:
    closable(env, monkeypatch, tmp_path)
    by_hand(NUDGE)
    by_hand(CREW)
    other = by_hand(CREW, "master@other")
    assert run(SLUG, *argv) == 0
    assert schedules() == []
    assert ids("master@other") == [other]


@pytest.mark.feature("master-seat-durable-crons")
def test_a_close_handed_to_the_live_master_keeps_the_seat_crons(
    env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    closable(env, monkeypatch, tmp_path)
    master = next(agent for agent in env[0].agents(SLUG) if agent.lane == "master")
    env[2].live.add(master.name)
    capsys.readouterr()
    assert run(SLUG, "close") == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"swarm": SLUG, "asked": master.name}
    assert schedules() == ALWAYS


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_a_join_on_an_ended_swarm_cancels_the_seat_crons(env: Env, monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    created()
    run(SLUG, "start")
    assert schedules() == ALWAYS
    env[0].update(SLUG, state=state)
    join(env, monkeypatch, FRONT)
    assert schedules() == []


@pytest.mark.feature("master-seat-durable-crons")
def test_ensure_holds_the_seat_crons_lock(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    created()
    on = seat_crons.scheduler(SLUG)
    monkeypatch.setattr(seat_crons, "WAIT_S", 0)
    with held(on.state, on.name("seat-crons-lock"), 0):
        with pytest.raises(Busy):
            seat_crons.ensure(on, env[0].config(SLUG), Path.home())
        with pytest.raises(Busy):
            seat_crons.cancel(on, SLUG)


@pytest.fixture
def slept(env: Env, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The sleeps since the swarm was created, on a clock that moves only while something sleeps."""
    created()
    sleeps: list[float] = []
    wall, up = time.time(), time.monotonic()
    monkeypatch.setattr(time, "sleep", sleeps.append)
    monkeypatch.setattr(time, "time", lambda: wall + sum(sleeps))
    monkeypatch.setattr(time, "monotonic", lambda: up + sum(sleeps))
    return sleeps


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("state", ["running", "stopping"])
def test_a_join_after_a_master_died_holding_the_lock_ensures_the_seat_crons_once_it_ran_out(
    env: Env, monkeypatch: pytest.MonkeyPatch, slept: list[float], state: str
) -> None:
    on = seat_crons.scheduler(SLUG)
    acquire(on.state, on.name(seat_crons.LOCK))
    sleep = time.sleep

    def changed(seconds: float) -> None:
        sleep(seconds)
        env[0].update(SLUG, state=state)

    monkeypatch.setattr(time, "sleep", changed)
    join(env, monkeypatch, FRONT)

    assert schedules() == (ALWAYS if state == "running" else [])
    assert LEASE_SECONDS <= sum(slept) <= LEASE_SECONDS + 1


@pytest.mark.feature("master-seat-durable-crons")
def test_a_join_gives_up_with_a_warning_when_the_lock_stays_held(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    on = seat_crons.scheduler(SLUG)
    live = acquire(on.state, on.name(seat_crons.LOCK))
    sleep = time.sleep

    def renewed(seconds: float) -> None:
        sleep(seconds)
        renew(on.state, live)

    monkeypatch.setattr(time, "sleep", renewed)
    join(env, monkeypatch, FRONT)

    assert schedules() == []
    assert "warning: the master seat crons of sw were not ensured: " in capsys.readouterr().err
    assert LEASE_SECONDS < sum(slept) <= LEASE_SECONDS + 11


@pytest.mark.feature("master-seat-durable-crons")
def test_a_start_never_waits_for_a_second_try_because_the_tick_runs_it(
    env: Env, capsys: pytest.CaptureFixture[str], slept: list[float]
) -> None:
    on = seat_crons.scheduler(SLUG)
    acquire(on.state, on.name(seat_crons.LOCK))

    seat_crons.on_start(env[0], SLUG)

    assert "warning: the master seat crons of sw were not ensured: " in capsys.readouterr().err
    assert sum(slept) <= seat_crons.WAIT_S + 1


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize(
    "error",
    [OSError, Busy, commands.CommandError, SwarmError],
)
def test_an_unreachable_scheduler_warns_and_start_and_stop_go_on(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: type[Exception]
) -> None:
    def down(slug: str = SLUG) -> Any:
        raise error("scheduler down")

    created()
    monkeypatch.setattr(seat_crons, "scheduler", down)
    capsys.readouterr()
    assert run(SLUG, "start") == 0
    assert "warning: the master seat crons of sw were not ensured: scheduler down" in capsys.readouterr().err
    assert run(SLUG, "stop") == 0
    assert "warning: the master seat crons of sw were not cancelled: scheduler down" in capsys.readouterr().err


@pytest.mark.feature("master-seat-durable-crons")
def test_an_unreachable_swarm_store_warns_and_the_join_goes_on(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down() -> Any:
        raise SwarmError("Redis is unreachable")

    created()
    monkeypatch.setattr(ledger, "send", lambda *args, **kwargs: {})
    monkeypatch.setattr(nudge_adapter, "record_master", lambda environ: None)
    monkeypatch.setattr(seat_crons, "swarms", down)
    capsys.readouterr()
    ledger.cmd_join(SimpleNamespace(slug=SLUG, name=FRONT, role="orchestrator"))
    out = capsys.readouterr()
    assert json.loads(out.out) == {"joined": FRONT, "slug": SLUG, "role": "orchestrator"}
    assert "warning: the master seat crons of sw were not ensured: Redis is unreachable" in out.err
    assert aimed() == []


def duties(env: Env) -> seat_crons.Place:
    """Where this swarm's seat duty payloads live under the test home."""
    return seat_crons.place(env[0].config(SLUG), Path.home())


def migrated(where: seat_crons.Place) -> None:
    """The duty payloads activation copies to a new host: the resource readings and an enabled email state."""
    for path in (where.resources, where.email):
        path.parent.mkdir(parents=True, exist_ok=True)
    where.resources.write_text("")
    where.email.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))


def carried() -> dict[str, str]:
    """The workstation's hand placed duty crons, carried to this host's scheduler with their workstation texts."""
    on = seat_crons.scheduler(SLUG)
    owner = "master@323133-0991"
    return {
        expression: commands.add_cron(on, owner, InboxSlot(SEAT), text, expression=expression)["id"]
        for expression, text in WORKSTATION.items()
    }


@pytest.mark.feature("master-seat-duties-portable")
def test_place_resolves_the_duty_payloads_under_the_agentihooks_home(env: Env) -> None:
    created()
    where = seat_crons.place(env[0].config(SLUG), Path("/fresh"))
    assert where.resources == Path("/fresh/.agentihooks/swarm/sw/master/resource-check.log")
    assert where.email == Path("/fresh/.swarm-progress-notification-email/repo/state.json")


@pytest.mark.feature("master-seat-duties-portable")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_fresh_home_keeps_every_carried_duty_cron_and_reports_what_it_lacks(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], via: str
) -> None:
    created()
    kept = carried()
    capsys.readouterr()
    if via == "start":
        assert run(SLUG, "start") == 0
    else:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
        join(env, monkeypatch, FRONT)
    err = capsys.readouterr().err
    assert schedules() == sorted([*ALWAYS, *DUTIES])
    assert {view["expression"]: view["id"] for view in aimed() if view["expression"] in kept} == kept
    where = duties(env)
    assert (
        f"warning: the master seat crons of sw keep the {EMAIL} cron without an enabled progress email of repo" in err
    )
    assert f"warning: the master seat crons of sw keep the {RESOURCES} cron without {where.resources}" in err


@pytest.mark.feature("master-seat-duties-portable")
def test_a_fresh_home_with_no_duty_cron_adds_none_and_reports_nothing(
    env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    created()
    capsys.readouterr()
    assert run(SLUG, "start") == 0
    assert schedules() == ALWAYS
    assert "keep the" not in capsys.readouterr().err


@pytest.mark.feature("master-seat-duties-portable")
def test_migrated_payloads_replace_the_carried_workstation_crons_with_portable_code_owned_ones(env: Env) -> None:
    created()
    kept = carried()
    migrated(duties(env))
    assert run(SLUG, "start") == 0
    views = {view["expression"]: view for view in aimed()}
    assert sorted(views) == sorted([*ALWAYS, *DUTIES])
    for expression in DUTIES:
        text = views[expression]["payload"]
        assert views[expression]["owner"] == seat_crons.OWNER
        assert seat_crons.scheduler(SLUG).get(kept[expression]).state == "cancelled"
        assert str(Path.home()) not in text
        workstation = ("/home/iamroot", "~/dev/", "tcc-ecosystem", "run python3 ", "scratchpad", "Workstation")
        assert [word for word in workstation if word in text] == []


@pytest.mark.feature("master-seat-duties-portable")
def test_the_resource_check_follows_its_per_swarm_file(env: Env) -> None:
    created()
    where = duties(env)
    run(SLUG, "start")
    assert schedules() == ALWAYS
    where.resources.parent.mkdir(parents=True)
    where.resources.write_text("")
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, RESOURCES])
    resource = payload(RESOURCES)
    assert resource.startswith("Resource check (seat cron): find CPU and memory leaks")
    assert "above one core for ten minutes" in resource and "Never kill a shared ledger server" in resource
    assert resource.endswith(seat_crons.QUIET)
    assert "1) This host: top sampled" in resource and "2) Cluster: kubectl top pods" in resource
    assert "agentihooks duty-state read sw readings" in resource
    where.resources.unlink()
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, RESOURCES])


@pytest.mark.feature("master-seat-duties-portable")
@pytest.mark.parametrize(
    ("expression", "tools", "expected"),
    [
        (EMAIL, ("jq",), "jq"),
        (RESOURCES, ("kubectl",), "kubectl"),
        (RESOURCES, ("top",), "top"),
        (RESOURCES, ("top", "kubectl"), "top, kubectl"),
    ],
)
def test_a_host_missing_a_declared_executable_keeps_the_live_cron_and_names_it(
    env: Env,
    capsys: pytest.CaptureFixture[str],
    duty_tools: set[str],
    expression: str,
    tools: tuple[str, ...],
    expected: str,
) -> None:
    created()
    migrated(duties(env))
    hand = by_hand(expression)
    duty_tools.difference_update(tools)
    capsys.readouterr()
    assert run(SLUG, "start") == 0
    assert [view["id"] for view in aimed() if view["expression"] == expression] == [hand]
    assert (
        f"warning: the master seat crons of sw keep the {expression} cron without {expected}" in capsys.readouterr().err
    )


@pytest.mark.feature("master-seat-duties-portable")
def test_an_explicit_email_off_cancels_and_ensure_leaves_the_email_history_as_it_was(env: Env) -> None:
    created()
    where = duties(env)
    where.email.parent.mkdir(parents=True)
    where.email.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))
    history = where.email.parent / "history.json"
    history.write_text(json.dumps({"last_sent": "2026-12-05T23:43:00Z", "reported_commits": ["a1"]}))
    sent = history.read_bytes()
    run(SLUG, "start")
    assert EMAIL in schedules()
    where.email.write_text(json.dumps({"enabled": False, "cadence_hours": None}))
    run(SLUG, "start")
    assert EMAIL not in schedules()
    assert history.read_bytes() == sent
    assert sorted(path.name for path in where.email.parent.iterdir()) == ["history.json", "state.json"]


@pytest.mark.feature("master-seat-duties-portable")
@pytest.mark.parametrize("text", ["not json", json.dumps({"cadence_hours": 1}), json.dumps({"enabled": 0})])
def test_an_email_state_without_an_explicit_off_keeps_the_live_email_cron(
    env: Env, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    created()
    where = duties(env)
    where.email.parent.mkdir(parents=True)
    where.email.write_text(text)
    hand = by_hand(EMAIL)
    capsys.readouterr()
    assert run(SLUG, "start") == 0
    assert [view["id"] for view in aimed() if view["expression"] == EMAIL] == [hand]
    assert (
        f"warning: the master seat crons of sw keep the {EMAIL} cron without an enabled progress email of repo"
        in capsys.readouterr().err
    )


@pytest.mark.feature("slave-takes-seat-crons")
def test_on_slave_placed_keeps_a_report_cron_a_slave_made_by_hand(env: Env) -> None:
    created()
    hand = by_hand(CREW, "slave-2@sw", "slave@323133-0992")
    seat_crons.on_slave_placed(SLUG, "slave-2@sw")
    assert ids("slave-2@sw") == [hand]


@pytest.mark.feature("slave-takes-seat-crons")
@pytest.mark.parametrize(
    "hook,step,args,word",
    [
        ("on_slave_placed", "drop_retired", ("slave-2@sw",), "cancelled"),
        ("on_slave_retired", "cancel_slave", (SLAVE_SEAT,), "cancelled"),
    ],
)
def test_the_slave_seat_hooks_warn_with_the_slug_and_the_right_word_when_the_scheduler_errs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    hook: str,
    step: str,
    args: tuple[str, ...],
    word: str,
) -> None:
    def failing(on: object, slave: str) -> None:
        raise SwarmError("no host")

    monkeypatch.setattr(seat_crons, step, failing)
    getattr(seat_crons, hook)(SLUG, *args)
    assert capsys.readouterr().err == f"warning: the master seat crons of {SLUG} were not {word}: no host\n"


@pytest.mark.feature("slave-takes-seat-crons")
@pytest.mark.parametrize("step", ["drop_retired", "cancel_slave"])
def test_the_slave_seat_steps_take_the_seat_crons_lock(env: Env, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    from scripts.events.bus import StateStore

    created()
    on = seat_crons.scheduler(SLUG)
    real_held = seat_crons.held
    captured: list[str] = []

    def spying_held(state: StateStore, name: str, wait_s: float, holder: Holder) -> object:
        captured.append(name)
        return real_held(state, name, wait_s, holder)

    monkeypatch.setattr(seat_crons, "held", spying_held)
    getattr(seat_crons, step)(on, SLAVE_SEAT)
    assert captured == [on.name(seat_crons.LOCK)]
