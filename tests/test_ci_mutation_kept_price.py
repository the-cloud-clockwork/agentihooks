"""A mutation run prices a file it grades again from the rows an earlier run kept for it."""

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import kept, killers, measured, merge, plan, probed, runner
from scripts.ci_mutation.probe import probe_results
from tests.test_ci_mutation_file_shards import early_plan
from tests.test_ci_mutation_kept import REPOSITORY, Gate, Store, gate, packed, row, store, write

pytestmark = pytest.mark.unit

__all__ = ["gate", "store"]

ROOM = 69984
RECORDED: dict[str, tuple[int, int, float]] = {
    "agent_list_changes": (77, 498, 27.1),
    "arrival": (2, 1, 0.5),
    "bus_backup": (35, 219, 51.2),
    "changelog_at_home": (7, 41, 1.9),
    "claim_fence_swarm": (56, 323, 21.6),
    "cluster_log": (19, 135, 6.1),
    "cluster_log_kept": (53, 362, 43.6),
    "codex_commands_across_disks": (91, 558, 32.3),
    "codex_limit_files": (68, 409, 22.0),
    "codex_limit_owner": (99, 737, 85.3),
    "compatibility": (22, 26, 6.5),
    "counted_loops": (28, 162, 11.3),
    "coverage_beside_red": (270, 2295, 184.0),
    "dep_names": (464, 2990, 179.2),
    "dev_push_split": (120, 3505, 443.2),
    "docs_page_selects": (58, 336, 16.4),
    "doctrine_installed_chain": (98, 163, 50.1),
    "duty_state_shared": (207, 1335, 0.0),
    "first_write_lists_nothing": (169, 991, 128.5),
    "folders": (83, 514, 27.4),
    "front_door_login": (6, 34, 1.4),
    "gate_checkout_room": (88, 1174, 71.7),
    "gate_newest_proven": (65, 185, 190.2),
    "gate_record_kept": (46, 260, 35.8),
    "gate_reuse_marks": (46, 264, 15.7),
    "gate_steps_kept": (135, 801, 75.6),
    "hand_start_smoke": (1, 6, 0.5),
    "hive_compare_equal": (22, 135, 19.3),
    "hive_listed_repositories": (217, 2909, 145.1),
    "hive_silent_store": (3, 18, 1.8),
    "hook_agent_rows": (217, 1278, 107.3),
    "hub_split_leases": (123, 792, 154.3),
    "install_record_lock": (29, 240, 779.8),
    "kept_result_layout": (34, 192, 19.4),
    "killed_master_wakes": (203, 1242, 198.2),
    "lab_count_base_packages": (192, 1493, 178.6),
    "lab_folders": (107, 1208, 54.1),
    "lab_grade_skipped_only": (89, 525, 31.3),
    "lab_graded_commit": (175, 1266, 150.0),
    "lab_mutation_cause": (134, 773, 47.2),
    "lab_shared_stats": (21, 135, 18.6),
    "lab_stats_lanes": (186, 1156, 117.1),
    "manifest_cache": (28, 170, 36.8),
    "mcp_changed_code": (45, 717, 598.5),
    "merge_path": (52, 336, 24.9),
    "mutation_left_files": (77, 679, 22.4),
    "new_store_copies": (75, 439, 42.1),
    "one_mutation_run": (16, 91, 6.3),
    "phases_told_together": (108, 630, 65.7),
    "plant_name_refused": (3, 17, 1.2),
    "plant_names": (3, 18, 1.0),
    "plant_publish": (93, 1047, 64.7),
    "plant_test_pair": (50, 850, 29.8),
    "plant_texts": (132, 3006, 177.8),
    "record_read_names": (111, 647, 37.4),
    "red_round_blame": (138, 808, 73.3),
    "removed_hook_text": (11, 280, 68.5),
    "waiting_line_kept": (154, 871, 30.1),
    "week_only_handoff": (164, 959, 39.0),
}
LOST = "duty_state_shared"


def recorded_rows(name: str) -> list[dict[str, Any]]:
    """Spread the figures of runs 51870485574 and 51911498891 over the mutants of a file: how many there were, the
    worker seconds the measured plan charged and the seconds their tests ran."""
    mutants, planned, seconds = RECORDED[name]
    return [
        {**row(f"scripts.{name}.x_f__mutmut_{index}"), "planned": planned / mutants, "seconds": seconds / mutants}
        for index in range(mutants)
    ]


@pytest.fixture
def recorded(gate: Gate, monkeypatch: pytest.MonkeyPatch) -> Gate:
    """A gate over the files of two real runs, whose tests take the 20 seconds the old price is capped at."""
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    source = "def f(value):\n    return value + 1\n"
    write(gate.root, {f"scripts/{name}.py": source for name in RECORDED})
    test = "from scripts.{} import f\n\n\ndef test_f():\n    pass\n"
    write(gate.root, {f"tests/test_{name}.py": test.format(name) for name in RECORDED})
    gate.changes = {f"scripts/{name}.py": {2} for name in RECORDED}

    def timed(root: Path, files: list[str], *, split: bool = False) -> dict[str, float]:
        return dict.fromkeys(files, 20.0)

    def counted(path: str, source: str, lines: set[int]) -> tuple[int, list[str]]:
        return RECORDED[Path(path).stem][0], []

    monkeypatch.setattr(plan, "file_seconds", timed)
    monkeypatch.setattr(plan, "mutation_counts", counted)
    return gate


def batch(gate: Gate, capsys: pytest.CaptureFixture[str]) -> tuple[int, int, int]:
    """Plan one run and return its number of files, their price and how many earlier results priced."""
    assert plan.main() == 0
    said = capsys.readouterr().out
    found = re.search(r"^Files of this gate: (\d+), \d+ mutants priced at (\d+) seconds$", said, re.MULTILINE)
    earlier = re.search(r"^Files of this gate priced from earlier results: (\d+)$", said, re.MULTILINE)
    assert found and earlier, said
    left = json.loads((gate.root / kept.PLAN).read_text())["left"]
    assert len(left) == len(RECORDED) - int(found[1])
    return int(found[1]), int(found[2]), int(earlier[1])


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_recorded_files_fill_the_same_room_with_more_files(
    recorded: Gate, store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    files, price, earlier = batch(recorded, capsys)
    assert (files, earlier) == (25, 0)
    assert price <= ROOM
    rows = {name: {"path": f"scripts/{name}.py", "rows": recorded_rows(name)} for name in RECORDED if name != LOST}
    store.add(packed(rows))
    files, price, earlier = batch(recorded, capsys)
    assert (files, earlier) == (59, 58)
    assert sum(planned for _, planned, _ in RECORDED.values()) < price <= ROOM


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_files_without_earlier_rows_take_the_mean_of_all_kept_rows(
    recorded: Gate, store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    store.add(packed({name: {"path": f"scripts/gone_{name}.py", "rows": recorded_rows(name)} for name in RECORDED}))
    files, price, earlier = batch(recorded, capsys)
    charged = sum(planned for _, planned, _ in RECORDED.values())
    assert (files, earlier) == (59, 0)
    assert charged < price < 2 * charged


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_file_with_its_own_rows_keeps_its_price_beside_the_rows_of_others(
    recorded: Gate, store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    own, new = "scripts/arrival.py", "scripts/hand_start_smoke.py"
    recorded.changes = {own: {2}, new: {2}}
    mine = {**row("scripts.arrival.x_f__mutmut_1"), "planned": 10.0}
    others = [{**row("scripts.other.x_f__mutmut_1"), "planned": 40.0}, row("scripts.other.x_f__mutmut_2")]
    store.add(packed({"own": {"path": own, "rows": [mine]}, "other": {"path": "scripts/other.py", "rows": others}}))
    assert plan.main() == 0
    said = capsys.readouterr().out
    assert "Files of this gate: 2, 3 mutants priced at 45 seconds\n" in said
    assert "Files of this gate priced from earlier results: 1\n" in said


def by_file(plan_: dict[str, Any], budget: float) -> dict[str, Any]:
    return {**measured.files_together(plan_, budget), "by_file": True, "keys": ["key"], "head": "revision"}


def whole_plan(costs: dict[str, float], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    return by_file(measured.plan_shards(costs), plan.SHARD_BUDGET)


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_measured_plan_of_all_recorded_files_stays_inside_the_shard_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    costs = {each["name"]: each["planned"] for name in RECORDED for each in recorded_rows(name)}
    found = whole_plan(costs, monkeypatch)
    assert measured.budget_overrun(found, plan.SHARD_BUDGET) == ""
    assert max(found["shard_worker_seconds"]) <= plan.shard_capacity(3, plan.SHARD_BUDGET)
    assert found["shards"] <= plan.MAX_SHARD_CEILING


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_plan_over_budget_leaves_its_dearest_files_and_grades_the_rest(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prices = {"cheap": 50.0, "dear": 400.0, "dearest": 900.0}
    costs = {f"scripts.{name}.x_f__mutmut_{index}": cost for name, cost in prices.items() for index in range(120)}
    refined = whole_plan(costs, monkeypatch)
    assert measured.budget_overrun(refined, plan.SHARD_BUDGET)
    found = measured.within_budget(
        refined, plan.SHARD_BUDGET, lambda left: measured.without_modules(refined, left, plan.SHARD_BUDGET)
    )
    assert found["left"] == ["scripts.dearest"]
    assert "title=Mutation files left for the next gate::Over the shard budget: scripts.dearest\n" in (
        capsys.readouterr().out
    )
    assert measured.budget_overrun(found, plan.SHARD_BUDGET) == ""
    assert found["assignments"].keys() == costs.keys()
    assert {name for name, held in found["assignments"].items() if held == []} == {
        name for name in costs if name.startswith("scripts.dearest.")
    }
    assert (found["keys"], found["head"]) == (["key"], "revision")


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_file_with_a_mutant_no_shard_holds_is_left_and_the_other_files_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    costs = {"scripts.a.x_f__mutmut_1": 9000.0, "scripts.b.x_f__mutmut_1": 10.0, "scripts.c.x_f__mutmut_1": 20.0}
    refined = whole_plan(costs, monkeypatch)
    assert measured.too_dear(refined, plan.SHARD_BUDGET) == {"scripts.a"}
    alone = whole_plan({"scripts.a.x_f__mutmut_1": 9000.0}, monkeypatch)
    assert measured.too_dear(alone, plan.SHARD_BUDGET) == set()
    spread = {**refined, "by_file": False}
    for kept_whole in (alone, spread):
        assert measured.within_budget(kept_whole, plan.SHARD_BUDGET, lambda left: pytest.fail("planned again")) == (
            kept_whole
        )


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_plan_the_early_stage_left_too_little_time_leaves_files_and_keeps_every_early_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.ci_mutation.continuation import REPORT_SECONDS

    monkeypatch.setenv("MUTATION_SHARD_CPU_QUOTA", "3")
    whole = {f"scripts.{name}.x_g__mutmut_{index}": 300.0 for name in "abc" for index in range(110)}
    settled = ["scripts.a.x_f__mutmut_1", "scripts.c.x_f__mutmut_1"]
    early = early_plan(whole, {"scripts.c.x_h__mutmut_1": [200.0, 100.0]}, settled, 360.0)
    found = probed.fitted_plan(early, plan.SHARD_BUDGET)
    assert "scripts.c" in found["left"]
    assert set(found["left"]) == {
        name.rpartition(".")[0] for name, owner in found["assignments"].items() if owner == []
    }
    assert any(found["assignments"][name] != [] for name in whole)
    assert measured.budget_overrun(found, plan.SHARD_BUDGET - 360.0 - REPORT_SECONDS) == ""
    assert found["assignments"].keys() == early["assignments"].keys()
    assert found["assignments"]["scripts.c.x_h__mutmut_1"] == []
    assert found["assignments"]["scripts.c.x_f__mutmut_1"] != []
    assert probe_results(found) == (early["probe"]["results"], 360.0)


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_file_the_measured_plan_left_is_named_for_the_next_gate_and_keeps_no_result(gate: Gate) -> None:
    (gate.root / "stats").mkdir()
    names = [name for path in gate.changes for name in gate.names(path)]
    held = {name: [] if name.startswith("scripts.b.") else 0 for name in names}
    shard_plan = {"assignments": held, "costs": dict.fromkeys(names, 1.0), "left": ["scripts.b"], "splits": {}}
    (gate.root / "stats/plan.json").write_text(json.dumps(shard_plan))
    report = gate.run(shards=1)
    assert report["not_mutated"] == [{"path": "scripts/b.py", "reason": kept.LEFT}]
    assert sorted(entry["path"] for entry in report["files"]) == ["scripts/a.py", "scripts/c.py"]
    record = json.loads((gate.root / "gate-1/kept.json").read_text())
    assert sorted(entry["path"] for entry in record.values() if kept.settled(entry["rows"])) == [
        "scripts/a.py",
        "scripts/c.py",
    ]
    pending = next(entry for entry in record.values() if entry["path"] == "scripts/b.py")
    assert pending["partial"] and all(row["status"] == "not checked" for row in pending["rows"])


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], None),
        ([row("old")], None),
        ([{**row("a"), "seconds": 4.0}], 5.6 + 5.0),
        ([{**row("a"), "seconds": 4.0, "planned": 30.0}], 30.0),
        ([{**row("a"), "seconds": 4.0, "planned": 0.4}], 5.6 + 5.0),
        ([{**row("a", "no tests"), "planned": 5.6}], 5.6),
        ([{**row("a"), "seconds": 4.0}, {**row("b"), "planned": 30.0}, row("c")], (5.6 + 5.0 + 30.0) / 2),
    ],
)
@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_mutant_costs_what_was_measured_and_never_less_than_its_plan_charged(
    rows: list[dict[str, Any]], expected: float | None
) -> None:
    assert plan.kept_price(rows) == (None if expected is None else pytest.approx(expected))


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_newest_rows_of_a_path_are_handed_back_whatever_their_key(store: Store) -> None:
    for seconds in (1.0, 2.0):
        store.add(packed({"stale": {"path": "scripts/a.py", "rows": [{**row("a"), "seconds": seconds}]}}))
    earlier: dict[str, list[dict[str, Any]]] = {}
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}, earlier) == {}
    assert earlier == {"scripts/a.py": [{**row("a"), "seconds": 2.0}]}


@pytest.mark.parametrize("figure", ["3", None, True, -1.0, float("nan"), float("inf")])
@pytest.mark.parametrize("name", ["seconds", "planned"])
@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_record_with_a_figure_that_is_no_time_keeps_nothing(store: Store, name: str, figure: object) -> None:
    store.add(packed({"key": {"path": "scripts/a.py", "rows": [{**row("a"), name: figure}]}}))
    earlier: dict[str, list[dict[str, Any]]] = {}
    assert kept.load(REPOSITORY, {"scripts/a.py": "key"}, earlier) == {}
    assert earlier == {}


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_lost_record_costs_only_its_own_files_their_price(
    recorded: Gate, store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    own, gone = "scripts/arrival.py", "scripts/hand_start_smoke.py"
    recorded.changes = {own: {2}, gone: {2}}
    for path, planned in (("scripts/other.py", 40.0), (gone, 100.0), (own, 10.0)):
        store.add(packed({path: {"path": path, "rows": [{**row("x_f__mutmut_1"), "planned": planned}]}}))
    store.lost = ("artifacts/2/zip",)
    assert plan.main() == 0
    said = capsys.readouterr().out
    assert "Files of this gate: 2, 3 mutants priced at 45 seconds\n" in said
    assert "Files of this gate priced from earlier results: 1\n" in said
    assert "::Record 2 of run 2 is lost, the others still count: TimeoutExpired: " in said


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_shard_notes_the_seconds_of_this_run_and_what_its_plan_charged(tmp_path: Path) -> None:
    memory = killers.KillMemory(tmp_path / "killers")
    names = [f"m.x_f__mutmut_{index}" for index in range(1, 5)]
    begun = time.time()
    for name, seconds, age in ((names[0], 7.0, -60), (names[1], 2.5, 60), (names[2], 1.5, 60)):
        before = set(memory.folder.glob("*.cost"))
        memory.prepare(name, ["t"])
        memory.wrap(lambda *args, **kwargs: 1)(object(), ["t"])
        [path] = set(memory.folder.glob("*.cost")) - before
        path.write_text(json.dumps({**json.loads(path.read_text()), "seconds": seconds}))
        os.utime(path, (begun + age, begun + age))
    assert memory.spent(begun) == {names[1]: 2.5, names[2]: 1.5}
    shard_plan = {
        "assignments": {names[0]: 0, names[1]: 0, names[2]: [1, 0], names[3]: 0},
        "costs": {**dict.fromkeys(names, 9.0), names[3]: 0.0},
        "unit_costs": {names[2]: [3.0, 4.0]},
        "splits": {"m.x_f": {"costs": [3.0, 4.0], "head_seconds": 8.0}},
        "probe": {"results": {names[2]: "survived", names[3]: "killed"}},
    }
    (tmp_path / "shard-plan.json").write_text(json.dumps(shard_plan))
    found = runner.timed(tmp_path, {"m.py": [row(name) for name in names]}, 0, begun)["m.py"]
    assert [(each.get("seconds"), each.get("planned")) for each in found] == [
        (None, 9.0),
        (2.5, 9.0),
        (1.5, 14.0),
        (None, 10.0),
    ]


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_cost_record_of_an_older_run_without_a_mutant_name_is_passed_over(tmp_path: Path) -> None:
    (tmp_path / "old.cost").write_text(json.dumps({"tests": ["t"], "seconds": 3.0}))
    (tmp_path / "torn.cost").write_text('{"tests"')
    assert killers.KillMemory(tmp_path).spent(0) == {}


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_a_shard_without_a_measured_plan_or_a_measured_mutant_leaves_the_rows_alone(tmp_path: Path) -> None:
    rows = {"m.py": [row("m.x_f__mutmut_1")]}
    assert runner.timed(tmp_path, rows, 0, time.time()) == {"m.py": [row("m.x_f__mutmut_1")]}


@pytest.mark.feature("mutation-gate-prices-from-kept-results")
def test_the_units_of_a_split_mutant_add_up_to_one_kept_row() -> None:
    units = [
        {**row("m.x_f__mutmut_1", "survived"), "seconds": 2.0, "planned": 8.0},
        {**row("m.x_f__mutmut_1"), "seconds": 3.0, "planned": 9.0},
    ]
    reports = [{"not_mutated": [], "units": [{"path": "m.py", "lines": [2], "rows": [unit]}]} for unit in units]
    assert merge.whole_files(reports, False) == {"m.py": [{**row("m.x_f__mutmut_1"), "seconds": 5.0, "planned": 17.0}]}
    old = [{"not_mutated": [], "graded": [{"path": "m.py", "lines": [2], "rows": [row("a")]}]}]
    assert merge.whole_files(old, False) == {"m.py": [row("a")]}
