import gzip
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import measured, probe, probed
from scripts.ci_mutation.killers import KillMemory


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
@pytest.mark.parametrize("count", [2, 10])
def test_changed_cases_fill_the_bounded_head_before_older_direct_cases(tmp_path: Path, count: int) -> None:
    function = "scripts.example.x_work"
    changed = [f"tests/test_priority.py::test_changed[{index}]" for index in range(count)]
    older = [f"tests/test_priority.py::test_old_{index:02}" for index in range(25)]
    indirect = [f"tests/test_indirect.py::test_tail_{index}" for index in range(20)]
    seconds = {**dict.fromkeys(changed, 3.0), **dict.fromkeys(older, 1.0), **dict.fromkeys(indirect, 30.0)}
    direct = {"scripts.example.": ["tests/test_priority.py"]}
    memory = KillMemory(tmp_path, first=("tests/test_priority.py::test_changed",))
    split = measured.measured_splits(
        [f"{function}__mutmut_1"],
        [{"tests": {function: list(seconds)}, "durations": seconds}],
        memory=memory,
        direct=direct,
    )[function]
    selected = split["head"] + [node for part in split["slices"] for node in part]
    assert Counter(selected) == Counter(seconds.keys())
    assert split["head_seconds"] <= measured.HEAD_SECONDS
    assert set(changed[: min(count, 6)]) <= set(split["head"])
    assert len(set(changed) & set(split["head"])) == min(count, 6)


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_the_recorded_queue_admission_stats_keep_changed_cases_in_the_head(tmp_path: Path) -> None:
    fixture = Path(__file__).parent / "fixtures" / "mutation_probe_head" / "recorded.json.gz"
    recorded: dict[str, Any] = json.loads(gzip.decompress(fixture.read_bytes()))
    memory = KillMemory(tmp_path, recorded["direct"], recorded["first"])
    plan = measured.measured_plan([(recorded["mutants"], recorded["results"])], memory, direct=recorded["direct"])
    tests, seconds, _ = measured.function_tests(recorded["results"])
    evidence: list[dict[str, Any]] = []
    for function, split in plan["splits"].items():
        before = recorded["original_plan"]["splits"][function]
        selected = split["head"] + [node for part in split["slices"] for node in part]
        original = before["head"] + [node for part in before["slices"] for node in part]
        changed = {node for node in tests[function] if node.partition("[")[0] in recorded["first"]}
        wanted = []
        spent = 0.0
        for node in sorted(changed, key=lambda node: (seconds[node], node)):
            if spent + seconds[node] <= measured.HEAD_SECONDS:
                wanted.append(node)
                spent += seconds[node]
        evidence.append(
            {
                "function": function,
                "before_changed_head": sorted(changed & set(before["head"])),
                "after_changed_head": sorted(changed & set(split["head"])),
                "wanted": wanted,
                "head_seconds": split["head_seconds"],
                "selected_tests": len(selected),
            }
        )
        assert Counter(selected) == Counter(original)
        assert split["head_seconds"] <= measured.HEAD_SECONDS
    baseline = probed.probed_plan(probe.merge_probes(recorded["original_plan"], recorded["probe_results"]), 1080)
    report = {
        "run": recorded["run"],
        "mutants": len(plan["assignments"]),
        "functions": evidence,
        "original_head_results": dict(Counter(baseline["probe"]["results"].values())),
        "original_postprobe_worker_seconds": baseline["estimated_worker_seconds"],
        "original_budget_refusal": measured.budget_overrun(baseline, 1080),
    }
    folder = Path(os.environ.get("PROOF_REPORT_DIR", str(tmp_path)))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mutation-head-replay.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    assert set(plan["assignments"]) == set(recorded["mutants"])
    assert len(plan["assignments"]) == 227
    for row in evidence:
        assert row["wanted"]
        assert set(row["after_changed_head"]) == set(row["wanted"])


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_changed_cases_use_cost_before_directness_within_the_head(tmp_path: Path) -> None:
    function = "scripts.example.x_work"
    direct_cases = ["tests/test_direct.py::test_new_a", "tests/test_direct.py::test_new_b"]
    indirect_case = "tests/test_indirect.py::test_new"
    tails = ["tests/test_tail.py::test_a", "tests/test_tail.py::test_b"]
    seconds = {**dict.fromkeys(direct_cases, 10.0), indirect_case: 1.0, **dict.fromkeys(tails, 150.0)}
    first = (*direct_cases, indirect_case)
    memory = KillMemory(tmp_path, first=first)
    split = measured.measured_splits(
        [f"{function}__mutmut_1"],
        [{"tests": {function: list(seconds)}, "durations": seconds}],
        memory=memory,
        direct={"scripts.example.": ["tests/test_direct.py"]},
    )[function]
    assert indirect_case in split["head"]
    assert len(set(direct_cases) & set(split["head"])) == 1
    assert split["head_seconds"] == 11.0


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_a_cached_head_cannot_omit_a_fitting_changed_indirect_case(tmp_path: Path) -> None:
    function = "scripts.example.x_work"
    older = [f"tests/test_older.py::test_case_{index:02}" for index in range(25)]
    changed = "tests/test_indirect.py::test_new"
    tails = ["tests/test_tail.py::test_a", "tests/test_tail.py::test_b"]
    seconds = {**dict.fromkeys(older, 1.0), changed: 3.0, **dict.fromkeys(tails, 150.0)}
    memory = KillMemory(tmp_path, first=(changed,))
    memory.keep_splits({function: {"head": older[:20], "slices": [[*older[20:], changed, tails[0]], [tails[1]]]}})
    split = measured.measured_splits(
        [f"{function}__mutmut_1"],
        [{"tests": {function: list(seconds)}, "durations": seconds}],
        memory=memory,
        direct={"scripts.example.": ["tests/test_older.py"]},
    )[function]
    assert changed in split["head"]
    assert split["head_seconds"] <= measured.HEAD_SECONDS
    assert Counter(split["head"] + [node for part in split["slices"] for node in part]) == Counter(seconds.keys())


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_the_measured_command_passes_branch_case_identity_to_refinement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "stats"
    folder.mkdir()
    seen: list[object] = []
    first = ("tests/test_changed.py::test_new",)
    monkeypatch.setattr(measured, "discover_changes", lambda *args: {"scripts/example.py": {2}})
    monkeypatch.setattr(measured, "select_tests", lambda *args: ["tests/test_changed.py"])
    monkeypatch.setattr(measured.subprocess, "check_output", lambda *args, **kwargs: "revision\n")
    monkeypatch.setattr(measured, "branch_tests", lambda root, base, head: seen.append((root, base, head)) or first)
    plan: dict[str, Any] = {"estimated_worker_seconds": 1.0, "shards": 1, "assignments": {}, "splits": {}}

    def refine(
        root: Path, selected: dict[str, Any], stats: measured.SharedStats, priority: tuple[str, ...]
    ) -> dict[str, Any]:
        seen.append((root, selected, stats.head, priority))
        return plan

    monkeypatch.setattr(measured, "refine_plan", refine)
    monkeypatch.setattr(measured, "budget_overrun", lambda *args: None)
    monkeypatch.setattr("sys.argv", ["measured", "--bases", "first-base,later-base", "--stats", str(folder)])
    assert measured.main() == 0
    assert seen == [
        (tmp_path, "first-base", "HEAD"),
        (tmp_path, {"scripts/example.py": ({2}, ["tests/test_changed.py"])}, "revision", first),
    ]
    assert json.loads((folder / "plan.json").read_text()) == plan


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_refinement_keeps_changed_priority_in_the_memory_used_for_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "scripts/example.py"
    source = tmp_path / path
    source.parent.mkdir()
    source.write_text("def work():\n    return 1\n")
    function = "scripts.example.x_work"
    older = [f"tests/test_older.py::test_case_{index:02}" for index in range(25)]
    changed = "tests/test_changed.py::test_new[value]"
    tails = ["tests/test_tail.py::test_a", "tests/test_tail.py::test_b"]
    seconds = {**dict.fromkeys(older, 1.0), changed: 3.0, **dict.fromkeys(tails, 150.0)}
    rows = [{"tests": {function: list(seconds)}, "durations": seconds}]
    (tmp_path / ".mutation-direct.json").write_text(json.dumps({path: ["tests/test_older.py"]}))
    monkeypatch.setattr(measured, "load_parts", lambda *args: (rows, ""))
    monkeypatch.setattr(measured, "selected_mutant_names", lambda *args: ["x_work__mutmut_1", "x_work__mutmut_2"])
    plan = measured.refine_plan(
        tmp_path,
        {path: ({2}, list(seconds))},
        measured.SharedStats(tmp_path / "stats", "revision"),
        [changed.partition("[")[0]],
    )
    split = plan["splits"][function]
    assert changed in split["head"]
    assert split["head_seconds"] <= measured.HEAD_SECONDS
    assert Counter(split["head"] + [node for tail in split["slices"] for node in tail]) == Counter(seconds.keys())


@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_a_reused_recorded_source_receives_the_current_complete_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.stats import stats_key
    from tests.fixtures.mutation_probe_head import replay

    engine = tmp_path / "engine"
    fixture = engine / "tests/fixtures/mutation_probe_head/recorded.json.gz"
    fixture.parent.mkdir(parents=True)
    package = engine / "scripts/ci_mutation"
    package.mkdir(parents=True)
    (package / "current.py").write_text("VERSION = 2\n")
    folder = tmp_path / "replay"
    source = folder / "source"
    retained = source / "scripts/ci_mutation"
    retained.mkdir(parents=True)
    (retained / "stale.py").write_text("VERSION = 1\n")
    files = {
        "scripts/ci_gate_queue.py": b"def f():\n    return 1\n",
        "tests/test_retained.py": b"def test_f():\n    pass\n",
    }
    for path, content in files.items():
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    selected = {"scripts/ci_gate_queue.py": ({1}, ["tests/test_retained.py"])}
    mutant = "scripts.ci_gate_queue.x_f__mutmut_1"
    plan: dict[str, Any] = {
        "assignments": {mutant: 0},
        "keys": [stats_key("retained", selected)],
        "splits": {"scripts.ci_gate_queue.x_f": {"head": ["test_f"], "slices": []}},
    }
    recorded = {
        "head": "retained",
        "base": "base",
        "selection": {"scripts/ci_gate_queue.py": ["tests/test_retained.py"]},
        "direct": {"scripts.ci_gate_queue.": []},
        "results": [],
        "first": [],
        "mutants": [mutant],
        "original_plan": plan,
        "hashes": {},
    }
    fixture.write_bytes(gzip.compress(json.dumps(recorded).encode()))
    monkeypatch.setattr(replay, "__file__", str(fixture.with_name("replay.py")))
    monkeypatch.setattr(replay, "discover_changes", lambda *args: {"scripts/ci_gate_queue.py": {1}})
    monkeypatch.setattr(replay.measured, "refine_plan", lambda *args: plan)

    def git(command: list[str], *, cwd: Path, text: bool = False) -> bytes | str:
        assert cwd == engine
        if command[1] == "show":
            assert "::" not in command[2].partition(":")[2]
            return files[command[2].partition(":")[2]]
        assert command == ["git", "rev-parse", "HEAD"]
        assert text
        return "current-engine\n"

    monkeypatch.setattr(replay.subprocess, "check_output", git)
    replay.prepare(folder)
    assert json.loads((folder / "manifest.json").read_text())["engine_head"] == "current-engine"
    assert (retained / "current.py").is_file()
    assert (retained / "current.py").read_text() == "VERSION = 2\n"
    assert not (retained / "stale.py").exists()


@pytest.mark.parametrize(
    "mode",
    (
        "valid",
        "wrong-hash",
        "unknown-path",
        "selector",
        "parameterized",
        "bad-key",
        "missing-raw",
        "changed-raw",
        "incomplete-collection",
    ),
)
@pytest.mark.feature("mutation-probe-head-keeps-changed-cases-first")
def test_recorded_replay_adds_only_hashed_measured_direct_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import hashlib

    from scripts.ci_mutation.stats import stats_key
    from tests.fixtures.mutation_probe_head import replay

    engine = tmp_path / "engine"
    fixture = engine / "tests/fixtures/mutation_probe_head/recorded.json.gz"
    fixture.parent.mkdir(parents=True)
    package = engine / "scripts/ci_mutation"
    package.mkdir(parents=True)
    (package / "current.py").write_text("VERSION = 2\n")
    folder = tmp_path / "replay"
    source = folder / "source"
    (source / "scripts/ci_mutation").mkdir(parents=True)
    function = "scripts.ci_gate_queue.x_f"
    original_node = "tests/test_retained.py::test_f"
    original_selector = {"selector": f"{original_node}[kept]"}.get(mode, "tests/test_retained.py")
    added_path = "tests/test_ci_queue_order_direct.py"
    added_node = f"{added_path}::test_added" + {"parameterized": "[new]"}.get(mode, "")
    files = {
        "scripts/ci_gate_queue.py": b"def f():\n    return 1\n",
        "tests/test_retained.py": b"def test_f():\n    pass\n",
        added_path: b"from scripts import ci_gate_queue\ndef test_added():\n    ci_gate_queue.f()\n",
    }
    for path in ("scripts/ci_gate_queue.py", "tests/test_retained.py"):
        target = source / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(files[path])
    selected = {"scripts/ci_gate_queue.py": ({1}, [original_selector])}
    mutant = f"{function}__mutmut_1"
    plan: dict[str, Any] = {
        "assignments": {mutant: 0},
        "keys": [stats_key("retained", selected)],
        "splits": {function: {"head": [original_node], "slices": []}},
    }
    original_rows = [{"cpu": 1.0, "durations": {original_node: 0.1}, "tests": {function: [original_node]}}]
    added_rows = [
        {
            "status": 0,
            "files": [added_path],
            "cpu": 0.2,
            "durations": {added_node: 0.01},
            "tests": {function: [added_node]},
        }
    ]
    recorded = {
        "head": "retained",
        "base": "base",
        "selection": {"scripts/ci_gate_queue.py": [original_selector]},
        "direct": {"scripts.ci_gate_queue.": []},
        "results": original_rows,
        "first": [],
        "mutants": [mutant],
        "original_plan": plan,
        "hashes": {},
    }
    fixture.write_bytes(gzip.compress(json.dumps(recorded).encode()))
    supplement = {
        "head": "added-head",
        "run": 123,
        "path": added_path,
        "sha256": hashlib.sha256(files[added_path]).hexdigest(),
        "results": added_rows,
        "first": [added_node],
        "requested": [added_path],
        "collected": [added_node],
        "results_sha256": hashlib.sha256(json.dumps(added_rows, sort_keys=True).encode()).hexdigest(),
    }
    supplement["sha256"] = {"wrong-hash": "0" * 64}.get(mode, supplement["sha256"])
    supplement["path"] = {"unknown-path": "tests/test_other.py"}.get(mode, added_path)
    isolated = {"scripts/ci_gate_queue.py": ({1}, [added_path])}
    part = {
        "key": {"bad-key": "stale"}.get(mode, stats_key("added-head", isolated)),
        "part": 0,
        "parts": 1,
        "results": added_rows,
    }
    raw = folder / "supplemental-stats/part-0.json"
    raw.parent.mkdir()
    raw.write_text(json.dumps(part))
    collection = added_node + "\n" + {"incomplete-collection": f"{added_path}::test_other\n"}.get(mode, "")
    (folder / "supplemental-collection.log").write_text(collection)
    supplement.update(
        stats_key=part["key"],
        raw_part_sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
        collection_sha256=hashlib.sha256(collection.encode()).hexdigest(),
    )
    if mode == "missing-raw":
        raw.unlink()
    elif mode == "changed-raw":
        raw.write_text("{}")
    (folder / "supplemental.json").write_text(json.dumps(supplement))
    monkeypatch.setattr(replay, "__file__", str(fixture.with_name("replay.py")))
    monkeypatch.setattr(replay, "discover_changes", lambda *args: {"scripts/ci_gate_queue.py": {1}})
    writes = []
    refinements = []

    def write(path: Path, key: str, part: tuple[int, int], results: list[dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        writes.append((key, results))

    def refine(root: Path, chosen: dict[str, Any], stats: object, first: list[str]) -> dict[str, Any]:
        refinements.append((chosen, first))
        if added_path in chosen["scripts/ci_gate_queue.py"][1]:
            return {**plan, "splits": {function: {"head": [original_node, added_node], "slices": []}}}
        return plan

    def git(command: list[str], *, cwd: Path, text: bool = False) -> bytes | str:
        assert cwd == engine
        if command[1] == "show":
            assert "::" not in command[2].partition(":")[2]
            return files[command[2].partition(":")[2]]
        assert command == ["git", "rev-parse", "HEAD"]
        assert text
        return "current-engine\n"

    monkeypatch.setattr(replay, "write_part", write)
    monkeypatch.setattr(replay.measured, "refine_plan", refine)
    monkeypatch.setattr(replay.subprocess, "check_output", git)
    if mode not in {"valid", "selector", "parameterized"}:
        with pytest.raises(ValueError):
            replay.prepare(folder)
    else:
        replay.prepare(folder)
        assert refinements[0][0]["scripts/ci_gate_queue.py"][1] == [original_selector, added_path]
        assert refinements[0][1] == [added_node.partition("[")[0]]
        if mode == "parameterized":
            cheap = "tests/test_retained.py::test_cheap"
            tails = ["tests/test_retained.py::test_tail_a", "tests/test_retained.py::test_tail_b"]
            durations = {added_node: 19.0, cheap: 5.0, **dict.fromkeys(tails, 600.0)}
            split = replay.measured.split_tests(set(durations), durations, 12, {added_node, cheap}, refinements[0][1])
            assert split is not None
            assert split["head"] == [added_node]
            assert Counter(split["head"] + [node for tail in split["slices"] for node in tail]) == Counter(
                durations.keys()
            )
            from scripts.ci_mutation.killers import KillMemory

            memory = KillMemory(
                tmp_path / "killers",
                {"scripts.ci_gate_queue.": [added_path, "tests/test_retained.py"]},
                refinements[0][1],
            )
            assert memory.order(mutant, [cheap, added_node]) == [added_node, cheap]
        assert writes[-1][1] == original_rows + added_rows
        assert writes[-1][0] != plan["keys"][0]
        assert (source / added_path).read_bytes() == files[added_path]
        assert (source / "tests/test_retained.py").read_bytes() == files["tests/test_retained.py"]
        manifest = json.loads((folder / "manifest.json").read_text())
        assert manifest["supplemental"]["sha256"] == supplement["sha256"]
        assert manifest["original_stats_key"] == plan["keys"][0]
