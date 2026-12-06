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
    (folder / "summary.json").write_text(json.dumps(summary))
    print(json.dumps(summary))
