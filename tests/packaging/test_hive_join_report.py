import ast
import re
import time
from pathlib import Path

import pytest

from scripts.hive import reports
from scripts.swarm_v2.runtime.process import started_ms


@pytest.mark.feature("hive-join-smoke-report-times")
def test_hive_join_fixture_passes_the_real_report_sorter() -> None:
    script = Path(__file__).resolve().parents[2] / "scripts/packaging/hive-join-smoke.sh"
    fixture = next(
        node.value
        for block in re.findall(r"<<'PY'\n(.*?)\nPY", script.read_text(), re.DOTALL)
        for node in ast.walk(ast.parse(block))
        if isinstance(node, ast.Assign)
        and any(ast.unparse(target) == "daemon.execution_report" for target in node.targets)
    )
    report_fixture = eval(
        compile(ast.Expression(fixture), "<hive-join-fixture>", "eval"), {"time": time, "started_ms": started_ms}
    )
    before = int(time.time() * 1000)
    report = report_fixture(None, "smoke", None)
    after = int(time.time() * 1000)

    joined = reports.joined({"smoke": report})

    assert joined["names"] == []
    assert joined["panes"] == {}
    assert joined["executions"] == {}
    assert before <= joined["observed_at"] <= after
    assert joined["started_at"] == started_ms()
