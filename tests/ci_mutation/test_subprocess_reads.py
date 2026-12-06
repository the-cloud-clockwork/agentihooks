import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.dep_inputs import DepInputs


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize("fixture_owned", [False, True])
def test_child_commands_keep_node_and_fixture_ownership_without_argument_values(
    tmp_path: Path, fixture_owned: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEP_INPUTS_COMMAND_REPORT", str(tmp_path / "report"))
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


@pytest.mark.feature("mutation-stats-subprocess-reads")
def test_collection_commands_follow_their_reason_owner_and_leave_normal_rows_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    recorder = DepInputs(tmp_path / "inputs", root)
    first, other = "test_first.py::test_value", "test_other.py::test_value"
    for node in [first, other]:
        recorder.tests[node] = [set(), set()]
        recorder.fixtures[node] = set()
    recorder.collecting = str(root / "test_first.py")
    recorder.current = recorder.tests[first]
    frame = Mock(f_code=Mock(co_filename=recorder.collecting, co_name="<module>"), f_back=None)
    recorder.escape(
        recorder.current[1],
        "subprocess.Popen",
        frame,
        ("git", ["git", "rev-parse", "HEAD"], str(root), {}),
    )
    recorder.collecting = None
    ordinary = json.loads(recorder.line(first, set()))
    assert ordinary == {
        "test": first,
        "files": [],
        "escapes": True,
        "reasons": [["subprocess.Popen", "test_first.py", False]],
    }
    monkeypatch.setenv("DEP_INPUTS_COMMAND_REPORT", str(tmp_path / "report"))
    assert json.loads(recorder.line(first, set()))["commands"] == [
        {"event": "subprocess.Popen", "executable": "git", "arguments": ["rev-parse", "HEAD"], "cwd": "."}
    ]
    assert json.loads(recorder.line(other, set())) == {"test": other, "files": [], "escapes": False}
