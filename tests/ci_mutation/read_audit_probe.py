import ast
import hashlib
import json
import os
import pstats
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest


def profile_components(folder: Path) -> list[dict[str, Any]]:
    rows = []
    for path in sorted(folder.glob("cpu-*.prof")):
        profile = pstats.Stats(str(path))
        stats = cast(dict[tuple[str, int, str], tuple[int, int, float, float, Any]], getattr(profile, "stats"))
        for (filename, line, name), (primitive, calls, exclusive, inclusive, _) in stats.items():
            if filename.endswith(("/tests/dep_inputs.py", "/tests/dep_child.py")):
                rows.append(
                    {
                        "profile": path.name,
                        "file": filename.rsplit("/tests/", 1)[-1],
                        "line": line,
                        "function": name,
                        "primitive_calls": primitive,
                        "calls": calls,
                        "exclusive_seconds": exclusive,
                        "inclusive_seconds": inclusive,
                    }
                )
    return sorted(rows, key=lambda row: row["exclusive_seconds"], reverse=True)


def read_evidence(part: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for result in part["results"]:
        assert isinstance(result.get("reads"), dict), result.keys()
        assert set(result["durations"]) <= result["reads"].keys()
        rows.append(
            {
                "nodes": sorted(result["durations"]),
                "reads": result["reads"],
                "dependencies": result["dependencies"],
            }
        )
    return sorted(rows, key=lambda row: row["nodes"])


def collect_cold(tmp_path: Path, mode: str) -> None:
    from scripts.ci_mutation import runner
    from scripts.ci_mutation.stats import SharedStats
    from tests.mutation_stats_probe import timed

    root = Path(__file__).resolve().parents[2]
    fixture = Path(__file__).with_name("fixtures") / "read_audit_selection.json"
    selection = json.loads(fixture.read_text())
    assert sum(map(len, selection.values())) == 599
    assert len({node.split("::", 1)[0] for nodes in selection.values() for node in nodes}) == 76
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "read-audit" / mode
    folder.mkdir(parents=True)
    source = "scripts/ci_gate_queue.py"
    function = next(
        node
        for node in ast.parse((root / source).read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "normalize"
    )
    (root / ".mutation-selection.json").write_text(json.dumps(selection))
    original = runner.run_process

    def profiled_command(command: list[str], *args: Any, **kwargs: Any) -> Any:
        if command[1:3] == ["-m", "scripts.ci_mutation.selection"]:
            command = [command[0], "-m", "tests.ci_mutation.read_audit_worker", *command[3:]]
        return original(command, *args, **kwargs)

    metadata = {
        "mode": mode,
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "selection_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "python": sys.version,
        "runner": os.environ.get("RUNNER_NAME"),
        "affinity": sorted(os.sched_getaffinity(0)),
        "lock_sha256": hashlib.sha256((root / ".github/test-requirements.lock").read_bytes()).hexdigest(),
        "cpu_quota": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
        "memory_limit": Path("/sys/fs/cgroup/memory.max").read_text().strip(),
        "source_sha256": {
            name: hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in (source, "tests/dep_inputs.py", "tests/dep_child.py", "scripts/ci_mutation/selection.py")
        },
        "selection": selection,
    }
    (folder / "inputs.json").write_text(json.dumps(metadata))
    with (
        patch.dict(
            os.environ,
            {
                "MUTATION_STATS_PROFILE_DIR": str(folder),
                "MUTATION_PROFILE_CPU": "0",
                "READ_AUDIT_VARIANT": mode,
                "MUTATION_STATS_CACHE": str(tmp_path / "cold-cache"),
                "MUTATION_STATS_ROOT": str(root),
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        ),
        patch.object(runner, "run_process", timed(profiled_command, "runner.run_process", folder)),
        patch.object(runner, "prepare_workspace", timed(runner.prepare_workspace, "runner.prepare_workspace", folder)),
    ):
        report = runner.run_gate(
            root,
            {source: {function.body[0].lineno}},
            tmp_path / "gate",
            1080,
            stats=SharedStats(folder, str(metadata["head"]), (0, 1)),
        )
    logs = []
    for log in sorted((tmp_path / "gate").glob("*/run.log")):
        (folder / log.parent.name).mkdir()
        content = log.read_text()
        (folder / log.parent.name / "run.log").write_text(content)
        logs.extend(content.splitlines())
    assert not report["failed"], report
    part = json.loads((folder / "group-0/part-0.json").read_text())
    evidence = read_evidence(part)
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
    (folder / "read-evidence.json").write_text(encoded)
    records = [json.loads(line) for path in folder.glob("timings-*.jsonl") for line in path.read_text().splitlines()]
    phases = {}
    for record in records:
        label = record["phase"]
        phases[label] = phases.get(label, 0) + record["seconds"]
    lines = [line for line in logs if line.startswith(("Mutation stats phase:", "Mutation stats cache:"))]
    test_run = sum(float(match.group(1)) for line in lines if (match := re.search(r"phase: test run ([\d.]+) s", line)))
    assert any("reused 0 test files; collect 599" in line for line in lines), lines
    assert phases.get("yaml.load", 0) > 0
    yaml_calls = sum(record["phase"] == "yaml.load" for record in records)
    assert yaml_calls == 12779, yaml_calls
    selected = {node for nodes in selection.values() for node in nodes}
    observed = {node for row in evidence for node in row["nodes"]}
    missing = [
        node
        for node in selected
        if not any(actual == node or actual.startswith((f"{node}[", f"{node}::")) for actual in observed)
    ]
    assert not missing, sorted(missing)
    assert len(observed) == 1431, len(observed)
    components = profile_components(folder)
    audit = [json.loads(path.read_text()) for path in sorted(folder.glob("audit-*.json"))]
    if mode == "timing":
        assert any(row["metrics"].get("audit.open", [0])[0] > 0 for row in audit), audit
    summary = {
        "mode": mode,
        "head": metadata["head"],
        "selection_sha256": metadata["selection_sha256"],
        "selected_records": 599,
        "observed_nodes": sum(len(row["nodes"]) for row in evidence),
        "read_evidence_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
        "test_run_seconds": test_run,
        "yaml_load_seconds": phases["yaml.load"],
        "test_run_per_yaml_second": test_run / phases["yaml.load"],
        "yaml_load_calls": yaml_calls,
        "inclusive_phase_seconds": phases,
        "components": components,
        "audit": audit,
        "lines": lines,
        "claims": {"individual_component_cost": "unproven until an unprofiled controlled variant confirms it"},
    }
    (folder / "measurement.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


@pytest.mark.xdist_group("read-audit")
def test_cold_audit_baseline(tmp_path: Path) -> None:
    collect_cold(tmp_path, os.environ.get("READ_AUDIT_VARIANT", "baseline"))


@pytest.mark.xdist_group("read-audit")
def test_audit_component_profile(tmp_path: Path) -> None:
    collect_cold(tmp_path, "timing")
