import json
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm import dispatch_seat, lifetime, naming, prompt, seat_spawn
from scripts.swarm import tick as tick_module
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.templates import DEFAULT_PROFILES
from scripts.swarm.tick import tick
from tests.swarm.test_tick import FakeLedger, FakeRuntime

SLUG = "sw"
NOW = 1_800_000_000_000
MINUTE = 60_000
ROLE = Path(__file__).resolve().parents[2] / "profiles" / "package" / "roles" / "dispatcher"


def priority(row_id="pr1", item="tasks/t5", text="Pick the release day", age=15 * MINUTE):
    return {"id": row_id, "item": item, "text": text, "at": NOW - age}


def doc(*rows):
    return {"tasks": [], "phases": [], "questions": [], "followups": [], "priorities": list(rows)}


def swarm(autonomy="full"):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    store.update(SLUG, state="running", autonomy=autonomy)
    return store


def seats(store):
    return [a for a in store.agents(SLUG) if a.lane == dispatch_seat.LANE]


def run(store, runtime, found, now=NOW):
    return dispatch_seat.run(SLUG, store.config(SLUG), store, runtime, found, now)


def test_an_unresolved_priority_at_full_autonomy_spawns_one_seat_whose_prompt_names_it():
    store, runtime = swarm(), FakeRuntime()
    actions = run(store, runtime, doc(priority()))
    [seat] = seats(store)
    assert runtime.spawned == [(dispatch_seat.LANE, seat.name, dispatch_seat.SEAT)]
    assert actions == [f"spawned dispatcher {seat.name} for 1 trigger"]
    assert naming.parse(seat.name).kind == "dispatcher"
    assert seat.seat == seat_address(SLUG, "dispatcher") == f"dispatcher@{SLUG}"
    text = prompt.build(SLUG, "/repo", dispatch_seat.LANE, seat.name, runtime.tasks[0], autonomy="full")
    assert text.startswith(f"You are {seat.name}, the dispatcher of swarm {SLUG}")
    assert "tasks/t5" in text and "Pick the release day" in text and "15 minutes" in text
    assert run(store, runtime, doc(priority()), NOW + MINUTE) == []
    assert len(runtime.spawned) == 1


@pytest.mark.parametrize("autonomy", ["manual", "assist", "delegate"])
def test_below_full_autonomy_no_seat_spawns(autonomy):
    store, runtime = swarm(autonomy), FakeRuntime()
    assert run(store, runtime, doc(priority())) == []
    assert runtime.spawned == [] and seats(store) == []


def test_a_priority_younger_than_fifteen_minutes_is_no_trigger():
    store, runtime = swarm(), FakeRuntime()
    assert run(store, runtime, doc(priority(age=15 * MINUTE - 1))) == []
    assert runtime.spawned == []
    assert dispatch_seat.triggers(doc(priority(age=15 * MINUTE)), NOW)[0]["minutes"] == 15


def test_a_live_seat_is_woken_once_by_inbox_for_each_new_trigger():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    [seat] = seats(store)
    later = priority("pr2", "followups/f1", "Approve the lane cap", age=20 * MINUTE)
    actions = run(store, runtime, doc(priority(), later), NOW + MINUTE)
    assert actions == [f"woke {seat.name} with 1 new trigger"]
    [item] = InboxStore(store.redis).inbox(f"dispatcher@{SLUG}")
    assert InboxStore(store.redis).inbox(seat.name) == []
    assert item.sender == "swarm" and "followups/f1" in item.text and "tasks/t5" not in item.text
    assert run(store, runtime, doc(priority(), later), NOW + 2 * MINUTE) == []
    assert len(runtime.spawned) == 1


def test_the_seat_ends_when_its_triggers_close_or_autonomy_drops():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    [seat] = seats(store)
    assert run(store, runtime, doc(), NOW + MINUTE) == [f"ended dispatcher {seat.name}: its triggers closed"]
    assert [a.state for a in seats(store)] == ["finished"]
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    store.update(SLUG, autonomy="delegate")
    assert run(store, runtime, doc(priority()), NOW + MINUTE)[0].startswith("ended dispatcher")


def test_done_from_the_seat_is_refused_while_a_trigger_is_open_and_names_it():
    store = swarm()
    refused = dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(priority()), NOW)
    assert refused == (
        "dispatcher triggers are still open; settle them, or the tick ends your seat once they close:\n"
        "- The priority on tasks/t5 is unresolved after 15 minutes: Pick the release day"
    )


def test_done_from_the_seat_names_every_open_trigger_one_per_line():
    from scripts.swarm import dev_red

    store = swarm()
    dev_red.hold(store.redis, SLUG, "t9", 77)
    found = {**doc(priority()), "tasks": [{"id": "t9", "state": "blocked"}]}
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, found, NOW).splitlines()[1:] == [
        "- The priority on tasks/t5 is unresolved after 15 minutes: Pick the release day",
        "- Dev Tests run 77 is red and holds these blocked tasks: t9. Propose a focus to the master if one would help.",
    ]


HANDED = "dispatcher@a1b2c3-0001"


@pytest.mark.parametrize("by", ["master@a1b2c3-0001", "engineer@a1b2c3-0002", "ledger", "dispatcher", None])
def test_a_priority_the_dispatcher_handed_to_the_operator_is_no_trigger_while_others_stay(by):
    handed = {**priority("pr2", "tasks/t9", "Release the seven held tasks"), "by": HANDED}
    other = {**priority("pr3", "followups/f1", "Approve the lane cap"), "by": by}
    assert dispatch_seat.triggers(doc(handed, other), NOW) == [
        {"id": "pr3", "item": "followups/f1", "text": "Approve the lane cap", "minutes": 15}
    ]


def test_done_from_the_seat_passes_with_handed_priorities_open_and_refuses_with_an_unsettled_one():
    store = swarm()
    handed = [
        {**priority(f"pr{n}", f"followups/f{n}", f"Rotate token {n}"), "by": HANDED.replace("0001", f"000{n}")}
        for n in range(1, 4)
    ]
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(*handed), NOW) == ""
    unsettled = priority("pr9", "tasks/t9", "Unblock the deploy")
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(*handed, unsettled), NOW).splitlines()[1:] == [
        "- The priority on tasks/t9 is unresolved after 15 minutes: Unblock the deploy"
    ]


@pytest.mark.parametrize("autonomy, age", [("full", 15 * MINUTE - 1), ("delegate", 15 * MINUTE)])
def test_done_from_the_seat_passes_once_no_trigger_is_open(autonomy, age):
    store = swarm(autonomy)
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(priority(age=age)), NOW) == ""


def test_done_from_the_seat_passes_while_the_swarm_sleeps_as_the_tick_raises_nothing_then():
    store = swarm()
    store.redis.set(store.key(SLUG, "master-retired-tasks"), json.dumps(["t1"]))
    found = {**doc(priority()), "tasks": [{"id": "t1", "state": "done"}]}
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, found, NOW) == ""
    woken = {**found, "tasks": [{"id": "t2", "state": "open"}]}
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, woken, NOW).startswith("dispatcher triggers")
    assert lifetime.sleeping(SLUG, store, {"t2": woken["tasks"][0]}) is False
    assert store.redis.get(store.key(SLUG, "master-retired-tasks")) is None
    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, found, NOW).startswith("dispatcher triggers")


@pytest.mark.feature("swarm-session-cap")
def test_no_session_slot_holds_the_spawn():
    store, runtime = swarm(), FakeRuntime(full=True)
    assert run(store, runtime, doc(priority())) == ["no session slot for the dispatcher, waiting"]
    assert seats(store) == []


def test_a_failed_spawn_leaves_no_seat_record():
    store, runtime = swarm(), FakeRuntime(fail=True)
    assert run(store, runtime, doc(priority())) == ["dispatcher spawn failed: herdr down"]
    assert seats(store) == []


@pytest.mark.parametrize(
    "refused",
    [
        "no hive for dispatch has room: remote cpu: five minute load 1.17 on 8 CPUs, fits 0 more",
        "no hive has room, and the local machine runs 4 of its 4 agents",
        ", and the local machine runs 4 of its 4 agents: cpu: five minute load 1.17 on 8 CPUs",
    ],
)
def test_a_refused_hive_reservation_waits_instead_of_failing_the_spawn(refused):
    store, runtime = swarm(), FakeRuntime(crash=tick_module.SpawnError(refused, "unavailable"))
    assert run(store, runtime, doc(priority())) == [f"the dispatcher waits: {refused}"]
    assert seats(store) == []


class PriorityLedger(FakeLedger):
    def state(self, slug):
        return {**super().state(slug), "priorities": [priority()]}


def test_the_tick_spawns_the_seat_at_full_autonomy_only():
    for autonomy, spawned in (("full", 1), ("delegate", 0)):
        store, runtime = swarm(autonomy), FakeRuntime()
        tick(SLUG, store, PriorityLedger([]), runtime, NOW)
        assert sum(lane == dispatch_seat.LANE for lane, _, _ in runtime.spawned) == spawned


OPERATOR_ONLY = {
    "questions/q1": {},
    "tasks/t1": {"state": "pr", "awaiting": "approval"},
    "followups/f1": {"needs_operator": True},
}


def operator_only_doc(*extra):
    rows = [priority(f"pr{n}", path, f"Decide {n}") for n, path in enumerate(OPERATOR_ONLY)]
    found = doc(*rows, *extra)
    found["tasks"] = [{"id": "t1", **OPERATOR_ONLY["tasks/t1"]}]
    found["followups"] = [{"id": "f1", **OPERATOR_ONLY["followups/f1"]}]
    return found


@pytest.mark.parametrize("path", list(OPERATOR_ONLY))
def test_a_priority_only_the_operator_can_settle_is_no_trigger(path):
    name, item_id = path.split("/")
    found = {**doc(priority("pr1", path, "Decide it")), name: [{"id": item_id, **OPERATOR_ONLY[path]}]}
    assert dispatch_seat.triggers(found, NOW) == []


@pytest.mark.parametrize("path", ["tasks/t1", "followups/f1", "phases/p1"])
def test_the_same_item_without_an_operator_decision_is_a_trigger(path):
    name, item_id = path.split("/")
    found = {**doc(priority("pr1", path, "Decide it")), name: [{"id": item_id}]}
    assert dispatch_seat.triggers(found, NOW) == [{"id": "pr1", "item": path, "text": "Decide it", "minutes": 15}]


def test_a_question_is_no_trigger_even_once_it_is_gone():
    assert dispatch_seat.triggers(doc(priority("pr1", "questions/q1", "Decide it")), NOW) == []


def test_triggers_read_a_ledger_without_questions_or_followups():
    rows = [priority("pr1", "questions/q1", "Decide it"), priority("pr2", "followups/f1", "Approve the lane cap")]
    assert dispatch_seat.triggers({"priorities": rows}, NOW) == [
        {"id": "pr2", "item": "followups/f1", "text": "Approve the lane cap", "minutes": 15}
    ]


def test_no_seat_spawns_while_every_open_priority_waits_on_the_operator():
    store, runtime = swarm(), FakeRuntime()
    for minute in range(3):
        assert run(store, runtime, operator_only_doc(), NOW + minute * MINUTE) == []
    assert runtime.spawned == [] and seats(store) == []
    unsettled = priority("pr9", "tasks/t9", "Unblock the deploy")
    [action] = run(store, runtime, operator_only_doc(unsettled), NOW)
    [seat] = seats(store)
    assert action == f"spawned dispatcher {seat.name} for 1 trigger"
    assert runtime.tasks[0]["triggers"] == [
        {"id": "pr9", "item": "tasks/t9", "text": "Unblock the deploy", "minutes": 15}
    ]


def test_no_seat_spawns_while_the_swarm_is_paused_and_one_spawns_once_it_runs():
    store, runtime = swarm(), FakeRuntime()
    store.update(SLUG, state="paused")
    for minute in range(3):
        assert run(store, runtime, doc(priority()), NOW + minute * MINUTE) == []
    assert runtime.spawned == [] and seats(store) == []
    store.update(SLUG, state="running")
    [action] = run(store, runtime, doc(priority()), NOW + 3 * MINUTE)
    [seat] = seats(store)
    assert action == f"spawned dispatcher {seat.name} for 1 trigger"


def test_a_live_seat_is_still_woken_while_the_swarm_is_paused():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    [seat] = seats(store)
    store.update(SLUG, state="paused")
    later = priority("pr2", "followups/f2", "Approve the lane cap", age=20 * MINUTE)
    assert run(store, runtime, doc(priority(), later), NOW + MINUTE) == [f"woke {seat.name} with 1 new trigger"]
    assert len(runtime.spawned) == 1


def test_the_seat_spawn_helper_names_records_and_places_a_seat():
    store, runtime = swarm(), FakeRuntime()
    record, placed = seat_spawn.place(
        SLUG, store.config(SLUG), store, runtime, dispatch_seat.LANE, NOW, lambda r: {"id": r.task}
    )
    assert (record.lane, record.task, record.seat) == ("dispatch", "dispatcher", f"dispatcher@{SLUG}")
    assert placed.pane_id and record.name in runtime.live
    assert store.seats.occupant(record.seat).occupant == record.name


def test_the_dispatcher_naming_type_and_profile():
    name = naming.build("dispatcher", "a1b2c3", 1)
    assert name == "dispatcher@a1b2c3-0001" and naming.lane_of(name) == "dispatch"
    assert naming.PATTERNS["pane"].fullmatch(naming.plain(name))
    assert DEFAULT_PROFILES["dispatch"] == "dispatcher"
    assert "name: dispatcher" in (ROLE / "profile.yml").read_text()
    conditions = {p.name for p in (ROLE / ".claude" / "conditions").iterdir()}
    assert "pre-edit+write+notebookedit-no_code_edits.py" in conditions
    assert "pre-mcp__serena-no_serena_writes.py" in conditions


NAME = "dispatcher@a1b2c3-0001"
LED = f"agentihooks api --slug {SLUG} --as {NAME}"
PROMPT = f"""You are {NAME}, the dispatcher of swarm {SLUG}, working beside its master in the repo /repo. \
The swarm runs at full autonomy.
The tick woke you because its deterministic passes could not settle these triggers:
- The priority on tasks/t5 is unresolved after 15 minutes: Pick the release day
Your seat dispatcher@{SLUG} has no history yet: no handoff document, no recap and no learned notes.
Run agentihooks seat brief before your first command: it prints your seat's culture, handoff, latest recap, canon \
whole, then the newest own notes within a byte budget, and names the command that reads the notes it left out.

Before anything else, run once: {LED} join. Read each trigger's item through the ledger API with \
agentihooks ledger --slug {SLUG} get <item> (priorities/<id>, tasks/<id> or followups/<id>).
Settle each trigger within the swarm's autonomy with the agentihooks commands, the classifiers and read only sub \
agents: comment on its item with {LED} comment <item> "<text>", close a decided follow up, rank a task, and clear the \
priority once it is resolved with {LED} priority clear <priority id>.
For a decision only the operator can make, tell the master by inbox and leave the trigger open. Never ask the \
operator yourself: the ledger refuses every agent question, priority and needs operator follow up. Send anything he \
must decide to the front door master by inbox: agentihooks msg send master@{SLUG} "<text>". You never edit code or \
config files, commit, merge or claim a task.
After each trigger, tell the master what you did: agentihooks msg send master@{SLUG} "<plain words>".
New triggers arrive as inbox messages: answer one with agentihooks msg reply <id> "<text>", or close it with \
agentihooks msg close <id> done "<where the work went>".
While you wait on a trigger, declare it: agentihooks swarm {SLUG} wait 30 --reason "<what you wait on>".
When every trigger is closed, run {LED} leave, then agentihooks swarm {SLUG} done and stop: the swarm ends your \
session.
Write ledger comments and messages in plain words: no ids, paths, hashes or dashes.
"""
TRIGGER_LINE = "- The priority on tasks/t5 is unresolved after 15 minutes: Pick the release day\n"


def test_the_dispatcher_prompt_is_built_from_its_triggers_and_seat():
    task = {"seat": f"dispatcher@{SLUG}", "triggers": dispatch_seat.triggers(doc(priority()), NOW)}
    assert prompt.build(SLUG, "/repo", dispatch_seat.LANE, NAME, task, autonomy="full") == PROMPT
    bare = prompt.build_dispatcher(SLUG, "/repo", NAME, {"seat": f"dispatcher@{SLUG}"}, "full")
    assert bare == PROMPT.replace(TRIGGER_LINE, "")
    assert "The swarm runs at delegate autonomy." in prompt.build_dispatcher(SLUG, "/repo", NAME, {})


def test_triggers_read_only_stale_priorities_and_tolerate_a_ledger_without_any():
    assert dispatch_seat.triggers({}, NOW) == []
    rows = [priority(), priority("pr2", age=30 * MINUTE + 59_999), priority("pr3", age=MINUTE)]
    assert dispatch_seat.triggers(doc(*rows), NOW) == [
        {"id": "pr1", "item": "tasks/t5", "text": "Pick the release day", "minutes": 15},
        {"id": "pr2", "item": "tasks/t5", "text": "Pick the release day", "minutes": 30},
    ]


def test_the_spawned_seat_carries_its_triggers_time_and_sent_marks():
    store, runtime = swarm(), FakeRuntime()
    found = doc(priority(), priority("pr2", "followups/f1", "Approve the lane cap"))
    assert run(store, runtime, found) == [f"spawned dispatcher {NAME} for 2 triggers"]
    [seat] = seats(store)
    assert (seat.started_at, seat.task, seat.state, seat.pane_id) == (NOW, "dispatcher", "working", "w1:p1")
    task = runtime.tasks[0]
    assert (task["id"], task["title"], task["seat"]) == ("dispatcher", "Dispatch", f"dispatcher@{SLUG}")
    assert task["triggers"] == dispatch_seat.triggers(found, NOW)
    sent = store.redis.hgetall(store.key(SLUG, dispatch_seat.SENT))
    assert {key: json.loads(value) for key, value in sent.items()} == {t["id"]: t for t in task["triggers"]}


def test_the_wake_message_lists_each_new_trigger():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    rows = [priority(), priority("pr2", "followups/f1", "A"), priority("pr3", "tasks/t1", "B", age=16 * MINUTE)]
    assert run(store, runtime, doc(*rows)) == [f"woke {NAME} with 2 new triggers"]
    [item] = InboxStore(store.redis).inbox(f"dispatcher@{SLUG}")
    assert item.text == (
        f"New dispatcher triggers in swarm {SLUG}:\n"
        "- The priority on followups/f1 is unresolved after 15 minutes: A\n"
        "- The priority on tasks/t1 is unresolved after 16 minutes: B\n"
        "Settle each one, then tell the master what you did."
    )


def test_a_finished_seat_is_never_woken_and_the_closed_triggers_are_forgotten():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    run(store, runtime, doc(), NOW + MINUTE)
    assert not store.redis.exists(store.key(SLUG, dispatch_seat.SENT))
    actions = run(store, runtime, doc(priority()), NOW + 2 * MINUTE)
    assert actions == ["spawned dispatcher dispatcher@a1b2c3-0002 for 1 trigger"]
    assert InboxStore(store.redis).inbox(f"dispatcher@{SLUG}") == []


def test_a_stopping_or_sleeping_swarm_spawns_no_seat():
    store, runtime = swarm(), FakeRuntime()
    assert dispatch_seat.run(SLUG, store.config(SLUG), store, runtime, doc(priority()), NOW, sleeping=True) == []
    store.update(SLUG, state="stopping")
    assert run(store, runtime, doc(priority())) == []
    assert runtime.spawned == []


@pytest.mark.feature("dispatcher-kept-without-sleep-answer")
def test_a_pass_with_no_sleep_answer_keeps_the_live_seat_and_ends_it_only_in_a_sleeping_swarm() -> None:
    store, runtime = swarm(), FakeRuntime()
    found = {**doc(priority()), "tasks": [{"id": "t1", "state": "done"}]}
    run(store, runtime, found)
    [seat] = seats(store)
    config = store.config(SLUG)
    dispatch_seat.run(SLUG, config, store, runtime, found, NOW + MINUTE, sleeping=None)
    assert [kept.name for kept in seats(store) if kept.state != "finished"] == [seat.name]
    store.redis.set(store.key(SLUG, "master-retired-tasks"), json.dumps(["t1"]))
    ended = dispatch_seat.run(SLUG, config, store, runtime, found, NOW + 2 * MINUTE, sleeping=None)
    assert ended == [f"ended dispatcher {seat.name}: {dispatch_seat.CLOSED}"]


def test_a_distributed_controller_leaves_the_seat_to_the_workstation_hive():
    from scripts.swarm import controller, lease
    from scripts.swarm_v2.runtime.base import Placement, RuntimeRouter

    store, inner = swarm(), FakeRuntime()
    inner.router = RuntimeRouter([], placement=Placement("kubernetes"))
    runtime = controller.FencedRuntime(store, SLUG, lease.acquire(store, SLUG, "anton"), inner, "distributed")
    assert run(store, runtime, doc(priority())) == [f"the workstation hive spawns {dispatch_seat.LANE} work"]
    assert inner.spawned == [] and seats(store) == []


def test_placement_reads_the_seat_as_the_task_it_refuses():
    asked = []

    class Refusing(FakeRuntime):
        def placement_refusal(self, lane, task):
            asked.append((lane, task))
            return "no headless hive for dispatch has room"

    store, runtime = swarm(), Refusing()
    assert run(store, runtime, doc(priority())) == ["no headless hive for dispatch has room"]
    assert asked == [(dispatch_seat.LANE, {"id": dispatch_seat.SEAT})]
    assert runtime.spawned == [] and seats(store) == []


def test_a_full_host_holds_the_seat_spawn():
    from tests.swarm.test_host_gate import MEMORY, _decide

    store, runtime = swarm(), FakeRuntime()
    _decide(store, 1, slug=SLUG, granted_at=NOW - MINUTE)
    tick_module._spend_host(store, "earlier", NOW - 1)
    held = f"holding the dispatcher spawn: host memory room 1, 1 spawned since it was granted: {MEMORY}"
    assert run(store, runtime, doc(priority())) == [held]
    assert tick_module.spawn_holds(store, SLUG) == [held]
    assert seat_spawn.host_hold(SLUG, swarm(), NOW, "dispatcher") == ""


def test_a_failed_seat_spawn_names_the_record_and_the_error():
    store, runtime = swarm(), FakeRuntime(fail=True)
    with pytest.raises(seat_spawn.SeatFailed) as raised:
        seat_spawn.place(SLUG, store.config(SLUG), store, runtime, dispatch_seat.LANE, NOW, lambda r: {"id": r.task})
    failed = raised.value
    assert str(failed) == "herdr down" and str(failed.error) == "herdr down"
    assert failed.record.name == NAME and [a.name for a in store.agents(SLUG)] == [NAME]


def test_the_seat_spawn_helper_stamps_the_seat_and_the_host_spend():
    store, runtime = swarm(), FakeRuntime()
    record, _ = seat_spawn.place(
        SLUG, store.config(SLUG), store, runtime, dispatch_seat.LANE, NOW, lambda r: {"id": r.task}
    )
    assert (record.started_at, record.state, record.name) == (NOW, "starting", NAME)
    assert [(e["occupant"], e["at"]) for e in store.seats.history(record.seat)] == [(NAME, NOW)]
    assert store.redis.zrange(tick_module.HOST_SPENDS, 0, -1, withscores=True) == [(NAME, float(NOW))]
    assert runtime.tasks == [{"id": "dispatcher"}]
    assert int(store.names.entry(NAME)["spawned_at"]) == NOW


def test_a_seat_placed_on_a_hive_spends_no_workstation_host_room():
    from dataclasses import replace

    class OnHive(FakeRuntime):
        def spawn(self, config, lane, name, task):
            placed = super().spawn(config, lane, name, task)
            record = next(a for a in store.agents(SLUG) if a.name == name)
            return replace(placed, execution=replace(record, hive="remote"))

    store, runtime = swarm(), OnHive()
    record, _ = seat_spawn.place(
        SLUG, store.config(SLUG), store, runtime, dispatch_seat.LANE, NOW, lambda r: {"id": r.task}
    )
    assert record.name == NAME
    assert store.redis.zrange(tick_module.HOST_SPENDS, 0, -1) == []


def test_a_seat_failing_on_a_hive_releases_its_hive_room_and_launch_slot():
    from dataclasses import replace

    from scripts.hive import admission
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm.tick import SpawnError

    class FailsOnHive(FakeRuntime):
        def spawn(self, config, lane, name, task):
            record = next(a for a in store.agents(SLUG) if a.name == name)
            hive = replace(record, hive="remote", runtime_target={"host_id": "remote"}, state="launching")
            started = store.start_execution(SLUG, hive, "")
            assert slots.reserve("claude:acct", started.execution_id, 6, 300_000)
            assert admission.reserve(store.redis, "remote", f"{SLUG}/{name}", 3) == (True, 0)
            raise SpawnError("hive launch failed: ambiguous", "ambiguous")

    store, runtime = swarm(), FailsOnHive()
    slots = LaunchSlots(store.redis)
    with pytest.raises(seat_spawn.SeatFailed):
        seat_spawn.place(SLUG, store.config(SLUG), store, runtime, dispatch_seat.LANE, NOW, lambda r: {"id": r.task})
    assert admission.pending(store.redis, "remote") == 0
    assert slots.counts() == {}


def crew(found, members=(), joined=()):
    return {**found, "_meta": {"members": {name: {"role": "member"} for name in members}, "join_history": dict(joined)}}


def test_a_seat_that_left_the_ledger_is_ended_while_its_triggers_stay_open():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    left = crew(doc(priority()), joined={NAME: [NOW + 10_000]})
    assert run(store, runtime, left, NOW + MINUTE) == [f"ended dispatcher {NAME}: it left the ledger"]
    assert [a.state for a in seats(store)] == ["finished"]


@pytest.mark.parametrize(
    "members, joined",
    [((), ()), ((NAME,), {NAME: [NOW + 10_000]}), ((), {NAME: [NOW - 1]})],
    ids=["not joined yet", "still a member", "joined only before this launch"],
)
def test_a_seat_that_has_not_left_the_ledger_is_kept(members, joined):
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    later = priority("pr2", "followups/f1", "Approve the lane cap")
    actions = run(store, runtime, crew(doc(priority(), later), members, joined), NOW + MINUTE)
    assert actions == [f"woke {NAME} with 1 new trigger"]
    assert [a.state for a in seats(store)] == ["working"]


def test_triggers_a_departed_seat_left_open_spawn_no_seat_and_a_new_trigger_does():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    gone = {NAME: [NOW + 10_000]}
    run(store, runtime, crew(doc(priority()), joined=gone), NOW + MINUTE)
    assert store.redis.smembers(store.key(SLUG, "dispatch-left")) == {"pr1"}
    assert run(store, runtime, crew(doc(priority()), joined=gone), NOW + 2 * MINUTE) == []
    later = priority("pr2", "followups/f1", "Approve the lane cap")
    actions = run(store, runtime, crew(doc(priority(), later), joined=gone), NOW + 3 * MINUTE)
    assert actions == ["spawned dispatcher dispatcher@a1b2c3-0002 for 2 triggers"]
    assert runtime.tasks[-1]["triggers"] == [
        {"id": "pr1", "item": "tasks/t5", "text": "Pick the release day", "minutes": 18},
        {"id": "pr2", "item": "followups/f1", "text": "Approve the lane cap", "minutes": 18},
    ]
    run(store, runtime, doc(), NOW + 4 * MINUTE)
    assert not store.redis.exists(store.key(SLUG, "dispatch-left"))


def test_a_trigger_that_opened_after_the_last_wake_spawns_a_seat_once_the_departed_seat_ends():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    later = priority("pr2", "followups/f1", "Approve the lane cap")
    gone = crew(doc(priority(), later), joined={NAME: [NOW + 10_000]})
    assert run(store, runtime, gone, NOW + MINUTE) == [f"ended dispatcher {NAME}: it left the ledger"]
    assert store.redis.smembers(store.key(SLUG, "dispatch-left")) == {"pr1"}
    assert run(store, runtime, gone, NOW + 2 * MINUTE) == ["spawned dispatcher dispatcher@a1b2c3-0002 for 2 triggers"]
    assert [t["id"] for t in runtime.tasks[-1]["triggers"]] == ["pr1", "pr2"]


def test_a_seat_that_left_before_any_trigger_was_sent_is_ended_and_holds_none():
    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    store.redis.delete(store.key(SLUG, dispatch_seat.SENT))
    gone = crew(doc(priority()), joined={NAME: [NOW + 10_000]})
    assert run(store, runtime, gone, NOW + MINUTE) == [f"ended dispatcher {NAME}: it left the ledger"]
    assert not store.redis.exists(store.key(SLUG, "dispatch-left"))


def test_a_held_trigger_that_closes_is_forgotten_so_its_return_spawns_a_seat():
    store, runtime = swarm(), FakeRuntime()
    later = priority("pr2", "followups/f1", "Approve the lane cap")
    run(store, runtime, doc(priority(), later))
    gone = {NAME: [NOW + 10_000]}
    run(store, runtime, crew(doc(priority(), later), joined=gone), NOW + MINUTE)
    assert store.redis.smembers(store.key(SLUG, "dispatch-left")) == {"pr1", "pr2"}
    assert run(store, runtime, crew(doc(priority()), joined=gone), NOW + 2 * MINUTE) == []
    assert store.redis.smembers(store.key(SLUG, "dispatch-left")) == {"pr1"}
    actions = run(store, runtime, crew(doc(priority(), later), joined=gone), NOW + 3 * MINUTE)
    assert actions == ["spawned dispatcher dispatcher@a1b2c3-0002 for 2 triggers"]


def test_the_tick_retires_the_process_of_a_seat_that_left_the_ledger_within_two_ticks():
    class Ledger(FakeLedger):
        def state(self, slug):
            found = {**super().state(slug), "priorities": [priority()]}
            return {**found, "_meta": {**found["_meta"], "members": {}, "join_history": self.joined}}

    store, runtime, ledger = swarm(), FakeRuntime(), Ledger([])
    ledger.joined = {}
    tick(SLUG, store, ledger, runtime, NOW)
    [seat] = seats(store)
    ledger.joined = {seat.name: [NOW + 10_000]}
    assert f"ended dispatcher {seat.name}: it left the ledger" in tick(SLUG, store, ledger, runtime, NOW + MINUTE)
    assert f"retired {seat.name}" in tick(SLUG, store, ledger, runtime, NOW + 2 * MINUTE)
    assert runtime.killed == [seat.name] and seats(store) == []
    assert sum(lane == dispatch_seat.LANE for lane, _, _ in runtime.spawned) == 1


def test_the_swarm_config_reaches_the_seat_spawn():
    class Recording(FakeRuntime):
        def spawn(self, config, lane, name, task):
            self.configs = [*getattr(self, "configs", []), config]
            return super().spawn(config, lane, name, task)

    store, runtime = swarm(), Recording()
    config = store.config(SLUG)
    dispatch_seat.run(SLUG, config, store, runtime, doc(priority()), NOW)
    assert runtime.configs == [config]


def sleep(store):
    store.redis.set(store.key(SLUG, "master-retired-tasks"), json.dumps([]))


def pause(store):
    store.update(SLUG, state="paused")


@pytest.mark.parametrize("hold", [sleep, pause], ids=["sleeping", "paused"])
def test_a_sleeping_or_paused_swarm_tick_spawns_no_dispatcher(hold):
    store, runtime = swarm(), FakeRuntime()
    hold(store)
    tick(SLUG, store, PriorityLedger([]), runtime, NOW)
    assert [lane for lane, _, _ in runtime.spawned if lane == dispatch_seat.LANE] == []
    assert seats(store) == []


REPORT = {
    "bottleneck": "review",
    "window_hours": 4,
    "total": 7200.0,
    "seconds": {"engineering": 1800.0, "ci": 1800.0, "review": 3600.0, "host": 0.0, "quota": 0.0},
    "at": NOW - 5 * MINUTE,
}


def held(store, named="review", ticks=3):
    from scripts.swarm import bottleneck

    store.redis.set(store.key(SLUG, bottleneck.KEY), json.dumps({**REPORT, "bottleneck": named}))
    store.redis.set(
        store.key(SLUG, dispatch_seat.STREAK), json.dumps({"named": named, "ticks": ticks, "at": REPORT["at"]})
    )


def test_a_bottleneck_no_lane_rule_covers_spawns_a_seat_naming_it():
    from scripts.swarm import bottleneck

    store, runtime = swarm(), FakeRuntime()
    held(store)
    assert run(store, runtime, doc()) == [f"spawned dispatcher {NAME} for 1 trigger"]
    [trigger] = runtime.tasks[0]["triggers"]
    report = bottleneck.line(REPORT, NOW)
    assert trigger == {"id": "bottleneck:review", "kind": "bottleneck", "ticks": 3, "text": report}
    text = prompt.build(SLUG, "/repo", dispatch_seat.LANE, NAME, runtime.tasks[0], autonomy="full")
    assert (
        f"- The bottleneck report named the same share 3 ticks running and no lane rule covers it: {report}\n" in text
    )
    assert report.startswith("bottleneck review and queue: 50 percent")


@pytest.mark.parametrize(("named", "ticks"), [("review", 2), ("", 3)])
def test_a_short_or_covered_bottleneck_is_no_trigger(named, ticks):
    store = swarm()
    held(store, named, ticks)
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []
    assert dispatch_seat.uncovered(swarm(), SLUG, NOW) == []


@pytest.mark.parametrize("named", ["ci", "engineering", "host"])
def test_a_lane_bottleneck_is_a_trigger_since_no_pass_moves_seats(named):
    store = swarm()
    held(store, named, 3)
    assert [t["id"] for t in dispatch_seat.uncovered(store, SLUG, NOW)] == [f"bottleneck:{named}"]


def report_at(store, named, at):
    from scripts.swarm import bottleneck

    store.redis.set(store.key(SLUG, bottleneck.KEY), json.dumps({**REPORT, "bottleneck": named, "at": at}))


def streak_of(store):
    return json.loads(store.redis.get(store.key(SLUG, dispatch_seat.STREAK)) or "{}")


@pytest.mark.parametrize("named", ["review", "ci", "engineering", "host"])
def test_three_fresh_reports_naming_one_share_trigger_and_a_repeat_counts_once(named):
    store = swarm()
    for n in range(2):
        report_at(store, named, NOW - (3 - n) * MINUTE)
        assert dispatch_seat.uncovered(store, SLUG, NOW) == []
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []
    assert streak_of(store) == {"named": named, "ticks": 2, "at": NOW - 2 * MINUTE, "since": NOW - 3 * MINUTE}
    report_at(store, named, NOW - MINUTE)
    assert [t["ticks"] for t in dispatch_seat.uncovered(store, SLUG, NOW)] == [3]


def test_reports_three_minutes_apart_trigger_on_the_second_report():
    store = swarm()
    report_at(store, "review", NOW - 4 * MINUTE)
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []
    report_at(store, "review", NOW - MINUTE)
    assert [t["ticks"] for t in dispatch_seat.uncovered(store, SLUG, NOW)] == [2]


def test_a_stored_streak_start_wins_over_its_report_count():
    store = swarm()
    started = {"named": "review", "ticks": 1, "at": NOW - 2 * MINUTE, "since": NOW - 4 * MINUTE}
    store.redis.set(store.key(SLUG, dispatch_seat.STREAK), json.dumps(started))
    report_at(store, "review", NOW - MINUTE)
    assert [t["ticks"] for t in dispatch_seat.uncovered(store, SLUG, NOW)] == [2]
    assert streak_of(store)["since"] == NOW - 4 * MINUTE


def test_a_streak_older_code_kept_is_anchored_from_its_report_count():
    older = {"named": "review", "ticks": 3, "at": NOW - MINUTE}
    found = dispatch_seat.streak(older, {"bottleneck": "review", "at": NOW})
    assert found == {"named": "review", "ticks": 4, "at": NOW, "since": NOW - 3 * MINUTE}


def test_another_share_restarts_the_streak_and_a_read_only_call_writes_nothing():
    store = swarm()
    report_at(store, "review", NOW - 2 * MINUTE)
    dispatch_seat.uncovered(store, SLUG, NOW)
    report_at(store, "ci", NOW - MINUTE)
    dispatch_seat.uncovered(store, SLUG, NOW, write=False)
    assert streak_of(store) == {"named": "review", "ticks": 1, "at": NOW - 2 * MINUTE, "since": NOW - 2 * MINUTE}
    dispatch_seat.uncovered(store, SLUG, NOW)
    assert streak_of(store) == {"named": "ci", "ticks": 1, "at": NOW - MINUTE, "since": NOW - MINUTE}


def test_no_report_leaves_the_streak_unwritten():
    store = swarm()
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []
    assert store.redis.get(store.key(SLUG, dispatch_seat.STREAK)) is None


@pytest.mark.parametrize("ci_agent", ["auto", "claude"])
def test_quota_pressure_closes_after_automatic_routing_is_applied(ci_agent):
    store = swarm()
    store.update(SLUG, lanes={"eng": {"agent": "claude"}, "ci": {"agent": ci_agent}})
    held(store, "quota")
    quota_caps(store, eng=0)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    assert "bottleneck" in dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(), NOW)

    store.update(SLUG, lanes={"eng": {"agent": "auto"}, "ci": {"agent": ci_agent}})
    quota_caps(store, eng=2)

    assert dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(), NOW) == ""


def quota_caps(store, eng=0, ci=1):
    store.redis.set(
        store.key(SLUG, "quota-capacity"),
        json.dumps({"configured": {"eng": 2, "ci": 1}, "effective": {"eng": eng, "ci": ci}}),
    )


@pytest.mark.parametrize(("agent", "eng"), [("claude", 2), ("auto", 0)])
def test_quota_pressure_stays_open_without_both_routing_and_capacity_recovery(agent, eng):
    store = swarm()
    store.update(SLUG, lanes={"eng": {"agent": "claude"}})
    held(store, "quota")
    quota_caps(store)
    assert dispatch_seat.uncovered(store, SLUG, NOW)

    store.update(SLUG, lanes={"eng": {"agent": agent}})
    quota_caps(store, eng=eng)

    assert dispatch_seat.uncovered(store, SLUG, NOW)


def test_quota_pressure_requires_recovery_for_every_affected_lane():
    store = swarm()
    store.update(SLUG, lanes={"eng": {"agent": "claude"}, "ci": {"agent": "claude"}})
    held(store, "quota")
    quota_caps(store, ci=0)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    store.update(SLUG, lanes={"eng": {"agent": "auto"}, "ci": {"agent": "claude"}})
    quota_caps(store, eng=2)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    store.update(SLUG, lanes={"eng": {"agent": "auto"}, "ci": {"agent": "auto"}})
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []


@pytest.mark.parametrize(("named", "ticks", "age"), [("review", 3, 0), ("quota", 2, 0), ("quota", 3, 16 * MINUTE)])
def test_a_new_quota_trigger_does_not_inherit_the_previous_affected_lanes(named, ticks, age):
    store = swarm()
    store.update(SLUG, lanes={"eng": {"agent": "claude"}, "ci": {"agent": "claude"}})
    held(store, "quota")
    quota_caps(store)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    held(store, named, ticks)
    dispatch_seat.uncovered(store, SLUG, NOW + age)

    held(store, "quota")
    quota_caps(store, eng=2, ci=0)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    store.update(SLUG, lanes={"eng": {"agent": "claude"}, "ci": {"agent": "auto"}})
    quota_caps(store, eng=2)

    assert dispatch_seat.uncovered(store, SLUG, NOW) == []


def test_automatic_routing_without_a_recorded_capacity_deficit_leaves_quota_open():
    store = swarm()
    store.update(SLUG, lanes={"eng": {"agent": "auto"}})
    held(store, "quota")
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    quota_caps(store, eng=2)
    assert dispatch_seat.uncovered(store, SLUG, NOW)


@pytest.mark.parametrize("lanes", [{}, {"eng": {}}])
def test_quota_recovery_accepts_the_default_automatic_routing(lanes):
    store = swarm()
    held(store, "quota")
    quota_caps(store)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    store.update(SLUG, lanes=lanes)
    quota_caps(store, eng=2)
    assert dispatch_seat.uncovered(store, SLUG, NOW) == []


@pytest.mark.parametrize("decision", [{}, {"effective": {"ci": 1}}])
def test_quota_recovery_stays_open_when_the_affected_capacity_is_unknown(decision):
    store = swarm()
    held(store, "quota")
    quota_caps(store)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps(decision))
    assert dispatch_seat.uncovered(store, SLUG, NOW)


def test_a_configured_lane_without_an_effective_cap_is_not_attributed_to_quota():
    store = swarm()
    held(store, "quota")
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"configured": {"eng": 2}}))
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    quota_caps(store, eng=2)
    assert dispatch_seat.uncovered(store, SLUG, NOW)


def test_a_bottleneck_whose_report_stopped_fifteen_minutes_ago_closes():
    store, runtime = swarm(), FakeRuntime()
    held(store)
    fresh = REPORT["at"] + dispatch_seat.STALE_MS
    assert [t["id"] for t in dispatch_seat.uncovered(store, SLUG, fresh)] == ["bottleneck:review"]
    assert dispatch_seat.uncovered(store, SLUG, fresh + 1) == []
    run(store, runtime, doc())
    assert run(store, runtime, doc(), fresh + 1) == [f"ended dispatcher {NAME}: its triggers closed"]


def test_a_red_dev_holding_blocked_tasks_asks_for_a_focus() -> None:
    from scripts.swarm import dev_red

    store, runtime = swarm(), FakeRuntime()
    for task_id, run_id in (("t2", 41), ("t1", 42), ("t3", 43)):
        dev_red.hold(store.redis, SLUG, task_id, run_id)
    tasks = [{"id": "t2", "state": "blocked"}, {"id": "t1", "state": "blocked"}, {"id": "t3", "state": "open"}]
    found = {**doc(), "tasks": tasks}
    assert dispatch_seat.red_dev(store, SLUG, found) == [
        {"id": "dev-red:42", "kind": "focus", "run": 42, "text": "t1, t2"}
    ]
    assert run(store, runtime, found) == [f"spawned dispatcher {NAME} for 1 trigger"]
    text = prompt.build(SLUG, "/repo", dispatch_seat.LANE, NAME, runtime.tasks[0], autonomy="full")
    assert (
        "- Dev Tests run 42 is red and holds these blocked tasks: t1, t2. Propose a focus to the master if one "
        "would help.\n" in text
    )
    assert dispatch_seat.red_dev(store, SLUG, {**doc(), "tasks": tasks[2:]}) == []
    assert dispatch_seat.red_dev(swarm(), SLUG, found) == []
    assert dispatch_seat.red_dev(store, SLUG, {}) == []


def test_every_trigger_kind_wakes_the_live_seat_once_and_closes_with_its_signal():
    from scripts.swarm import dev_red

    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    held(store)
    dev_red.hold(store.redis, SLUG, "t1", 42)
    found = {**doc(priority()), "tasks": [{"id": "t1", "state": "blocked"}]}
    assert run(store, runtime, found, NOW + MINUTE) == [f"woke {NAME} with 2 new triggers"]
    [item] = InboxStore(store.redis).inbox(f"dispatcher@{SLUG}")
    assert "no lane rule covers it" in item.text and "Dev Tests run 42 is red" in item.text
    assert run(store, runtime, found, NOW + 2 * MINUTE) == []
    store.update(SLUG, autonomy="delegate")
    assert run(store, runtime, found, NOW + 3 * MINUTE) == [f"ended dispatcher {NAME}: its triggers closed"]


def hive_member(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    """Refuse each command on a key the grant of a hive member leaves out, as its login would."""
    from fnmatch import fnmatchcase

    from redis.exceptions import NoPermissionError

    from scripts.hive import auth
    from tests.redis_key_guard import READS

    grant = auth._acl_keys("m1")
    readable = [pattern[3:] for pattern in grant if pattern.startswith("%R~")]
    writable = [pattern[1:] for pattern in grant if pattern.startswith("~")]

    def validate(name: str, *args: Any) -> None:
        if name in ("SCAN", "KEYS", "PUBLISH"):
            return
        if name == "EVAL":
            keys, allowed = args[2 : 2 + int(args[1])], writable
        else:
            keys = args if name in ("DEL", "UNLINK", "EXISTS", "TOUCH", "MGET", "WATCH", "RENAME") else args[:1]
            allowed = readable + writable if name in READS else writable
        for key in keys:
            if not any(fnmatchcase(key, pattern) for pattern in allowed):
                raise NoPermissionError("No permissions to access a key")

    monkeypatch.setattr(store.redis.server, "on_command", validate)
    for variable in ("AGENTIHOOKS_HIVE_REDIS_URL", "AGENTIHOOKS_SWARM_REDIS_URL"):
        monkeypatch.setenv(variable, "redis://hive.example:6380/0")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")


def test_the_hive_member_rules_refuse_a_key_outside_the_grant(monkeypatch):
    from redis.exceptions import NoPermissionError

    store = swarm()
    hive_member(monkeypatch, store)
    assert store.config(SLUG).slug == SLUG
    with pytest.raises(NoPermissionError, match="No permissions to access a key"):
        store.redis.delete(store.key(SLUG, "dispatcher-quota-lanes"))
    store.redis.delete(store.key(SLUG, "claim", "t1"))


def test_the_refusal_a_hive_seat_reads_leaves_the_tick_bookkeeping_to_the_tick(monkeypatch):
    from scripts.swarm import stage_cover

    store = swarm()
    held(store)
    lanes, covers, retired = (
        store.key(SLUG, "dispatcher-quota-lanes"),
        store.key(SLUG, stage_cover.KEY),
        store.key(SLUG, "master-retired-tasks"),
    )
    opened = {**doc(), "tasks": [{"id": "t7", "state": "open"}]}
    stage_cover.cover(store, SLUG, opened, stage_cover.Request("review", "tasks/t7", "owned", NAME), NOW)
    store.redis.set(lanes, json.dumps({"eng": 2}))
    store.redis.set(retired, json.dumps(["t1"]))
    closed = {**doc(), "tasks": [{"id": "t7", "state": "done"}]}
    with monkeypatch.context() as member:
        hive_member(member, store)
        assert (
            dispatch_seat.refusal(SLUG, store.config(SLUG), store, closed, NOW)
            .splitlines()[1]
            .startswith("- The bottleneck report named the same share 3 ticks running")
        )
        assert store.redis.get(lanes) == json.dumps({"eng": 2})
        assert list(store.redis.hgetall(covers)) == ["review"]
        assert store.redis.get(retired) == json.dumps(["t1"])
    assert run(store, FakeRuntime(), closed) == [f"spawned dispatcher {NAME} for 1 trigger"]
    assert store.redis.get(lanes) is None
    assert store.redis.hgetall(covers) == {}


def test_the_refusal_a_hive_seat_reads_records_no_quota_lanes_and_the_tick_records_only_a_deficit(monkeypatch):
    store = swarm()
    lanes = store.key(SLUG, "dispatcher-quota-lanes")
    held(store, "quota")
    quota_caps(store)
    hive_member(monkeypatch, store)
    assert "bottleneck" in dispatch_seat.refusal(SLUG, store.config(SLUG), store, doc(), NOW)
    assert store.redis.get(lanes) is None
    monkeypatch.undo()
    quota_caps(store, eng=2)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    assert store.redis.get(lanes) is None
    quota_caps(store)
    assert dispatch_seat.uncovered(store, SLUG, NOW)
    assert store.redis.get(lanes) == json.dumps({"eng": 0})


def test_done_from_a_hive_dispatcher_seat_writes_only_keys_the_hive_member_may_write(monkeypatch, capsys):
    from argparse import Namespace

    from scripts.hive import registry
    from scripts.swarm import cli

    store, runtime = swarm(), FakeRuntime()
    run(store, runtime, doc(priority()))
    [seat] = seats(store)

    class Ledger:
        def state(self, slug):
            assert slug == SLUG
            return doc()

    monkeypatch.setattr(cli, "LedgerClient", Ledger)
    hive_member(monkeypatch, store)
    assert not store.redis.exists(f"{registry.key('m1')}:inbox:open-indexed")
    cli.cmd_done(store, Namespace(slug=SLUG, name=seat.name))
    assert [a.state for a in seats(store)] == ["finished"]
    assert store.redis.sismember(f"{registry.key('m1')}:inbox:open-indexed", f"dispatcher@{SLUG}")
    assert json.loads(capsys.readouterr().out) == {
        "seat": seat.name,
        "state": "finished",
        "next": "stop now; the swarm closes this session",
    }


class OneFreeSlot(FakeRuntime):
    def spawn(self, config: SwarmConfig, lane: str, name: str, task: dict) -> tick_module.Placed:
        if lane != tick_module.MASTER and self.spawned:
            raise tick_module.SpawnError(
                "no hive has room, and the local machine runs 4 of its 4 agents", "unavailable"
            )
        return super().spawn(config, lane, name, task)


def test_a_pending_dispatcher_takes_the_next_free_slot_ahead_of_a_waiting_lane_task() -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0))
    store.update(SLUG, state="running", autonomy="full")
    runtime = OneFreeSlot()
    tick(SLUG, store, PriorityLedger([{"id": "t1"}]), runtime, NOW)
    assert [(lane, task) for lane, _, task in runtime.spawned] == [(dispatch_seat.LANE, dispatch_seat.SEAT)]
    assert len(seats(store)) == 1
