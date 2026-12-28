import io
import json
import warnings
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import kept, runner


def row(name: str, status: str = "killed") -> dict[str, Any]:
    return {"name": name, "status": status, "lines": [], "fingerprint": ""}


def archive(entries: dict[str, Any]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as packed:
        packed.writestr(kept.RECORD, json.dumps(entries))
    return output.getvalue()


def record_evidence(request: pytest.FixtureRequest, name: str, values: dict[str, Any]) -> None:
    request.node.user_properties.append((name, json.dumps(values)))
    with warnings.catch_warnings():
        warnings.simplefilter("always", pytest.PytestWarning)
        warnings.warn(json.dumps({name: values}), pytest.PytestWarning, stacklevel=2)


@pytest.mark.feature("mutation-gate-keeps-results")
def test_deadline_keeps_finished_rows_and_reserves_report_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    calls: list[float] = []
    clock = [0.0]

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int | None:
        calls.append(timeout)
        if "scripts.ci_mutation.selection" in command:
            (cwd / "mutants").mkdir()
            (cwd / "mutants/a.py.meta").write_text("{}")
            clock[0] += timeout
            return None
        (cwd / "results.json").write_text(json.dumps({"scripts/a.py": [row("scripts.a.x_f__mutmut_1")]}))
        return 0

    monkeypatch.setattr(runner, "prepare_workspace", lambda *args: None)
    monkeypatch.setattr(runner, "run_process", process)
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    result, reason = runner.mutate_files(
        tmp_path, work, {"scripts/a.py": ({2}, ["tests/test_a.py"])}, 1080, (0, 1), None
    )
    assert reason == "over budget"
    assert result["scripts/a.py"][0]["status"] == "killed"
    assert calls == [1020, 60]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_partial_results_remain_visible_when_the_file_is_unfinished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.regrade import regrade

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/a.py").write_text("def f(x):\n    return x + 1\n")
    monkeypatch.setattr(runner, "select_tests", lambda *args: ["tests/test_a.py"])
    monkeypatch.setattr(
        runner, "mutate_files", lambda *args: ({"scripts/a.py": [row("scripts.a.x_f__mutmut_1")]}, "over budget")
    )
    result = runner.run_gate(tmp_path, {"scripts/a.py": {2}}, tmp_path / "out", 1080)
    assert result["failed"]
    assert result["not_mutated"] == [{"path": "scripts/a.py", "reason": "over budget"}]
    assert result["files"] == []
    assert result["partial"][0]["rows"][0]["status"] == "killed"
    checked = regrade(result, {}, {"scripts/a.py": {2}})
    assert checked["failed"] and checked["files"] == []
    assert checked["partial"] == result["partial"]


@pytest.mark.feature("mutation-gate-keeps-results")
def test_split_mutant_is_kept_only_after_every_unit_arrives(tmp_path: Path) -> None:
    name = "scripts.a.x_f__mutmut_1"
    report: dict[str, Any] = {
        "keys": {"scripts/a.py": f"{kept.EXACT}a"},
        "expected": {name: {"path": "scripts/a.py", "units": 2}},
        "planned": {"scripts/a.py": 2},
        "units": [{"path": "scripts/a.py", "rows": [row(name, "survived")]}],
        "not_mutated": [],
    }
    target = tmp_path / "kept.json"
    kept.save(tmp_path, target, [report], {})
    assert not kept.settled(json.loads(target.read_text())[f"{kept.EXACT}a"]["rows"])
    report["units"][0]["rows"].append(row(name, "survived"))
    kept.save(tmp_path, target, [report], {})
    assert kept.settled(json.loads(target.read_text())[f"{kept.EXACT}a"]["rows"])


@pytest.mark.feature("mutation-gate-keeps-results")
def test_partial_artifacts_union_without_losing_a_finished_mutant() -> None:
    a, b = "scripts.a.x_f__mutmut_1", "scripts.a.x_f__mutmut_2"
    store: dict[str, list[dict[str, Any]]] = {}
    pending = {**row(a, "not checked"), "pending": True}
    kept.merge_record(store, archive({"key": {"path": "scripts/a.py", "partial": True, "rows": [pending, row(b)]}}))
    kept.merge_record(store, archive({"key": {"path": "scripts/a.py", "partial": True, "rows": [row(a)]}}))
    assert {item["name"] for item in store["key"]} == {a, b}
    assert kept.settled(store["key"])


@pytest.mark.feature("mutation-gate-keeps-results")
def test_one_missing_statistics_part_and_shard_resume_only_missing_mutants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    from scripts.ci_mutation import continuation, measured, merge, plan, selection, stats

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("mutmut.configuration._config", None)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "pyproject.toml").write_text('[tool.mutmut]\nsource_paths = ["scripts/"]\n')
    paths = [f"scripts/{name}.py" for name in "abc"]
    for path in paths:
        (tmp_path / path).write_text("def f(x):\n    return x + 1\n")
    scope = {path: ({2}, [f"tests/test_{Path(path).stem}.py"]) for path in paths}
    divided = [["tests/test_b.py::test_f", "tests/test_c.py::test_f"], ["tests/test_a.py::test_f"]]
    folder = tmp_path / "stats"
    stats.write_part(folder / "part-0.json", "key", (0, 2), [], "split", divided)
    gone = stats.lost_parts(folder)
    assert set(gone) == {1}
    left = measured.LeftOut()
    names = measured.graded_names(tmp_path, scope, [], gone, left)
    assert left.lost == {"scripts.a": [1]}
    assert {name.rpartition(".")[0] for name in names} == {"scripts.b", "scripts.c"}
    all_names = measured.graded_names(tmp_path, scope, [], {}, measured.LeftOut())
    groups = {
        path: sorted(name for name in all_names if name.rpartition(".")[0] == kept.module(path)) for path in paths
    }
    assert groups[paths[1]] and len(groups[paths[2]]) > 1
    wanted = {path: f"{kept.EXACT}{path}" for path in paths}
    report: dict[str, Any] = {
        "keys": wanted,
        "planned": {path: len(group) for path, group in groups.items()},
        "expected": {name: {"path": path, "units": 1} for path, group in groups.items() for name in group},
        "files": [],
        "not_mutated": [{"path": paths[0], "reason": "missing statistics"}],
        "failed": True,
        "graded": [
            {"path": paths[1], "rows": [row(name) for name in groups[paths[1]]]},
            {"path": paths[2], "rows": [row(groups[paths[2]][0])]},
        ],
    }
    reports = tmp_path / "reports"
    (reports / "mutation-report-0").mkdir(parents=True)
    (reports / "mutation-report-0/report.json").write_text(json.dumps(report))
    output = tmp_path / "joined"
    assert merge.main([str(reports), "--shards", "2", "--output", str(output)]) == 1
    store: dict[str, list[dict[str, Any]]] = {}
    kept.merge_record(store, archive(json.loads((output / kept.RECORD).read_text())))
    held = {path: store[key] for path, key in wanted.items()}
    assert kept.settled(held[paths[1]])
    assert not kept.settled(held[paths[0]]) and not kept.settled(held[paths[2]])
    stats.write_part(folder / "part-1.json", "key", (1, 2), [], "split", divided)
    assert stats.lost_parts(folder) == {}
    monkeypatch.setattr(kept, "keys", lambda *args: wanted)
    monkeypatch.setattr(kept, "load", lambda *args: held)
    monkeypatch.setattr(plan, "file_seconds", lambda root, tests: dict.fromkeys(tests, 1.0))
    rounds = []
    reused = len(groups[paths[1]]) + 1
    for target in (paths[0], paths[2]):
        chosen = {path: list(tests) for path, (_, tests) in scope.items()}
        plan.plan_rest(tmp_path, "repository", {path: {2} for path in paths}, chosen, dict.fromkeys(paths, []), {})
        assert {path for path, tests in chosen.items() if tests} == {target}
        finished = continuation.completed(tmp_path)

        def collect(*, mutant_names: Any) -> tuple[list[Any], dict[str, Any]]:
            return [(None, name, None) for name in groups[target]], {}

        missing, _ = selection.shard_collector(collect, (0, 1), finished)(mutant_names=None)
        expected = set(groups[target]) - finished
        assert {name for _, name, _ in missing} == expected
        assert set(measured.graded_names(tmp_path, {target: scope[target]}, [], {}, measured.LeftOut())) == expected
        rounds.append(len(missing))
        kept.merge_record(
            store, archive({wanted[target]: {"path": target, "rows": [row(name) for name in groups[target]]}})
        )
        held[target] = store[wanted[target]]
    assert sum(rounds) == len(all_names) - reused
    assert all(kept.settled(found) for found in held.values())
    record_evidence(
        request,
        "recovery_counts",
        {
            "lost_statistics_parts": 1,
            "lost_shards": 1,
            "retained_mutants": reused,
            "next_gate_mutants": rounds[0],
            "following_gate_mutants": rounds[1],
        },
    )


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_plan_fills_the_shards_and_leaves_every_other_mutant_unfinished() -> None:
    from scripts.ci_mutation.continuation import REPORT_SECONDS, bounded
    from scripts.ci_mutation.plan import shard_capacity

    capacity = shard_capacity(2, 1080 - REPORT_SECONDS)
    a, b = "scripts.a.x_f__mutmut_1", "scripts.a.x_f__mutmut_2"
    plan = {"workers": 2, "shards": 1, "assignments": {a: 0, b: 0}, "costs": {a: capacity, b: 1.0}}
    fitted = bounded(plan, 1080)
    assert fitted["assignments"] == {a: 0, b: []}
    assert fitted["left"] == ["scripts.a"]
    assert fitted["shard_worker_seconds"] == [capacity]
    assert fitted["estimated_worker_seconds"] == capacity


@pytest.mark.feature("mutation-gate-keeps-results")
def test_deadline_recovery_times_a_real_report_with_a_full_shard_of_mutants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    import shutil
    import time

    count = 401
    source = Path(__file__).parents[1] / "scripts/ci_mutation"
    measured: dict[str, float] = {}

    def prepare(root: Path, work: Path, paths: list[str], tests: list[str]) -> None:
        (work / "hooks").mkdir()
        (work / "mutants/hooks").mkdir(parents=True)
        (work / "scripts").mkdir()
        (work / "scripts/__init__.py").touch()
        shutil.copytree(source, work / "scripts/ci_mutation", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (work / "setup.cfg").write_text("[mutmut]\nsource_paths=hooks/\n")
        (work / "hooks/sample.py").write_text("def value():\n    return 7\n")
        original = "def x_value__mutmut_orig():\n    return 7\n"
        mutants = "".join(f"def x_value__mutmut_{index}():\n    return 8\n" for index in range(1, count + 1))
        (work / "mutants/hooks/sample.py").write_text(original + mutants)
        meta = {
            "exit_code_by_key": {
                f"hooks.sample.x_value__mutmut_{index}": 0 if index < count else None for index in range(1, count + 1)
            },
            "durations_by_key": {},
            "estimated_durations_by_key": {},
        }
        (work / "mutants/hooks/sample.py.meta").write_text(json.dumps(meta))

    real_process = runner.run_process

    def process(command: list[str], cwd: Path, timeout: float, log: Path) -> int | None:
        started = time.perf_counter()
        status = real_process(command, cwd, min(timeout, 60), log)
        measured["seconds"] = time.perf_counter() - started
        return status

    monkeypatch.setattr(runner, "prepare_workspace", prepare)
    monkeypatch.setattr(runner, "run_selection", lambda *args: None)
    monkeypatch.setattr(runner, "run_process", process)
    work = tmp_path / "work"
    work.mkdir()
    rows, reason = runner.mutate_files(
        tmp_path, work, {"hooks/sample.py": ({2}, ["tests/test_sample.py"])}, time.monotonic() + 1080, (0, 1), None
    )
    assert reason == "over budget"
    assert len(rows["hooks/sample.py"]) == count
    assert sum(row["status"] == "survived" for row in rows["hooks/sample.py"]) == count - 1
    assert next(row for row in rows["hooks/sample.py"] if row["name"].endswith(f"_{count}"))["status"] == "not checked"
    evidence = {
        "mutants": count,
        "survivors": count - 1,
        "report_seconds": measured["seconds"],
        "report_bytes": (work / "results.json").stat().st_size,
    }
    record_evidence(request, "recovery_report", evidence)


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_partial_probe_keeps_its_kills_and_leaves_other_mutants_unfinished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation import probe, probed
    from scripts.ci_mutation.stats import SharedStats

    a, b = "scripts.a.x_f__mutmut_1", "scripts.a.x_f__mutmut_2"
    plan: dict[str, Any] = {
        "by_file": True,
        "workers": 2,
        "shards": 1,
        "probe_shards": 1,
        "assignments": {a: [0, 0], b: [0, 0]},
        "costs": {a: 2.0, b: 2.0},
        "splits": {"scripts.a.x_f": {"head": ["early"], "slices": [["left"], ["right"]], "costs": [1.0, 1.0]}},
    }
    folder = tmp_path / "stats"
    folder.mkdir()
    (folder / "plan.json").write_text(json.dumps(plan))
    monkeypatch.setattr(runner, "mutate_files", lambda *args: ({"scripts/a.py": [row(a)]}, "over budget"))
    result = probe.run_probe(tmp_path, {"scripts/a.py": ({2}, ["test"])}, SharedStats(folder, "head"), (0, 1), 1080)
    assert result["results"] == {a: "killed"}
    assert result["unfinished"] == [b]
    assert result["refusal"]
    merged = probe.merge_probes(plan, [result])
    assert probe.probe_results(merged)[0] == {a: "killed"}
    fitted = probed.probed_plan(merged, 1080)
    assert b in fitted["unit_costs"]
    assert fitted["costs"][a] == 0
    assert fitted["costs"][b] > 0
    empty = probe.merge_probes(plan, [])
    assert probe.probe_results(empty)[0] == {}


@pytest.mark.feature("mutation-gate-keeps-results")
def test_a_failed_probe_uploads_its_results_and_does_not_skip_replanning() -> None:
    import yaml

    jobs = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/proofs.yml").read_text())["jobs"]
    upload = next(
        step for step in jobs["mutation-probe"]["steps"] if step.get("name") == "Upload the early mutation results"
    )
    assert upload["if"] == "always()"
    condition = jobs["mutation-replan"]["if"].removeprefix("${{").removesuffix("}}")
    for result, expected in (("success", True), ("failure", True), ("skipped", False)):
        expression = condition.replace("!cancelled()", "True").replace("needs.mutation-probe.result", repr(result))
        assert bool(eval(expression.replace("&&", " and ").strip(), {"__builtins__": {}})) is expected
