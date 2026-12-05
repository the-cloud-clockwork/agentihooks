import json
from pathlib import Path

import pytest

from scripts.ci_mutation.stats_dependencies import measured_resource_reads


@pytest.mark.feature("mutation-stats-read-evidence")
def test_read_evidence_reports_every_incomplete_reason_once_per_node(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    child = {"test": "child", "files": [], "escapes": True, "reasons": [["subprocess.Popen", "helper.py", False]]}
    rows = [
        {"test": "complete", "files": [], "escapes": False},
        {"test": "dynamic", "files": [], "escapes": True, "reasons": [["importlib", "helper.py", False]]},
        child,
        child,
        {**child, "test": "child2"},
        {"test": "invalid", "files": None, "escapes": False},
        {"test": "unknown", "files": [], "escapes": True},
        {"test": "irrelevant", "files": [], "escapes": True},
    ]
    (tmp_path / "reads.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    nodes = ["complete", "dynamic", "child", "child2", "invalid", "unknown", "missing", "child"]
    reads, _ = measured_resource_reads(tmp_path, nodes, set())
    assert reads == {"complete": [], "dynamic": [], "child": None, "child2": None, "invalid": None, "unknown": None}
    output = capsys.readouterr().out
    assert output.startswith("Mutation read evidence: ")
    assert json.loads(output.removeprefix("Mutation read evidence: ")) == {
        "complete": 2,
        "total": 7,
        "reasons": [
            {"event": "invalid-files", "source": "", "nodes": 1},
            {"event": "missing-row", "source": "", "nodes": 1},
            {"event": "subprocess.Popen", "source": "helper.py", "nodes": 2},
            {"event": "unknown-escape", "source": "", "nodes": 1},
        ],
    }
