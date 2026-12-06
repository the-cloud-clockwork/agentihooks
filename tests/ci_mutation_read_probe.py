import ast
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from scripts.ci_mutation import runner
from scripts.ci_mutation.stats import SharedStats


def native_cache_reuse(
    root: Path, folder: Path, nodes: list[str], results: list[dict], reads: dict, commands: dict
) -> None:
    from scripts.ci_mutation.stats_cache import collect_cached_stats

    calls = []

    def collect(chosen: list[str]) -> list[dict]:
        calls.append(chosen)
        return [
            {
                **row,
                "durations": {node: value for node, value in row["durations"].items() if node in chosen},
                "dependencies": {node: value for node, value in row["dependencies"].items() if node in chosen},
                "reads": {node: value for node, value in row["reads"].items() if node in chosen},
                "tests": {
                    name: [node for node in selected if node in chosen] for name, selected in row["tests"].items()
                },
            }
            for row in results
        ]

    native = {
        node
        for command, affected in commands.items()
        if json.loads(command)["executable"] == "git"
        for node in affected
        if reads[node] is not None
    }
    unknown = {node for node, value in reads.items() if value is None}
    selected = [node for node in nodes if node in native or node == next(iter(sorted(unknown)), None)]
    cache = folder / "reuse-cache"
    collect_cached_stats(root, cache, {}, selected, [], collect)
    feature_map = root / "feature-map.json"
    original = feature_map.read_bytes()
    try:
        feature_map.write_bytes(original + b"\n")
        after = collect_cached_stats(root, cache, {}, selected, [], collect)
    finally:
        feature_map.write_bytes(original)
    reused = {node for row in after if row.get("reused") for node in row["durations"]}
    summary = {
        "fully_keyed": sum(value is not None for value in reads.values()),
        "native_keyed": sorted(native),
        "native_reused": sorted(native & reused),
        "unknown_recollected": sorted(unknown & set(calls[-1])),
    }
    (folder / "reuse-summary.json").write_text(json.dumps(summary, sort_keys=True))
    assert native
    assert native <= reused
    assert unknown & set(selected) <= set(calls[-1])
    assert unknown & set(selected)


def test_original_statistics_read_evidence() -> None:
    root = Path(__file__).resolve().parents[1]
    nodes = json.loads(Path(__file__).with_name("ci_mutation_read_nodes.json").read_text())
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "read-evidence"
    folder.mkdir(parents=True)
    source = "scripts/ci_mutation/runner.py"
    function = next(
        node
        for node in ast.parse((root / source).read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name == "run_gate"
    )
    (root / ".mutation-selection.json").write_text(json.dumps({source: nodes}))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    (folder / "inputs.json").write_text(json.dumps({"head": head, "nodes": nodes}))
    with patch.dict(
        os.environ,
        {
            "MUTATION_STATS_CACHE": str(folder / "cache"),
            "MUTATION_STATS_ROOT": str(root),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "DEP_INPUTS_COMMAND_REPORT": str(folder / "commands"),
            "DEP_INPUTS_NATIVE_TRACE_REPORT": str(folder / "native"),
        },
    ):
        report = runner.run_gate(
            root,
            {source: {function.body[0].lineno}},
            folder / "gate",
            1080,
            stats=SharedStats(folder, head, (0, 1)),
        )
    assert not report["failed"], report
    part = json.loads((folder / "group-0/part-0.json").read_text())
    reads = {node: value for row in part["results"] for node, value in row["reads"].items()}
    assert set(reads) == set(nodes)
    summary = {"complete": sum(isinstance(value, list) for value in reads.values()), "total": len(reads)}
    commands = {}
    evidence = {}
    for path in (folder / "commands").glob("*.jsonl"):
        for line in path.read_text().splitlines():
            row = json.loads(line)
            node = row["test"]
            if node not in reads:
                continue
            evidence.setdefault(node, set()).update(tuple(reason) for reason in row.get("reasons", []))
            for command in row.get("commands", []):
                key = json.dumps(command, sort_keys=True)
                commands.setdefault(key, set()).add(node)
    import shutil

    (folder / "command-summary.json").write_text(
        json.dumps(
            {
                "native_tracer": shutil.which("strace"),
                "commands": [
                    {
                        "command": json.loads(command),
                        "nodes": sorted(affected),
                        "incomplete": sorted(node for node in affected if reads[node] is None),
                    }
                    for command, affected in sorted(commands.items())
                ],
                "reasons": {node: sorted(reasons) for node, reasons in sorted(evidence.items())},
            },
            sort_keys=True,
        )
    )
    (folder / "summary.json").write_text(json.dumps(summary))
    print(json.dumps(summary))
    native_cache_reuse(root, folder, nodes, part["results"], reads, commands)


def test_native_read_trace_capability(tmp_path: Path) -> None:
    import shutil

    tracer = shutil.which("strace")
    assert tracer is not None, "statistics proof runner has no native tracer"
    root = Path(__file__).resolve().parents[1]
    target = root / "pyproject.toml"
    trace = tmp_path / "native-read.trace"
    result = subprocess.run(
        [tracer, "-f", "-qq", "-e", "trace=openat", "-o", str(trace), "cat", str(target)],
        capture_output=True,
        check=False,
    )
    observed = trace.read_text() if trace.is_file() else ""
    evidence = {"tracer": tracer, "returncode": result.returncode, "repository_read": str(target) in observed}
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "native-capability"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "summary.json").write_text(json.dumps(evidence))
    assert result.returncode == 0, evidence
    assert evidence["repository_read"], evidence
