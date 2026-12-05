import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_mutation import runner
from scripts.ci_mutation.stats import SharedStats


def test_statistics_cache_collects_with_the_whole_tree_size_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    source = "scripts/ci_mutation/stats_cache.py"
    tests = ["tests/test_ci_mutation_stats_cache.py", "tests/test_size_limits.py"]
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cold-cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(root))
    (root / ".mutation-selection.json").write_text(json.dumps({source: tests}))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "size-limits-mutation"

    report: dict[str, Any] = runner.run_gate(
        root,
        {source: set(range(1, len((root / source).read_text().splitlines()) + 1))},
        tmp_path / "gate",
        600,
        stats=SharedStats(folder, head, (0, 1)),
    )

    for log in sorted((tmp_path / "gate").glob("*/run.log")):
        print(log.read_text())
    assert not report["failed"], report
    part = json.loads((folder / "group-0/part-0.json").read_text())
    print(
        json.dumps(
            {
                "statistics_source": source,
                "whole_tree_size_seconds": [
                    result["durations"].get(
                        "tests/test_size_limits.py::test_the_checked_out_tree_holds_the_size_limits"
                    )
                    for result in part["results"]
                ],
            }
        )
    )
    assert part["results"]
    assert all(result["status"] == 0 for result in part["results"])
    assert any(
        "tests/test_size_limits.py::test_the_checked_out_tree_holds_the_size_limits" in result["durations"]
        for result in part["results"]
    ), part
