"""The hive beat removes the files of the counting gates nobody reads again and keeps the budget of every open task."""

import os
import time
import urllib.error
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import gate_files_leave
from scripts.gates import spent_files
from scripts.gates.budget import Budget
from scripts.hive.orders import Consumer
from scripts.swarm import ledger_client
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit
SLUG, HIVE = "demo", "hive-a"
MINUTE, HOUR, DAY = 60, 3600, 86400


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """A hive whose ledger answers the states in ``states``; ``asked`` holds the ids of each ledger read."""
    store: Any = RedisStore(StoreDouble(StoreServer()))
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    found = SimpleNamespace(states={}, asked=[], gates=tmp_path / ".agentihooks" / "swarm" / SLUG / "gates")

    def tasks_where(self: object, slug: str, ids: list[str], fields: tuple[str, ...]) -> list[dict[str, Any]]:
        found.asked.append(ids)
        return [{"id": name, "state": found.states[name]} for name in ids if name in found.states]

    monkeypatch.setattr(ledger_client.LedgerClient, "tasks_where", tasks_where)
    found.beat = lambda: Consumer(store.redis, HIVE, Mock()).sync_workspaces(45)
    return found


def spent(gate: str, subject: str, age_s: float, counter: str = "launches", call: str = "") -> Budget:
    """One spend made ``age_s`` ago."""
    budget = Budget(SLUG, gate)
    budget.spend(subject, counter, 8, call)
    then = time.time() - age_s
    count = budget.path(subject, counter)
    for path in [count, count.parent, *([budget.call_path(call)] if call else [])]:
        os.utime(path, (then, then))
    return budget


@pytest.mark.parametrize(("gate", "counter"), [("reruns", "reruns"), ("subagents", "launches")])
@pytest.mark.feature("gate-count-files-leave")
def test_the_file_of_an_ended_call_leaves_and_its_count_stays(rig: SimpleNamespace, gate: str, counter: str) -> None:
    budget = spent(gate, "t1", 2 * HOUR, counter, "ended")
    rig.beat()
    assert not budget.call_path("ended").exists()
    assert budget.spent("t1", counter) == 1


@pytest.mark.feature("gate-count-files-leave")
def test_a_call_that_may_still_be_refused_gives_its_spend_back_after_a_beat(rig: SimpleNamespace) -> None:
    budget = spent("subagents", "t1", MINUTE, call="running")
    rig.beat()
    budget.refund("running")
    assert budget.spent("t1", "launches") == 0


@pytest.mark.feature("gate-count-files-leave")
def test_the_counts_of_a_done_task_leave(rig: SimpleNamespace) -> None:
    budget = spent("subagents", "t1", 3 * DAY)
    spent("subagents", "t1", 3 * DAY, "reviews")
    rig.states = {"t1": "done"}
    rig.beat()
    assert not budget.path("t1", "launches").parent.exists()


@pytest.mark.parametrize("state", ["open", "claimed", "blocked", "pr", None])
@pytest.mark.feature("gate-count-files-leave")
def test_a_task_that_is_not_done_keeps_its_count_however_old(rig: SimpleNamespace, state: str | None) -> None:
    budget = spent("subagents", "t1", 90 * DAY)
    rig.states = {"t1": state} if state else {}
    rig.beat()
    assert rig.asked == [["t1"]]
    assert budget.spent("t1", "launches") == 1


@pytest.mark.feature("gate-count-files-leave")
def test_a_done_task_that_spent_lately_keeps_its_count_for_a_reopen(rig: SimpleNamespace) -> None:
    budget = spent("subagents", "t1", 3 * DAY)
    spent("subagents", "t1", DAY, "reviews")
    rig.states = {"t1": "done"}
    rig.beat()
    assert budget.spent("t1", "launches") == 1


@pytest.mark.feature("gate-count-files-leave")
def test_a_name_that_may_stand_for_another_task_keeps_its_count(rig: SimpleNamespace) -> None:
    budget = spent("subagents", "t.1", 3 * DAY)
    rig.states = {"t_1": "done", "t.1": "open"}
    rig.beat()
    assert budget.spent("t.1", "launches") == 1


@pytest.mark.feature("gate-count-files-leave")
def test_a_task_that_spends_while_the_ledger_answers_keeps_its_count(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    budget = spent("subagents", "t1", 3 * DAY)

    def reopened(self: object, slug: str, ids: list[str], fields: tuple[str, ...]) -> list[dict[str, Any]]:
        budget.spend("t1", "launches", 8)
        return [{"id": "t1", "state": "done"}]

    monkeypatch.setattr(ledger_client.LedgerClient, "tasks_where", reopened)
    rig.beat()
    assert budget.spent("t1", "launches") == 2


@pytest.mark.feature("gate-count-files-leave")
def test_a_folder_a_spend_has_just_made_stays_for_its_first_count(rig: SimpleNamespace) -> None:
    fresh = Budget(SLUG, "reruns").path("c" * 40, "reruns").parent
    fresh.mkdir(parents=True)
    rig.beat()
    assert fresh.is_dir()


@pytest.mark.feature("gate-count-files-leave")
def test_a_call_file_that_goes_during_the_pass_costs_no_other_file(rig: SimpleNamespace) -> None:
    budget = spent("subagents", "t1", 3 * DAY, call="ended")
    budget.call_path("gone").symlink_to(rig.gates / "nowhere")
    rig.states = {"t1": "done"}
    rig.beat()
    assert not budget.call_path("ended").exists()
    assert not budget.path("t1", "launches").parent.exists()


@pytest.mark.feature("gate-count-files-leave")
def test_a_folder_that_cannot_be_read_never_ends_the_beat(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    budget = spent("subagents", "t1", 3 * DAY)
    (rig.gates / "subagents" / "counts" / "stray").write_text("no folder")
    rig.states = {"t1": "done"}
    rig.beat()
    assert budget.spent("t1", "launches") == 1
    assert f"gate files of {SLUG} not cleaned" in capsys.readouterr().err


@pytest.mark.feature("gate-count-files-leave")
def test_rerun_counts_leave_once_github_allows_no_rerun(rig: SimpleNamespace) -> None:
    old, late = "a" * 40, "b" * 40
    budget = spent("reruns", old, 31 * DAY, "reruns")
    spent("reruns", late, 29 * DAY, "reruns")
    rig.beat()
    assert not budget.path(old, "reruns").parent.exists()
    assert budget.spent(late, "reruns") == 1


@pytest.mark.feature("gate-count-files-leave")
def test_the_pass_runs_every_five_minutes_and_asks_for_a_hundred_tasks_at_once(rig: SimpleNamespace) -> None:
    names = [f"t{number}" for number in range(130)]
    for name in names:
        spent("subagents", name, 3 * DAY)
    rig.states = dict.fromkeys(names, "done")
    counts = rig.gates / "subagents" / "counts"
    rig.beat()
    rig.beat()
    assert ([len(ids) for ids in rig.asked], len(list(counts.iterdir()))) == ([100], 30)
    then = time.time() - 6 * MINUTE
    os.utime(rig.gates / "cleaned", (then, then))
    rig.beat()
    assert ([len(ids) for ids in rig.asked], list(counts.iterdir())) == ([100, 30], [])


@pytest.mark.parametrize("state", ["running", None])
@pytest.mark.feature("gate-count-files-leave")
def test_every_old_task_gets_its_turn_even_when_none_can_leave(rig: SimpleNamespace, state: str | None) -> None:
    names = [f"t{number:03d}" for number in range(230)]
    budgets = [spent("subagents", name, 3 * DAY) for name in names]
    rig.states = dict.fromkeys(names, state) if state else {}
    for _ in range(3):
        rig.beat()
        then = time.time() - 6 * MINUTE
        os.utime(rig.gates / "cleaned", (then, then))
    assert rig.asked == [names[:100], names[100:200], names[200:] + names[:70]]
    assert set().union(*map(set, rig.asked)) == set(names)
    assert all(budget.spent(name, "launches") == 1 for budget, name in zip(budgets, names, strict=True))


@pytest.mark.feature("gate-count-files-leave")
def test_rotation_continues_after_the_previous_folder_disappears(rig: SimpleNamespace) -> None:
    names = [f"t{number:03d}" for number in range(130)]
    for name in names:
        spent("subagents", name, 3 * DAY)
    rig.states = {names[99]: "done"}
    rig.beat()
    assert not (rig.gates / "subagents" / "counts" / names[99]).exists()
    then = time.time() - 6 * MINUTE
    os.utime(rig.gates / "cleaned", (then, then))
    rig.beat()
    assert rig.asked == [names[:100], names[100:] + names[:70]]


@pytest.mark.feature("gate-count-files-leave")
def test_a_failed_ledger_read_does_not_pin_the_rotation(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    names = [f"t{number:03d}" for number in range(130)]
    for name in names:
        spent("subagents", name, 3 * DAY)
    failed = Mock(side_effect=SwarmError("the ledger is offline"))
    with monkeypatch.context() as patch:
        patch.setattr(ledger_client.LedgerClient, "tasks_where", failed)
        rig.beat()
    assert failed.call_args.kwargs["ids"] == names[:100]
    then = time.time() - 6 * MINUTE
    os.utime(rig.gates / "cleaned", (then, then))
    rig.beat()
    assert rig.asked == [names[100:] + names[:70]]


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError("ledger", 404, "ledger_missing", Message(), None),
        SwarmError("the ledger is offline"),
        ledger.Unauthenticated("unauthenticated: refused"),
    ],
)
@pytest.mark.feature("gate-count-files-leave")
def test_a_ledger_that_does_not_answer_keeps_every_count_and_the_beat(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: BaseException
) -> None:
    budget = spent("subagents", "t1", 3 * DAY)
    monkeypatch.setattr(ledger_client.LedgerClient, "tasks_where", Mock(side_effect=error))
    rig.beat()
    assert budget.spent("t1", "launches") == 1
    assert f"gate files of {SLUG} not cleaned" in capsys.readouterr().err


@pytest.mark.feature("gate-count-files-leave")
def test_the_live_check_passes_here_and_fails_once_files_stay_or_an_open_budget_goes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert gate_files_leave.cleaned()
    everything_done = [{"id": name, "state": "done"} for name in ("closed", "running")]
    for name, broken in (("_drop", Mock()), ("CALL_KEPT_S", 90 * DAY)):
        with monkeypatch.context() as patched:
            patched.setattr(spent_files, name, broken)
            assert not gate_files_leave.cleaned()
    monkeypatch.setattr(gate_files_leave, "STATES", everything_done)
    assert not gate_files_leave.cleaned()
