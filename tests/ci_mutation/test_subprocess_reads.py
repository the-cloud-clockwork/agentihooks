import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.dep_inputs import DepInputs


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize("fixture_owned", [False, True])
def test_child_commands_keep_node_and_fixture_ownership_without_argument_values(
    tmp_path: Path, fixture_owned: bool
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    recorder = DepInputs(tmp_path / "inputs", root)
    nodes = [
        "tests/test_sample.py::test_first",
        "tests/test_sample.py::test_second",
        "tests/test_sample.py::test_other",
    ]
    log = recorder.children / "command"
    for node in nodes:
        recorder.tests[node] = [set(), set()]
        recorder.fixtures[node] = set()
    recorder.logs[nodes[0]] = log
    recorder.child_log = log
    recorder.current = recorder.tests[nodes[0]]
    if fixture_owned:
        fixture = Mock(scope="session", argname="checkout")
        recorder.fixture_reads[fixture] = (set(), set(), {log})
        recorder.setting_up.append(fixture)
        for node in nodes[:2]:
            recorder.fixture_inputs[node] = [recorder.fixture_reads[fixture]]
    recorder.escape(
        recorder.current[1],
        "subprocess.Popen",
        None,
        ("/usr/bin/git", ["git", "ls-files", "--cached", "private argument value"], str(root), {}),
    )
    recorder.setting_up.clear()
    expected = [
        {
            "event": "subprocess.Popen",
            "executable": "git",
            "arguments": ["ls-files", "--cached", "<argument>"],
            "cwd": ".",
        }
    ]
    for node in nodes:
        row = json.loads(recorder.line(node, set()))
        selected = node == nodes[0] or fixture_owned and node == nodes[1]
        assert row.get("commands", []) == (expected if selected else [])
        assert row["escapes"] is selected
        assert "private argument value" not in json.dumps(row)
