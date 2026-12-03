import gzip
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import measured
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
    memory = KillMemory(tmp_path, direct, ("tests/test_priority.py::test_changed",))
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
    print(json.dumps({"run": recorded["run"], "mutants": len(plan["assignments"]), "functions": evidence}))
    assert set(plan["assignments"]) == set(recorded["mutants"])
    assert len(plan["assignments"]) == 227
    for row in evidence:
        assert row["wanted"]
        assert set(row["after_changed_head"]) == set(row["wanted"])
