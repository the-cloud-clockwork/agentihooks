"""The step starvation tick step records each step's last completed run and alarms once a step misses three windows."""

import hashlib
import json
import time
from collections.abc import Callable
from importlib import import_module
from typing import Any, cast

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import cli, ledger_probe, timing
from scripts.swarm.health import step_starvation
from scripts.swarm.store import RedisStore
from scripts.tick import engine, pool, registry
from scripts.tick.deadline import Deadline
from scripts.tick.sites import _GraphView
from scripts.tick.step import Context

pytestmark = pytest.mark.unit

SLUG = "sw"
MASTER = "master@sw"
START = 1_794_000_000_000
MINUTE = 60_000
WAITS = "waits end"
WINDOWS = {WAITS: 60.0, "spawn": 60.0}


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


def journal(store: RedisStore, at: int, step: str, outcome: str, **flags: bool) -> None:
    row = {"step": step, "outcome": outcome, "abandoned": False, "rested": False, **flags}
    store.redis.xadd(store.key(SLUG, "tick:records"), {"record": json.dumps(row)}, id=f"{at}-0")


def items(store: RedisStore) -> list[Any]:
    return [item for item in InboxStore(store.redis).inbox(MASTER) if item.sender == "swarm"]


def replay(store: RedisStore, passes: int) -> list[list[str]]:
    """Replay ``passes`` passes where waits end is abandoned at its budget every pass and spawn completes."""
    lines = [step_starvation.step(store, SLUG, START, WINDOWS)]
    for index in range(1, passes + 1):
        at = START + index * MINUTE
        journal(store, at, WAITS, engine.LATE, abandoned=True)
        journal(store, at + 1, "spawn", engine.OK)
        lines.append(step_starvation.step(store, SLUG, at + 1_000, WINDOWS))
    return lines


@pytest.mark.feature("tick-step-starvation")
def test_step_starvation() -> None:
    """The step starvation step registers in group closing on the closing lane with its feature and ports."""
    import_module("scripts.tick.steps.report")
    found = {step.name: step for step in registry.steps()}["step starvation"]
    assert (found.group, found.lane, found.feature, found.effects) == (
        "closing",
        "closing",
        "tick-step-starvation",
        frozenset({"inbox"}),
    )


@pytest.mark.feature("tick-step-starvation")
def test_a_pass_history_where_waits_end_never_completes_alarms_the_master_once(store: RedisStore) -> None:
    """Replayed passes where waits end is abandoned every pass alarm the master once, after three windows."""
    lines = replay(store, 6)
    assert lines[:4] == [[], [], [], []]
    assert lines[4] == [f"step starvation: alarmed {MASTER}: Tick step waits end has not completed for 3 minutes"]
    assert lines[5:] == [[], []]
    [item] = items(store)
    assert item.text.startswith("URGENT: Tick step waits end has not completed for 3 minutes on swarm sw.")
    assert "Last completed run: never since the watch began" in item.text


@pytest.mark.feature("tick-step-starvation")
def test_swarm_status_lists_the_starved_step_with_its_last_completion_and_passes_since(store: RedisStore) -> None:
    """The health finding names the starved step, its last completion and the passes since, and only that step."""
    journal(store, START - MINUTE, WAITS, engine.OK)
    step_starvation.step(store, SLUG, START - MINUTE - 1, WINDOWS)
    replay(store, 4)
    [found] = step_starvation.findings(store, SLUG, START + 4 * MINUTE + 1_000)
    assert found.id == "step-starvation/waits-end"
    assert found.summary == "Tick step waits end has not completed for 5 minutes"
    assert found.evidence == (
        "Last completed run: 06 November 21:19 UTC",
        "4 passes since ran it without a completed run, the first at 06 November 21:21 UTC",
        "Window 60s from budgets.FLOORS; three windows is 180s",
    )
    assert (found.threshold, found.measure) == ("three windows", 4)


@pytest.mark.feature("tick-step-starvation")
def test_a_step_one_millisecond_short_of_three_windows_is_not_starved(store: RedisStore) -> None:
    """A step whose first miss is one millisecond short of three windows raises no finding and no item."""
    replay(store, 3)
    at = START + MINUTE + 3 * MINUTE - 1
    assert step_starvation.step(store, SLUG, at, WINDOWS) == []
    assert step_starvation.findings(store, SLUG, at) == []
    [found] = step_starvation.findings(store, SLUG, at + 1)
    assert found.measure == 3
    assert found.summary == "Tick step waits end has not completed for 3 minutes"


@pytest.mark.feature("tick-step-starvation")
def test_a_pass_reads_only_the_records_journaled_since_the_last_one(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(300):
        journal(store, START - MINUTE + number, "spawn", engine.OK)
    replay(store, 2)
    returned: list[int] = []
    xrevrange = store.redis.xrevrange

    def counted(*args: Any, **kwargs: Any) -> Any:
        found = xrevrange(*args, **kwargs)
        returned.append(len(found))
        return found

    monkeypatch.setattr(store.redis, "xrevrange", counted)
    at = START + 3 * MINUTE
    journal(store, at, WAITS, engine.OK)
    state = step_starvation.observe(store, SLUG, at + 1, WINDOWS)
    assert returned == [1] and state["cursor"] == f"{at}-0" and state["steps"][WAITS] == {"done": at}
    assert step_starvation.observe(store, SLUG, at + 2, WINDOWS)["cursor"] == f"{at}-0" and returned == [1, 0]


@pytest.mark.feature("tick-step-starvation")
def test_a_completed_run_clears_the_starvation_and_rested_rows_never_start_it(store: RedisStore) -> None:
    """A late run that still ended clears the step; rested rows never count as misses."""
    replay(store, 5)
    at = START + 6 * MINUTE
    journal(store, at, WAITS, engine.LATE)
    for index in range(1, 6):
        journal(store, at + index * MINUTE, "spawn", "skipped", rested=True)
    assert step_starvation.step(store, SLUG, at + 10 * MINUTE, WINDOWS) == []
    assert step_starvation.findings(store, SLUG, at + 10 * MINUTE) == []
    assert step_starvation.read(store, SLUG)["steps"] == {
        WAITS: {"done": at},
        "spawn": {"done": START + 5 * MINUTE + 1},
    }


@pytest.mark.feature("tick-step-starvation")
def test_failed_held_cut_and_dropped_runs_are_misses(store: RedisStore) -> None:
    """Every row that ran without completing counts one miss from the first."""
    step_starvation.step(store, SLUG, START, WINDOWS)
    for index, outcome in enumerate((engine.FAILED, engine.HELD, "cut", "skipped"), start=1):
        journal(store, START + index * MINUTE, WAITS, outcome)
    lines = step_starvation.step(store, SLUG, START + 5 * MINUTE, WINDOWS)
    assert step_starvation.read(store, SLUG)["steps"][WAITS] == {"missed": START + MINUTE, "misses": 4}
    assert len(lines) == 1


@pytest.mark.feature("tick-step-starvation")
def test_the_registered_step_records_runs_and_alarms_with_each_step_window(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registered step reads the pass records with each registered step's window and alarms the master."""
    import_module("scripts.tick.steps.report")
    monkeypatch.setattr(cli, "now_ms", lambda: START + 5 * MINUTE)
    store.redis.set(
        store.key(SLUG, step_starvation.KEY), json.dumps({"cursor": f"{START}-0", "steps": {}, "windows": {}})
    )
    for index in range(1, 5):
        journal(store, START + index * MINUTE, WAITS, engine.LATE, abandoned=True)
    found = next(step for step in registry.steps() if step.name == "step starvation")
    state = {"store": store, "slug": SLUG, "box": {}}
    with pool.running(critical_s=1.0, slow_s=1.0):
        records = engine.run_graph((found,), Context(_GraphView(state, {}), Deadline.after(5.0)))
    assert records[0].outcome == engine.OK
    saved = step_starvation.read(store, SLUG)
    assert saved["windows"][WAITS] == 60.0
    assert saved["windows"]["doc report"] == 600.0
    assert len(items(store)) == 1


@pytest.mark.feature("tick-step-starvation")
def test_a_configured_cadence_floors_every_windows_lane_not_only_the_slow_one(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cadence above a critical step's floor raises its window too; a slow step's window is unaffected."""
    import_module("scripts.tick.steps.report")
    monkeypatch.setenv(engine.CADENCE_ENV, "2")
    monkeypatch.setattr(cli, "now_ms", lambda: START + 5 * MINUTE)
    store.redis.set(
        store.key(SLUG, step_starvation.KEY), json.dumps({"cursor": f"{START}-0", "steps": {}, "windows": {}})
    )
    for index in range(1, 5):
        journal(store, START + index * MINUTE, WAITS, engine.LATE, abandoned=True)
    found = next(step for step in registry.steps() if step.name == "step starvation")
    state = {"store": store, "slug": SLUG, "box": {}}
    with pool.running(critical_s=1.0, slow_s=1.0):
        engine.run_graph((found,), Context(_GraphView(state, {}), Deadline.after(5.0)))
    saved = step_starvation.read(store, SLUG)
    assert saved["windows"][WAITS] == 120.0
    assert saved["windows"]["doc report"] == 600.0


@pytest.mark.feature("tick-step-starvation")
def test_a_second_pass_over_35_starved_steps_sends_nothing_in_three_store_requests(store: RedisStore) -> None:
    """Once 35 starved steps are alarmed, the next pass reads its state and the records, saves its state and sends nothing."""
    names = [f"step {number}" for number in range(35)]
    windows = dict.fromkeys(names, 60.0)
    step_starvation.step(store, SLUG, START, windows)
    for index in range(1, 5):
        for number, name in enumerate(names):
            journal(store, START + index * MINUTE + number, name, engine.LATE, abandoned=True)
    assert len(step_starvation.step(store, SLUG, START + 4 * MINUTE + 1_000, windows)) == 35
    commands: list[str] = []
    store.redis.server.on_command = lambda *command: commands.append(command[0])
    assert step_starvation.step(store, SLUG, START + 4 * MINUTE + 2_000, windows) == []
    assert commands == ["GET", "XREVRANGE", "SET"]
    assert len(items(store)) == 35


@pytest.mark.feature("tick-step-starvation")
def test_a_step_that_completes_and_starves_again_is_alarmed_again(store: RedisStore) -> None:
    """A completion clears the step's alarm mark, so its next starvation alarms the master once more."""
    replay(store, 4)
    assert step_starvation.read(store, SLUG)["alarmed"] == {WAITS: START + MINUTE}
    at = START + 5 * MINUTE
    journal(store, at, WAITS, engine.OK)
    assert step_starvation.step(store, SLUG, at + 1, WINDOWS) == []
    assert "alarmed" not in step_starvation.read(store, SLUG)
    lines: list[list[str]] = []
    for index in range(1, 5):
        journal(store, at + index * MINUTE, WAITS, engine.LATE, abandoned=True)
        lines.append(step_starvation.step(store, SLUG, at + index * MINUTE + 1_000, WINDOWS))
    assert lines[:3] == [[], [], []]
    assert lines[3] == [f"step starvation: alarmed {MASTER}: Tick step waits end has not completed for 4 minutes"]
    assert step_starvation.step(store, SLUG, at + 4 * MINUTE + 2_000, WINDOWS) == []
    assert len(items(store)) == 2


@pytest.mark.feature("tick-step-starvation")
def test_a_failed_send_is_tried_again_and_the_steps_sent_before_it_stay_alarmed(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send that fails leaves its step unmarked for the next pass; a step alarmed before it in the pass is kept."""
    real_send = InboxStore.send
    failures = [ConnectionError("store down")]

    def flaky(self: InboxStore, sender: str, address: str, text: str, **kwargs: Any) -> Any:
        if WAITS in str(kwargs.get("ref")) and failures:
            raise failures.pop()
        return real_send(self, sender, address, text, **kwargs)

    monkeypatch.setattr(InboxStore, "send", flaky)
    step_starvation.step(store, SLUG, START, WINDOWS)
    for index in range(1, 5):
        at = START + index * MINUTE
        journal(store, at, WAITS, engine.LATE, abandoned=True)
        journal(store, at + 1, "spawn", engine.LATE, abandoned=True)
        if index < 4:
            step_starvation.step(store, SLUG, at + 1_000, WINDOWS)
    with pytest.raises(ConnectionError):
        step_starvation.step(store, SLUG, START + 4 * MINUTE + 1_000, WINDOWS)
    assert step_starvation.read(store, SLUG)["alarmed"] == {"spawn": START + MINUTE + 1}
    assert step_starvation.step(store, SLUG, START + 4 * MINUTE + 2_000, WINDOWS) == [
        f"step starvation: alarmed {MASTER}: Tick step waits end has not completed for 3 minutes"
    ]
    assert sorted(item.ref for item in items(store)) == [
        f"step-starvation:{SLUG}:spawn:{START + MINUTE + 1}",
        f"step-starvation:{SLUG}:{WAITS}:{START + MINUTE}",
    ]


def counted_reads(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []
    real = store.redis.get

    def get(key: str) -> Any:
        reads.append(key)
        return real(key)

    monkeypatch.setattr(store.redis, "get", get)
    monkeypatch.setattr(step_starvation, "_PASS_READS", {})
    return reads


@pytest.mark.feature("tick-step-starvation")
def test_swarm_status_reads_the_starvation_state_once_per_tick_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every findings call of one tick pass shares one read; a new pass reads again; outside a pass every call reads."""
    replay(store, 4)
    reads = counted_reads(store, monkeypatch)
    at = START + 4 * MINUTE + 1_000
    token = timing.PASS.set({"pass_id": "p1", "start_ms": START})
    try:
        first = step_starvation.findings(store, SLUG, at)
        assert step_starvation.findings(store, SLUG, at) == first and len(first) == 1
        assert len(reads) == 1
    finally:
        timing.PASS.reset(token)
    token = timing.PASS.set({"pass_id": "p2", "start_ms": START})
    try:
        step_starvation.findings(store, SLUG, at)
        assert len(reads) == 2
        assert [key[0] for key in step_starvation._PASS_READS] == ["p2"]
    finally:
        timing.PASS.reset(token)
    step_starvation.findings(store, SLUG, at)
    step_starvation.findings(store, SLUG, at)
    assert len(reads) == 4


@pytest.mark.feature("tick-step-starvation")
def test_inside_one_reap_the_ledger_probe_alert_is_read_once_per_swarm(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inside read_once every holding call after the first answers from it; outside it each call reads the alert."""
    store.redis.set(ledger_probe._key(store, SLUG), json.dumps({"alert": True}))
    reads = counted_reads(store, monkeypatch)
    with ledger_probe.read_once():
        assert [ledger_probe.holding(store, SLUG) for _ in range(5)] == [True] * 5
        assert ledger_probe.holding(store, "other") is False
    assert len(reads) == 2
    store.redis.set(ledger_probe._key(store, SLUG), json.dumps({}))
    assert ledger_probe.holding(store, SLUG) is False
    assert ledger_probe.holding(store, SLUG) is False
    assert len(reads) == 4


@pytest.mark.feature("tick-step-starvation")
def test_finding_times_read_in_utc_whatever_the_host_zone(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host in another time zone still names the last completion and first miss in UTC."""
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        journal(store, START - MINUTE, WAITS, engine.OK)
        step_starvation.step(store, SLUG, START - MINUTE - 1, WINDOWS)
        replay(store, 4)
        [found] = step_starvation.findings(store, SLUG, START + 4 * MINUTE + 1_000)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    assert found.evidence[:2] == (
        "Last completed run: 06 November 21:19 UTC",
        "4 passes since ran it without a completed run, the first at 06 November 21:21 UTC",
    )


@pytest.mark.feature("tick-step-starvation")
def test_one_tick_pass_keeps_the_read_of_every_swarm_it_asked(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reads for two swarms in one pass are both kept; asking either again reads nothing."""
    replay(store, 4)
    reads = counted_reads(store, monkeypatch)
    at = START + 4 * MINUTE + 1_000
    token = timing.PASS.set({"pass_id": "p1", "start_ms": START})
    try:
        assert len(step_starvation.findings(store, SLUG, at)) == 1
        assert step_starvation.findings(store, "other", at) == []
        assert len(step_starvation.findings(store, SLUG, at)) == 1
        assert step_starvation.findings(store, "other", at) == []
    finally:
        timing.PASS.reset(token)
    assert len(reads) == 2
    assert sorted(step_starvation._PASS_READS) == [("p1", "other"), ("p1", SLUG)]


@pytest.mark.feature("tick-step-starvation")
def test_a_swarm_with_nothing_saved_has_no_starvation(store: RedisStore) -> None:
    """With no saved state there is no window and no starved step, and no finding."""
    assert step_starvation.starved({}, START) == []
    assert step_starvation.starved({"steps": {WAITS: {"missed": START, "misses": 9}}}, START + 60 * MINUTE) == []
    assert step_starvation.findings(store, SLUG, START) == []


@pytest.mark.feature("tick-step-starvation")
def test_swarm_status_findings_list_the_starved_step_at_the_status_clock(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Swarm status lists a starved step's finding, measured against its own clock."""
    from scripts.swarm import status
    from scripts.swarm.store import SwarmConfig

    config = SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, autonomy="full")
    store.create(config)
    store.redis.set(store.key(SLUG, "merge-stall"), json.dumps({"tried": START, "queue": 0}))
    replay(store, 4)
    monkeypatch.setattr(status, "now_ms", lambda: START + 6 * MINUTE)
    rows = [row for row in status.findings(store, SLUG, config, [], []) if row["kind"] == "step starvation"]
    assert [(row["subject"], row["summary"]) for row in rows] == [
        ("waits-end", "Tick step waits end has not completed for 5 minutes")
    ]


@pytest.mark.feature("tick-step-starvation")
def test_the_alarm_item_carries_its_id_ref_and_every_evidence_line(store: RedisStore) -> None:
    """The master's item is keyed by the step and its first miss, names its ref and joins every evidence line."""
    replay(store, 4)
    [item] = items(store)
    digest = hashlib.sha256(f"step-starvation:{SLUG}:{WAITS}:{START + MINUTE}".encode()).hexdigest()[:12]
    assert (item.id, item.ref) == (digest, f"step-starvation:{SLUG}:{WAITS}:{START + MINUTE}")
    assert item.text == (
        "URGENT: Tick step waits end has not completed for 3 minutes on swarm sw. Evidence: "
        "Last completed run: never since the watch began; "
        "4 passes since ran it without a completed run, the first at 06 November 21:21 UTC; "
        "Window 60s from budgets.FLOORS; three windows is 180s."
    )


@pytest.mark.feature("tick-step-starvation")
def test_a_step_already_alarmed_never_hides_the_next_starved_step(store: RedisStore) -> None:
    """A starved step alarmed earlier is passed over and a step that starves later still alarms the master."""
    step_starvation.step(store, SLUG, START, WINDOWS)
    for index in range(1, 9):
        at = START + index * MINUTE
        journal(store, at, "spawn", engine.LATE, abandoned=True)
        journal(store, at + 1, WAITS, engine.OK if index < 5 else engine.FAILED)
        step_starvation.step(store, SLUG, at + 1_000, WINDOWS)
    assert sorted(item.ref for item in items(store)) == [
        f"step-starvation:{SLUG}:spawn:{START + MINUTE}",
        f"step-starvation:{SLUG}:{WAITS}:{START + 5 * MINUTE + 1}",
    ]


@pytest.mark.feature("inbox-notices-pass-the-seen-claim")
def test_each_starvation_of_a_step_passes_the_seen_claim(store: RedisStore) -> None:
    """A step that starves, completes and starves again alarms the master twice, each alarm passing the seen claim."""
    from scripts.inbox import seen

    inbox = InboxStore(store.redis)
    replay(store, 4)
    (first,) = seen.claim(inbox, MASTER)
    at = START + 5 * MINUTE
    journal(store, at, WAITS, engine.OK)
    for index in range(1, 5):
        journal(store, at + index * MINUTE, WAITS, engine.LATE, abandoned=True)
    assert step_starvation.step(store, SLUG, at + 4 * MINUTE + 1_000, WINDOWS) == [
        f"step starvation: alarmed {MASTER}: Tick step waits end has not completed for 4 minutes"
    ]
    (second,) = seen.claim(inbox, MASTER)
    assert second.id != first.id
    assert second.text.startswith("URGENT: Tick step waits end has not completed for 4 minutes on swarm sw.")


@pytest.mark.feature("tick-step-starvation")
def test_reading_again_with_no_new_records_counts_nothing_twice(store: RedisStore) -> None:
    """The record at the cursor was already counted; a read with nothing newer leaves every step as it was."""
    step_starvation.step(store, SLUG, START, WINDOWS)
    journal(store, START + MINUTE, WAITS, engine.FAILED)
    step_starvation.step(store, SLUG, START + MINUTE + 1_000, WINDOWS)
    step_starvation.step(store, SLUG, START + MINUTE + 2_000, WINDOWS)
    saved = step_starvation.read(store, SLUG)
    assert (saved["cursor"], saved["steps"]) == (
        f"{START + MINUTE}-0",
        {WAITS: {"missed": START + MINUTE, "misses": 1}},
    )


@pytest.mark.feature("tick-step-starvation")
def test_one_read_takes_only_the_newest_records_up_to_its_limit(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past the read limit the oldest unread records are skipped and the newest are counted."""
    monkeypatch.setattr(step_starvation, "READ_LIMIT", 3)
    step_starvation.step(store, SLUG, START, WINDOWS)
    for index in range(1, 6):
        journal(store, START + index * MINUTE, WAITS, engine.FAILED)
    step_starvation.step(store, SLUG, START + 6 * MINUTE, WINDOWS)
    assert step_starvation.read(store, SLUG)["steps"][WAITS] == {"missed": START + 3 * MINUTE, "misses": 3}


@pytest.mark.feature("tick-step-starvation")
def test_a_stream_entry_id_reads_as_its_millisecond_and_sequence() -> None:
    """An entry id gives its millisecond and sequence; anything else is refused by name."""
    assert step_starvation._position("1794000000000-7") == (1_794_000_000_000, 7)
    with pytest.raises(ValueError, match="^not a stream entry id: 1794000000000$"):
        step_starvation._position("1794000000000")


EXITS = "exits sweep"
STORED_RUNS = [
    ("db66970fd29b4981827ca0b3dd938928", "ok", 1_798_434_302_215, 1_798_434_297_778, 1_798_434_312_080),
    ("71375e4150ad4026a479e750b9132237", "cut", 1_798_434_437_708, 1_798_434_457_056, 1_798_434_463_980),
    ("8ab066a7e53e48589e39f5baf9601591", "cut", 1_798_434_585_120, 1_798_434_594_780, 1_798_434_603_590),
    ("32cd8ced3cfd42d5872a423a5604cbb0", "cut", 1_798_434_699_537, 1_798_434_705_121, 1_798_434_711_370),
    ("2b546aee67d14d2aa6be57827801b5a0", "cut", 1_798_434_820_195, 1_798_434_833_741, 1_798_434_834_440),
]


def ran(store: RedisStore, at: int, step: str, run: str, outcome: str, **fields: Any) -> None:
    """Store the timed row of the run of ``step`` in pass ``run``, which ended at ``at`` with ``outcome``."""
    row = {"step": step, "pass_id": run, "outcome": outcome, "budget_s": 134.0, "wall_s": 60.0, **fields}
    store.redis.xadd(store.key(SLUG, "tick:steps"), {"record": json.dumps(row)}, id=f"{at}-0")


def cut(store: RedisStore, at: int, step: str, run: str) -> None:
    row = {"step": step, "pass_id": run, "outcome": engine.CUT, "abandoned": False, "rested": False, "cut": True}
    store.redis.xadd(store.key(SLUG, "tick:records"), {"record": json.dumps(row)}, id=f"{at}-0")


@pytest.fixture
def registered(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> Callable[[int], list[str]]:
    """Run the registered step starvation step at a given time, at the two minute cadence of the controller."""
    import_module("scripts.tick.steps.report")
    monkeypatch.setenv(engine.CADENCE_ENV, "2")
    found = next(step for step in registry.steps() if step.name == "step starvation")

    def run(at: int) -> list[str]:
        monkeypatch.setattr(cli, "now_ms", lambda: at)
        state = {"store": store, "slug": SLUG, "box": {}}
        return cast(list[str], found.run(Context(_GraphView(state, {}), Deadline.after(5.0))).writes[0].value)

    return run


def cut_passes(
    store: RedisStore, registered: Callable[[int], list[str]], step: str, ended: str = "", passes: int = 5
) -> list[list[str]]:
    """Cut ``step`` in each of ``passes`` passes two minutes apart, its run ending 30 s later with outcome ``ended``
    when given, and read each pass ten seconds after the cut row."""
    lines = [registered(START)]
    for index in range(1, passes + 1):
        at = START + index * 2 * MINUTE
        cut(store, at, step, f"p{index}")
        lines.append(registered(at + 10_000))
        if ended:
            ran(store, at + 30_000, step, f"p{index}", ended)
    return lines


@pytest.mark.feature("tick-step-starvation")
def test_the_stored_passes_whose_cut_runs_all_ended_with_success_raise_no_alarm(
    store: RedisStore, registered: Callable[[int], list[str]]
) -> None:
    """The exits sweep of 28 December 2026, 05:04 to 05:14 UTC, was cut at its lane end in four passes and ended with
    success in each. A stored run names its pass, its row's outcome, when that row and the run's own timed row were
    stored, and when the step starvation step read."""
    registered(STORED_RUNS[0][2] - 60_000)
    for run, outcome, row_at, ended_at, read_at in STORED_RUNS:
        row = {"step": EXITS, "pass_id": run, "outcome": outcome, "abandoned": False, "rested": False}
        store.redis.xadd(store.key(SLUG, "tick:records"), {"record": json.dumps(row)}, id=f"{row_at}-0")
        ran(store, ended_at, EXITS, run, "success")
        assert registered(read_at) == []
        assert step_starvation.read(store, SLUG)["steps"][EXITS] == {"done": row_at if outcome == "ok" else ended_at}
    assert items(store) == []
    assert step_starvation.findings(store, SLUG, STORED_RUNS[-1][4]) == []


@pytest.mark.feature("tick-step-starvation")
def test_a_cut_run_that_ends_after_the_read_of_its_pass_counts_at_the_next_read(
    store: RedisStore, registered: Callable[[int], list[str]]
) -> None:
    """Every run ends 20 s after its pass read the records, so each miss lasts until the next pass."""
    assert cut_passes(store, registered, EXITS, "success") == [[]] * 6
    last = START + 10 * MINUTE
    assert step_starvation.read(store, SLUG)["steps"][EXITS] == {
        "done": last - 2 * MINUTE + 30_000,
        "missed": last,
        "misses": 1,
    }
    assert registered(last + 2 * MINUTE) == []
    assert step_starvation.read(store, SLUG)["steps"][EXITS] == {"done": last + 30_000}


@pytest.mark.feature("tick-step-starvation")
def test_a_cut_run_that_outlives_the_next_pass_clears_the_held_miss_of_that_pass(
    store: RedisStore, registered: Callable[[int], list[str]]
) -> None:
    """The pass after the cut is held because the run still works; the run ends later than both rows."""
    registered(START)
    cut(store, START + MINUTE, EXITS, "p1")
    registered(START + MINUTE + 10_000)
    journal(store, START + 3 * MINUTE, EXITS, engine.HELD)
    registered(START + 3 * MINUTE + 10_000)
    assert step_starvation.read(store, SLUG)["steps"][EXITS] == {"missed": START + MINUTE, "misses": 2}
    journal(store, START + 5 * MINUTE, EXITS, engine.HELD)
    ran(store, START + 5 * MINUTE + 1_000, EXITS, "p1", "success")
    registered(START + 5 * MINUTE + 10_000)
    assert step_starvation.read(store, SLUG)["steps"][EXITS] == {"done": START + 5 * MINUTE + 1_000}


@pytest.mark.feature("tick-step-starvation")
def test_a_slow_cut_run_that_ended_before_the_last_read_counts_once_its_row_arrives(
    store: RedisStore, registered: Callable[[int], list[str]]
) -> None:
    """A slow lane row is stored after the closing read of its pass, later than the end of its run."""
    registered(START)
    journal(store, START + MINUTE, "spawn", engine.OK)
    registered(START + MINUTE + 1_000)
    ran(store, START + 2 * MINUTE, "pane evidence", "p1", "success")
    journal(store, START + 3 * MINUTE, "spawn", engine.OK)
    registered(START + 3 * MINUTE + 1_000)
    cut(store, START + 4 * MINUTE, "pane evidence", "p1")
    registered(START + 5 * MINUTE)
    assert step_starvation.read(store, SLUG)["steps"]["pane evidence"] == {"done": START + 2 * MINUTE}


@pytest.mark.feature("tick-step-starvation")
@pytest.mark.parametrize("ended", ["", "abandoned", "error"])
def test_cut_runs_that_never_complete_alarm_the_master_once(
    store: RedisStore, registered: Callable[[int], list[str]], ended: str
) -> None:
    """A step cut every pass whose runs hang, overrun their budget or raise alarms once after three windows."""
    lines = cut_passes(store, registered, EXITS, ended)
    assert lines[:4] == [[]] * 4
    assert lines[4:] == [
        [f"step starvation: alarmed {MASTER}: Tick step {EXITS} has not completed for 6 minutes"],
        [],
    ]
    assert len(items(store)) == 1


@pytest.mark.feature("tick-step-starvation")
@pytest.mark.parametrize("step", ["size pass", "ledger state"])
def test_a_cut_step_that_hands_its_writes_to_the_pass_alarms_though_its_runs_end(
    store: RedisStore, registered: Callable[[int], list[str]], step: str
) -> None:
    """The size pass loses its task writes when it is cut and the ledger state reads the tasks for its own pass, so a
    run of either that ends after its lane completed nothing."""
    lines = cut_passes(store, registered, step, "success")
    assert [len(found) for found in lines] == [0, 0, 0, 0, 1, 0]
    assert len(items(store)) == 1


@pytest.mark.feature("tick-step-starvation")
def test_a_success_of_another_pass_another_step_or_a_call_inside_the_run_completes_no_cut_run(
    store: RedisStore, registered: Callable[[int], list[str]]
) -> None:
    """Only the timed row of the cut run itself counts."""
    registered(START)
    cut(store, START + MINUTE, EXITS, "p1")
    ran(store, START + MINUTE + 1, EXITS, "p0", "success")
    ran(store, START + MINUTE + 2, "verify", "p1", "success")
    row = {"step": EXITS, "pass_id": "p1", "outcome": "success"}
    store.redis.xadd(store.key(SLUG, "tick:steps"), {"record": json.dumps(row)}, id=f"{START + MINUTE + 3}-0")
    registered(START + MINUTE + 10_000)
    assert step_starvation.read(store, SLUG)["steps"][EXITS] == {"missed": START + MINUTE, "misses": 1}


@pytest.mark.feature("tick-step-starvation")
def test_the_timed_rows_are_read_only_while_a_cut_run_is_open(
    store: RedisStore, registered: Callable[[int], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass with no cut run reads the pass records alone; an open cut run is looked up until it completed."""
    streams: list[str] = []
    xrevrange = store.redis.xrevrange

    def noted(name: str, *args: Any, **kwargs: Any) -> Any:
        streams.append(str(name).rpartition("tick:")[2])
        return xrevrange(name, *args, **kwargs)

    monkeypatch.setattr(store.redis, "xrevrange", noted)
    registered(START)
    journal(store, START + MINUTE, EXITS, engine.OK)
    registered(START + MINUTE + 1)
    assert streams == ["records", "records"]
    cut(store, START + 2 * MINUTE, EXITS, "p2")
    registered(START + 2 * MINUTE + 1)
    ran(store, START + 3 * MINUTE, EXITS, "p2", "success")
    registered(START + 3 * MINUTE + 1)
    assert streams[2:] == ["records", "steps", "records", "steps"]
    registered(START + 4 * MINUTE)
    assert streams[6:] == ["records"]
