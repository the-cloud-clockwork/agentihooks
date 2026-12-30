import argparse
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch


def _launch(marked: bool, full: bool, generation: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    from scripts.handoff import transfers
    from scripts.swarm import dispatch_seat, expert_lineage, expert_seat, naming, panic, seat_spawn, tick
    from scripts.swarm.store import AgentRecord

    lane = expert_seat.LANE
    name = naming.seat_label(lane, 1)
    lineage = expert_lineage.Lineage(
        name, f"{name}@probe", "mission", "mission", "source", "xhigh", "running", "", 1, workstation=marked
    )
    record = AgentRecord(naming.build(lane, "a1b2c3", generation), lane, name, seat=lineage.seat)
    tasks: list[dict[str, Any]] = []
    refusals: list[dict[str, Any]] = []

    def refusal(lane: str, task: dict[str, Any]) -> str:
        refusals.append(task)
        return "no hive has room" if full and task.get("workstation") else ""

    def place(*args: Any) -> tuple[AgentRecord, None]:
        tasks.append(args[-1](record))
        return record, None

    def primed(store: Any, slug: str, seat: str, task: dict[str, Any]) -> dict[str, Any]:
        return task

    store = MagicMock()
    store.config.return_value.max_agents = 0
    runtime = SimpleNamespace(
        hive_launch=object(), has_capacity=MagicMock(return_value=True), placement_refusal=refusal
    )
    with (
        patch.object(expert_lineage, "get", return_value=lineage),
        patch.object(expert_lineage, "launches", return_value=generation - 1),
        patch.object(expert_lineage, "launch_failures", return_value={}),
        patch.object(panic, "state", return_value=None),
        patch.object(transfers, "attach", return_value=None),
        patch.object(seat_spawn, "place_seat", side_effect=place),
        patch.object(tick, "primed", side_effect=primed),
        patch.object(tick, "placed_record", return_value=record),
        patch.object(dispatch_seat, "move_mail_home"),
    ):
        result = expert_seat.launch("probe", SimpleNamespace(state="running"), store, runtime, name, 1)
    return tasks, refusals, result


def holds() -> bool:
    from scripts.hive import registry
    from scripts.swarm import commands, expert_commands, expert_lineage, naming

    parser = argparse.ArgumentParser()
    expert_commands.register(parser.add_subparsers())
    if not parser.parse_args(["expert", "start", "mission", "--workstation"]).workstation:
        return False
    if not parser.parse_args(["expert", "set", "lineage", "--workstation"]).workstation:
        return False
    for generation in (1, 2):
        tasks, refused, result = _launch(True, False, generation)
        if len(tasks) != 1 or not tasks[0].get("workstation") or not refused[0].get("workstation"):
            return False
        if tasks[0]["generation"] != generation:
            return False
    tasks, refused, result = _launch(True, True, 1)
    if tasks or "workstation" not in result:
        return False
    tasks, refused, result = _launch(False, True, 1)
    if len(tasks) != 1 or tasks[0].get("workstation"):
        return False
    name = naming.seat_label("expert", 1)
    marked = expert_lineage.Lineage(
        name, f"{name}@probe", "mission", "mission", "source", "xhigh", "running", "", 1, workstation=True
    )
    plain = replace(marked, workstation=False)
    with (
        patch.object(registry, "hives", return_value=[{"id": "root"}, {"id": "remote"}]),
        patch.object(commands, "hive_id", return_value="remote"),
    ):
        store = MagicMock()
        return (
            expert_lineage.on_hive(store, [marked], "remote") == []
            and expert_lineage.on_hive(store, [marked], "root") == [marked]
            and expert_lineage.on_hive(store, [plain], "remote") == [plain]
        )
