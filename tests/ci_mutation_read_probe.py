import ast
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

from scripts.ci_mutation import runner
from scripts.ci_mutation.stats import SharedStats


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
