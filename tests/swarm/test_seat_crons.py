from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.scheduler import commands
from scripts.scheduler.lease import Busy, held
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
ALWAYS = sorted([LOOP, NUDGE])
DUTIES = sorted([SHEET, EMAIL, STALL, RESOURCES])
DECLARED = frozenset({"jq", "top", "kubectl"})
WORKSTATION = {
    SHEET: "Progress sheet cron: cd ~/scratchpad/agentihooks/sw-master/progress-sheet and run "
    "/home/iamroot/dev/tcc-ecosystem/.venv/bin/python progress_sheet.py run.",
    EMAIL: "Progress email due check: from ~/dev/tcc-ecosystem/agentihooks run bash /home/iamroot/dev/tcc-ecosystem/"
    "agentihooks-bundle/profiles/master/.claude/skills/swarm-progress-notification-email/scripts/due_check.sh "
    "/home/iamroot/.swarm-progress-notification-email/agentihooks.",
    STALL: "Progress stall drive: read the stall plan in the master seat scratch folder file stall-plan.md and append "
    "the reading to stall-readings.log.",
    RESOURCES: "Resource check: 1) Workstation: top sampled over a few seconds, docker stats. 3) Compare with the "
    "previous check's numbers kept in the master seat scratch folder resource-check file.",
}
STUB = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    "Path('receipt.json').write_text(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}))\n"
)
HOOKS = {name: getattr(seat_crons, name) for name in ("on_start", "on_stop", "on_join")}
env, run = test_cli.env, test_cli.run


@pytest.fixture(autouse=True)
def fake_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real seat cron hooks, over one fake scheduler and swarm store per test in place of this host's."""
    import fakeredis

    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler.core import Scheduler
    from scripts.swarm.store import RedisStore

    redis = fakeredis.FakeRedis(decode_responses=True)
    for name, hook in HOOKS.items():
        monkeypatch.setattr(seat_crons, name, hook)
    monkeypatch.setattr(
        seat_crons, "scheduler", lambda: Scheduler(RedisStateStore(redis, "scheduler"), machine="proof")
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


def aimed(seat: str = SEAT) -> list[dict[str, Any]]:
    """The open crons on the test scheduler aimed at the seat's inbox."""
    target = {"kind": "inbox", "address": seat}
    return [view for view in commands.entries(seat_crons.scheduler(), "cron") if target in view["targets"]]


def schedules(seat: str = SEAT) -> list[str]:
    return sorted(view["expression"] for view in aimed(seat))


def ids(seat: str = SEAT) -> list[str]:
    return sorted(view["id"] for view in aimed(seat))


def payload(expression: str) -> str:
    return next(view["payload"] for view in aimed() if view["expression"] == expression)


def by_hand(expression: str, seat: str = SEAT, owner: str = "master@323133-0991") -> str:
    """A cron a master added by hand with agentihooks cron add, owned by the master and aimed at the seat."""
    made = commands.add_cron(seat_crons.scheduler(), owner, InboxSlot(seat), "by hand", expression=expression)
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
    assert {view["owner"] for view in views} == {"agentihooks master seat crons"}
    assert {view["timezone"] for view in views} == {"UTC"}
    assert payload(LOOP).startswith("Master loop (seat cron): read agentihooks swarm sw status")
    assert payload(NUDGE).startswith(f"{safety_nudge.TEXT}, read agentihooks swarm sw status")
    assert all(view["payload"].endswith("Write nothing to the operator.") for view in views)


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
def test_hand_made_seat_crons_are_adopted_and_their_duplicates_cancelled(env: Env) -> None:
    created()
    nudge, loop, extra, crew = by_hand(NUDGE), by_hand(LOOP), by_hand(LOOP), by_hand(CREW)
    other = by_hand(NUDGE, "master@other")
    run(SLUG, "start")
    run(SLUG, "start")
    found: dict[str, list[str]] = {}
    for view in aimed():
        found.setdefault(view["expression"], []).append(view["id"])
    assert found[NUDGE] == [nudge] and found[CREW] == [crew]
    assert len(found[LOOP]) == 1 and found[LOOP][0] in (loop, extra)
    assert sorted(found) == sorted([*ALWAYS, CREW])
    dropped = extra if found[LOOP] == [loop] else loop
    assert seat_crons.scheduler().get(dropped).state == "cancelled"
    assert ids("master@other") == [other]


def code_owned(expression: str, text: str) -> str:
    """A seat cron the code put on the scheduler with a text it no longer holds."""
    made = commands.add_cron(seat_crons.scheduler(), seat_crons.OWNER, InboxSlot(SEAT), text, expression=expression)
    return made["id"]


@pytest.mark.feature("master-handoff-carries-orders")
def test_the_master_loop_cron_reads_the_operator_orders_every_loop(env: Env) -> None:
    created()
    run(SLUG, "start")
    assert payload(LOOP) == (
        "Master loop (seat cron): read agentihooks swarm sw status, read agentihooks api --slug sw get orders and act "
        "on each order with nothing claimed or in a pull request, clear every focus whose tasks are claimed, in a pull "
        "request or done, except an operator ordered focus, never cleared without his words, list the urgent tasks "
        "and each open pull request of a focused task with what blocks it and "
        "what can run in parallel, queue priority for green unblockers, reopen pull request tasks whose owner is gone "
        "and decide every follow up. Act on each. Only the operator's words clear an order. "
        "Write nothing to the operator."
    )


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_the_master_loop_cron_keeps_an_operator_ordered_focus_until_his_words() -> None:
    (loop,) = [cron.prompt for cron in seat_crons.CRONS if cron.expression == LOOP]
    assert "except an operator ordered focus, never cleared without his words" in loop
    assert "Only the operator's words clear an order." in loop


@pytest.mark.feature("master-handoff-carries-orders")
def test_a_seat_cron_the_code_owns_with_an_older_text_is_replaced_once(env: Env) -> None:
    created()
    old, hand = code_owned(LOOP, "Master loop (seat cron): an older text"), by_hand(NUDGE)
    run(SLUG, "start")
    first = ids()
    assert old in first and seat_crons.scheduler().get(old).state == "active"
    assert payload(LOOP).startswith("Master loop (seat cron): read agentihooks swarm sw status, read agentihooks api")
    assert hand in first and payload(NUDGE) == "by hand"
    assert schedules() == ALWAYS
    run(SLUG, "start")
    assert ids() == first


@pytest.mark.feature("master-handoff-carries-orders")
def test_a_hand_made_cron_is_adopted_in_place_of_an_older_code_owned_one(env: Env) -> None:
    created()
    old, hand = code_owned(LOOP, "Master loop (seat cron): an older text"), by_hand(LOOP)
    run(SLUG, "start")
    assert [view["id"] for view in aimed() if view["expression"] == LOOP] == [hand]
    assert seat_crons.scheduler().get(old).state == "cancelled"


@pytest.mark.feature("master-handoff-carries-orders")
@pytest.mark.parametrize("hand_made_first", [True, False])
def test_a_hand_made_cron_is_adopted_in_place_of_the_code_owned_one_wherever_it_is_listed(
    env: Env, monkeypatch: pytest.MonkeyPatch, hand_made_first: bool
) -> None:
    created()
    run(SLUG, "start")
    [mine] = [view["id"] for view in aimed() if view["expression"] == LOOP]
    hand = by_hand(LOOP)
    listed = seat_crons.aimed

    def ordered(on: Any, seat: str) -> list[dict[str, Any]]:
        return sorted(listed(on, seat), key=lambda view: (view["id"] == hand) != hand_made_first)

    monkeypatch.setattr(seat_crons, "aimed", ordered)
    run(SLUG, "start")
    assert [view["id"] for view in aimed() if view["expression"] == LOOP] == [hand]
    assert seat_crons.scheduler().get(mine).state == "cancelled"


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_start_or_join_on_a_swarm_holding_old_drift_check_crons_cancels_them(
    env: Env, monkeypatch: pytest.MonkeyPatch, via: str
) -> None:
    created()
    old = [by_hand(DRIFT, owner=seat_crons.OWNER), by_hand(DRIFT)]
    loop, crew = by_hand(LOOP), by_hand(CREW)
    other = by_hand(DRIFT, "master@other", seat_crons.OWNER)
    if via == "start":
        assert run(SLUG, "start") == 0
    else:
        SeatRegistry(env[0].redis).occupy(SEAT, FRONT, 1)
        join(env, monkeypatch, FRONT)
    assert schedules() == sorted([*ALWAYS, CREW]) and {loop, crew} <= set(ids())
    assert [seat_crons.scheduler().get(cron).state for cron in old] == ["cancelled", "cancelled"]
    assert ids("master@other") == [other]


@pytest.mark.feature("master-seat-durable-crons")
def test_a_fresh_swarm_gets_no_drift_check_cron(env: Env) -> None:
    created()
    script = duties(env).sheet
    script.parent.mkdir(parents=True)
    script.write_text("")
    state = Path.home() / ".swarm-progress-notification-email" / "repo" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))
    assert run(SLUG, "start") == 0
    assert schedules() == sorted([LOOP, NUDGE, SHEET, EMAIL])


@pytest.mark.feature("master-seat-durable-crons")
def test_the_progress_sheet_cron_follows_the_master_seat_script(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    created()
    run(SLUG, "start")
    assert SHEET not in schedules()
    script = duties(env).sheet
    script.parent.mkdir(parents=True)
    script.write_text("")
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, SHEET])
    assert payload(SHEET).startswith(
        f"Progress sheet (seat cron): cd {script.parent} and run {sys.executable} {script} run"
    )
    assert payload(SHEET).endswith("Act on anything it shows stalled. Write nothing to the operator.")
    script.unlink()
    capsys.readouterr()
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, SHEET])
    assert f"keep the {SHEET} cron without {script}" in capsys.readouterr().err


@pytest.mark.feature("master-seat-durable-crons")
def test_the_progress_email_cron_follows_its_enabled_state(env: Env) -> None:
    created()
    state = Path.home() / ".swarm-progress-notification-email" / "repo" / "state.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))
    run(SLUG, "start")
    assert EMAIL in schedules()
    assert payload(EMAIL).startswith(
        f"Progress email due check (seat cron): run the swarm-progress-notification-email skill's due_check.sh with {state.parent}."
    )
    state.write_text(json.dumps({"enabled": False, "cadence_hours": None}))
    run(SLUG, "start")
    assert schedules() == ALWAYS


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
    on = seat_crons.scheduler()
    monkeypatch.setattr(seat_crons, "WAIT_S", 0)
    with held(on.state, on.name("seat-crons-lock"), 0):
        with pytest.raises(Busy):
            seat_crons.ensure(on, env[0].config(SLUG), Path.home())
        with pytest.raises(Busy):
            seat_crons.cancel(on, SLUG)


@pytest.mark.feature("master-seat-durable-crons")
@pytest.mark.parametrize(
    "error",
    [OSError, Busy, commands.CommandError, SwarmError],
)
def test_an_unreachable_scheduler_warns_and_start_and_stop_go_on(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: type[Exception]
) -> None:
    def down() -> Any:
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
    """The duty payloads activation copies to a new host: the sheet script, the stall plan, the resource readings and
    an enabled email state."""
    for path in (where.sheet, where.stall, where.resources, where.email):
        path.parent.mkdir(parents=True, exist_ok=True)
    where.sheet.write_text("")
    where.stall.write_text("1. Measure done tasks against added tasks.\n")
    where.resources.write_text("")
    where.email.write_text(json.dumps({"enabled": True, "cadence_hours": 1}))


def carried() -> dict[str, str]:
    """The workstation's hand placed duty crons, carried to this host's scheduler with their workstation texts."""
    on = seat_crons.scheduler()
    owner = "master@323133-0991"
    return {
        expression: commands.add_cron(on, owner, InboxSlot(SEAT), text, expression=expression)["id"]
        for expression, text in WORKSTATION.items()
    }


@pytest.mark.feature("master-seat-duties-portable")
def test_place_resolves_the_duty_payloads_under_the_agentihooks_home(env: Env) -> None:
    created()
    where = seat_crons.place(env[0].config(SLUG), Path("/fresh"))
    folder = Path("/fresh/.agentihooks/swarm/sw/master")
    assert where.sheet == folder / "progress-sheet" / "progress_sheet.py"
    assert (where.stall, where.readings) == (folder / "stall-plan.md", folder / "stall-readings.log")
    assert where.resources == folder / "resource-check.log"
    assert where.email == Path("/fresh/.swarm-progress-notification-email/repo/state.json")


@pytest.mark.feature("master-seat-duties-portable")
@pytest.mark.parametrize("via", ["start", "join"])
def test_a_fresh_home_keeps_every_carried_duty_cron_and_reports_what_it_lacks(
    env: Env, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], via: str
) -> None:
    created()
    kept = carried()
    duties(env).stall.mkdir(parents=True)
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
    for expression, lacked in ((SHEET, where.sheet), (EMAIL, f"an enabled {where.email}"), (STALL, where.stall)):
        assert f"warning: the master seat crons of sw keep the {expression} cron without {lacked}" in err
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
    before = {expression: seat_crons.scheduler().get(entry_id).record for expression, entry_id in kept.items()}
    migrated(duties(env))
    assert run(SLUG, "start") == 0
    views = {view["expression"]: view for view in aimed()}
    assert sorted(views) == sorted([*ALWAYS, *DUTIES])
    for expression in DUTIES:
        text = views[expression]["payload"]
        assert views[expression]["owner"] == seat_crons.OWNER
        record = seat_crons.scheduler().get(kept[expression]).record
        assert views[expression]["id"] == kept[expression]
        for field in ("id", "due", "state", "slots", "started_at"):
            assert record[field] == before[expression][field]
        assert str(Path.home()) in text
        workstation = ("/home/iamroot", "~/dev/", "tcc-ecosystem", "run python3 ", "scratchpad", "Workstation")
        assert [word for word in workstation if word in text] == []


@pytest.mark.feature("master-seat-duties-portable")
def test_the_placed_sheet_command_runs_the_per_swarm_script_with_the_released_interpreter(env: Env) -> None:
    created()
    where = duties(env)
    where.sheet.parent.mkdir(parents=True)
    where.sheet.write_text(STUB)
    run(SLUG, "start")
    found = re.search(r"cd (\S+) and run (\S+) (\S+) run;", payload(SHEET))
    assert found is not None
    folder, python, script = found.groups()
    assert (Path(folder), python, Path(script)) == (where.sheet.parent, sys.executable, where.sheet)
    subprocess.run([python, script, "run"], cwd=folder, check=True, timeout=60)
    receipt = json.loads((where.sheet.parent / "receipt.json").read_text())
    assert receipt["argv"] == ["run"]
    assert Path(receipt["cwd"]).resolve() == where.sheet.parent.resolve()


@pytest.mark.feature("master-seat-duties-portable")
def test_the_stall_drive_and_resource_check_follow_their_per_swarm_files(env: Env) -> None:
    created()
    where = duties(env)
    run(SLUG, "start")
    assert schedules() == ALWAYS
    where.stall.parent.mkdir(parents=True)
    where.stall.write_text("1. Measure done tasks against added tasks.\n")
    where.resources.write_text("")
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, STALL, RESOURCES])
    assert payload(STALL).startswith(f"Progress stall drive (seat cron): read the stall plan {where.stall} ")
    assert str(where.readings) in payload(STALL)
    assert "Never answer with an excuse" in payload(STALL)
    resource = payload(RESOURCES)
    assert resource.startswith("Resource check (seat cron): find CPU and memory leaks")
    assert "above one core for ten minutes" in resource and "Never kill a shared ledger server" in resource
    assert payload(STALL).endswith(seat_crons.QUIET) and resource.endswith(seat_crons.QUIET)
    assert "1) This host: top sampled" in resource and "2) Cluster: kubectl top pods" in resource
    assert str(where.resources) in resource
    where.stall.unlink()
    run(SLUG, "start")
    assert schedules() == sorted([*ALWAYS, STALL, RESOURCES])


@pytest.mark.feature("master-seat-duties-portable")
@pytest.mark.parametrize(("expression", "tool"), [(EMAIL, "jq"), (RESOURCES, "kubectl"), (RESOURCES, "top")])
def test_a_host_missing_a_declared_executable_keeps_the_live_cron_and_names_it(
    env: Env, capsys: pytest.CaptureFixture[str], duty_tools: set[str], expression: str, tool: str
) -> None:
    created()
    migrated(duties(env))
    hand = by_hand(expression)
    duty_tools.discard(tool)
    capsys.readouterr()
    assert run(SLUG, "start") == 0
    assert [view["id"] for view in aimed() if view["expression"] == expression] == [hand]
    assert f"warning: the master seat crons of sw keep the {expression} cron without {tool}" in capsys.readouterr().err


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
        f"warning: the master seat crons of sw keep the {EMAIL} cron without an enabled {where.email}"
        in capsys.readouterr().err
    )


@pytest.mark.feature("scheduler-seat-failover")
def test_a_master_join_on_another_host_keeps_the_existing_seat_schedule_records(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler.core import Scheduler

    created()
    run(SLUG, "start")
    first = ids()
    source = seat_crons.scheduler()
    before = {entry_id: source.get(entry_id).record for entry_id in first}
    state = source.state
    assert isinstance(state, RedisStateStore)
    survivor = Scheduler(RedisStateStore(state.redis, "scheduler-survivor"), machine="survivor")
    monkeypatch.setattr(seat_crons, "scheduler", lambda: survivor)
    assert run(SLUG, "start") == 0
    assert {entry_id: source.get(entry_id).record for entry_id in first} == before
    assert survivor.records() == []
    assert all(source.get(entry_id).state == "active" for entry_id in first)


@pytest.mark.feature("scheduler-seat-failover")
def test_distinct_manual_reminders_sharing_an_expression_keep_both_payloads(env: Env) -> None:
    created()
    source = seat_crons.scheduler()
    safety = commands.add_cron(source, "master@323133-0991", InboxSlot(SEAT), "safety nudge", expression=NUDGE)
    fan = commands.add_cron(source, "master@323133-1335", InboxSlot(SEAT), "fan reminder", expression=NUDGE)
    assert run(SLUG, "start") == 0
    assert source.get(safety["id"]).state == "active"
    assert source.get(fan["id"]).state == "active"
    assert source.get(safety["id"]).record["payload"] == "safety nudge"
    assert source.get(fan["id"]).record["payload"] == "fan reminder"


@pytest.mark.feature("scheduler-seat-failover")
def test_reconciliation_on_another_host_waits_for_the_common_seat_cron_lock(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.redis_state import RedisStateStore
    from scripts.scheduler.core import Scheduler

    created()
    source = seat_crons.scheduler()
    state = source.state
    assert isinstance(state, RedisStateStore)
    survivor = Scheduler(RedisStateStore(state.redis, "scheduler-survivor"), machine="survivor")
    monkeypatch.setattr(seat_crons, "WAIT_S", 0)
    shared = RedisStateStore(state.redis, "scheduler")
    with held(shared, "agentihooks.scheduler.seat-crons-lock", 0):
        with pytest.raises(Busy):
            seat_crons.ensure(survivor, env[0].config(SLUG), Path.home())
        with pytest.raises(Busy):
            seat_crons.cancel(survivor, SLUG)
    assert source.records() == []
    assert survivor.records() == []


@pytest.mark.feature("scheduler-seat-failover")
def test_a_ready_host_refreshes_code_owned_paths_without_replacing_a_pending_occurrence(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events.redis_state import RedisStateStore
    from scripts.inbox.seats import SeatRegistry
    from scripts.inbox.store import InboxStore
    from scripts.scheduler.core import Scheduler
    from scripts.scheduler.seats import SeatDispatch

    created()
    source = seat_crons.scheduler()
    state = source.state
    assert isinstance(state, RedisStateStore)
    SeatRegistry(state.redis).occupy(SEAT, FRONT, at=1)
    text = "run /workstation/python /workstation/progress_sheet.py"
    entry_id = code_owned(SHEET, text)
    due = source.get(entry_id).record["due"]

    def unavailable(self: InboxSlot, event: dict[str, Any], receipt: str, store: object) -> None:
        raise RuntimeError("delivery unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(InboxSlot, "deliver", unavailable)
        source.run_due(now=due)
    before = source.get(entry_id).record
    assert before["state"] == "pending"
    migrated(duties(env))
    survivor = Scheduler(RedisStateStore(state.redis, "scheduler-survivor"), machine="survivor")
    seat_crons.ensure(survivor, env[0].config(SLUG), Path.home())
    after = source.get(entry_id).record
    for field in ("id", "owner", "due", "state", "slots", "started_at"):
        assert after[field] == before[field]
    for field in ("id", "scheduled_at", "fired_at", "slots", "delivered"):
        assert after["pending"][field] == before["pending"][field]
    assert str(duties(env).sheet) in after["payload"]
    SeatDispatch(survivor.state).run_due(now=due)
    receipt = before["pending"]["id"] + ":" + before["pending"]["slots"][0]["id"]
    item = InboxStore(state.redis).get(receipt)
    assert item.text == text


@pytest.mark.feature("scheduler-seat-failover")
def test_manual_timezone_targets_and_pending_receipts_survive_reconciliation(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    created()
    source = seat_crons.scheduler()
    entries = []
    for timezone, extra in (("UTC", False), ("Asia/Kolkata", False), ("UTC", True)):
        entry = source.cron(owner="master@323133-0991", payload="manual", expression=NUDGE, timezone=timezone, now=0)
        entry.timeout.connect(InboxSlot(SEAT))
        if extra:
            entry.timeout.connect(InboxSlot("master@other"))
        entry.start(now=0)
        entries.append(entry)

    def unavailable(self: InboxSlot, event: dict[str, Any], receipt: str, store: object) -> None:
        raise RuntimeError("delivery unavailable")

    with monkeypatch.context() as fault:
        fault.setattr(InboxSlot, "deliver", unavailable)
        source.run_due(now=3000)
    before = {entry.id: entry.record for entry in entries}
    duplicate = source.cron(owner="master@323133-0991", payload="manual", expression=NUDGE, now=0)
    duplicate.timeout.connect(InboxSlot(SEAT))
    duplicate.start(now=0)
    assert run(SLUG, "start") == 0
    assert {entry.id: entry.record for entry in entries} == before
    assert all(entry.state == "pending" for entry in entries)
