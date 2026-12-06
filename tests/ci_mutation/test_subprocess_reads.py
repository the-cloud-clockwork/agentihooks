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
        row = json.loads(recorder.line(node, set(), include_commands=True))
        selected = node == nodes[0] or fixture_owned and node == nodes[1]
        assert row.get("commands", []) == (expected if selected else [])
        assert row["escapes"] is selected
        assert "private argument value" not in json.dumps(row)


@pytest.mark.feature("mutation-stats-subprocess-reads")
def test_collection_commands_follow_their_reason_owner_and_leave_normal_rows_unchanged(tmp_path: Path) -> None:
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
    assert json.loads(recorder.line(first, set(), include_commands=True))["commands"] == [
        {"event": "subprocess.Popen", "executable": "git", "arguments": ["rev-parse", "HEAD"], "cwd": "."}
    ]
    assert json.loads(recorder.line(other, set())) == {"test": other, "files": [], "escapes": False}


@pytest.mark.feature("mutation-stats-subprocess-reads")
def test_native_trace_probe_keeps_child_ownership_and_original_launch_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import subprocess

    traces = tmp_path / "native"
    monkeypatch.setenv("DEP_INPUTS_NATIVE_TRACE_REPORT", str(traces))
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/strace")
    launched = []

    def initialize(process: object, args: list[str], cwd: str, env: dict[str, str]) -> None:
        launched.append((args, cwd, env))

    monkeypatch.setattr(subprocess.Popen, "__init__", initialize)
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    node = "tests/test_sample.py::test_native"
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    recorder.logs[node] = recorder.children / "owned"
    recorder.child_log = recorder.logs[node]
    recorder.current = recorder.tests[node]
    recorder.observe_children()
    try:
        subprocess.Popen.__init__(Mock(), ["cat", "input.json"], cwd=str(tmp_path), env={"SAMPLE": "kept"})
    finally:
        recorder.metadata_patches.undo()
    command, cwd, environment = launched[0]
    assert command[0] == "/usr/bin/strace"
    assert command[-2:] == ["cat", "input.json"]
    assert cwd == str(tmp_path)
    assert environment["SAMPLE"] == "kept"
    trace = Path(command[command.index("-o") + 1])
    assert trace.parent == traces
    row = json.loads(recorder.line(node, set(), include_commands=True))
    assert row["native_traces"] == [str(trace)]
    assert "native_traces" not in json.loads(recorder.line(node, set()))


@pytest.mark.feature("mutation-stats-subprocess-reads")
def test_native_trace_probe_leaves_descendants_under_the_outer_tracer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    monkeypatch.setenv("DEP_INPUTS_NATIVE_TRACE_REPORT", str(tmp_path / "native"))
    monkeypatch.setenv("DEP_INPUTS_NATIVE_TRACED", "1")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/strace")
    recorder = DepInputs(tmp_path / "inputs", tmp_path)
    options = {"args": ["cat", "input.json"], "env": {}}
    recorder.native_probe(options, recorder.child_log)
    assert options == {"args": ["cat", "input.json"], "env": {}}
    assert not recorder.native_traces
