import importlib
from pathlib import Path

import pytest


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize(
    "unknown",
    [
        "",
        "clone(child_stack=NULL, flags=SIGCHLD) = 8",
        "socket(AF_INET, SOCK_STREAM, 0) = 3",
        'openat(AT_FDCWD, "input.json", O_RDONLY <unfinished ...>',
    ],
)
def test_native_git_reads_require_a_finished_known_child(tmp_path: Path, unknown: str) -> None:
    native_reads = importlib.import_module("scripts.ci_mutation.native_reads").native_reads

    root = tmp_path / "repo"
    root.mkdir()
    (root / "input.json").write_text("{}")
    trace = tmp_path / "child.trace"
    trace.write_text(
        f'7 openat(AT_FDCWD<{root}>, "input.json", O_RDONLY) = 3<{root}/input.json>\n'
        + (f"7 {unknown}\n" if unknown else "")
        + "7 exit_group(0) = ?\n"
    )
    assert native_reads(trace, root, (str(root) + "/",), tmp_path / "output") == (
        None if unknown else {str(root / "input.json")}
    )


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize(
    "ending", ["", '7 openat(AT_FDCWD, "missing.json", O_RDONLY) = -1 ENOENT (No such file)\n7 exit_group(0) = ?\n']
)
def test_unknown_or_missing_native_inputs_stay_incomplete(tmp_path: Path, ending: str) -> None:
    native_reads = importlib.import_module("scripts.ci_mutation.native_reads").native_reads

    trace = tmp_path / "child.trace"
    trace.write_text(ending)
    assert native_reads(trace, tmp_path, (str(tmp_path) + "/",), tmp_path / "output") is None


@pytest.mark.feature("mutation-stats-subprocess-reads")
def test_native_git_evidence_reuses_after_a_map_edit_but_an_unknown_child_recollects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import shutil
    import subprocess
    from unittest.mock import Mock

    from scripts.ci_mutation.stats_cache import collect_cached_stats
    from scripts.ci_mutation.stats_dependencies import measured_resource_reads
    from tests.dep_inputs import DepInputs
    from tests.test_ci_mutation_stats_cache import _repository

    root = tmp_path / "repo"
    files = {
        "scripts/sample.py": "def value():\n    return 1\n",
        "tests/test_sample.py": "from scripts.sample import value\nRESOURCE = ('feature-map.json', 'payload.json')\n",
        "feature-map.json": '{"features": []}\n',
        "payload.json": "{}",
    }
    _repository(root, files)
    folder = tmp_path / "inputs"
    recorder = DepInputs(folder, root)
    nodes = ["tests/test_sample.py::test_git", "tests/test_sample.py::test_unknown"]
    rows = []
    monkeypatch.delenv("DEP_INPUTS_NATIVE_TRACE_REPORT", raising=False)
    monkeypatch.delenv("DEP_INPUTS_NATIVE_TRACED", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/strace")

    def initialize(process: object, args: list[str], cwd: str, env: dict[str, str]) -> None:
        recorder.escape(recorder.current[1], "subprocess.Popen", None, (args[0], args, cwd, env))
        if args[0] == "/usr/bin/strace":
            trace = Path(args[args.index("-o") + 1])
            trace.write_text(
                f'7 openat(AT_FDCWD<{root}>, "payload.json", O_RDONLY) = 3<{root}/payload.json>\n7 exit_group(0) = ?\n'
            )

    original_initialize = subprocess.Popen.__init__
    monkeypatch.setattr(subprocess.Popen, "__init__", initialize)
    recorder.observe_children()
    try:
        for node, executable in zip(nodes, ("git", "unknown"), strict=True):
            recorder.tests[node] = [set(), set()]
            recorder.fixtures[node] = set()
            recorder.current = recorder.tests[node]
            recorder.child_log = recorder.logs[node] = recorder.children / str(len(rows))
            subprocess.Popen.__init__(
                Mock(poll=lambda: 0), [executable, "hash-object", "payload.json"], cwd=str(root), env={}
            )
            rows.append(json.loads(recorder.line(node, set())))
    finally:
        recorder.metadata_patches.undo()
        monkeypatch.setattr(subprocess.Popen, "__init__", original_initialize)
    assert rows[0]["escapes"] is False
    assert rows[0]["files"] == ["payload.json"]
    assert rows[1]["escapes"] is True
    folder.mkdir(exist_ok=True)
    (folder / "rows.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    reads, _ = measured_resource_reads(folder, nodes, set(files))
    assert reads[nodes[0]] == ["payload.json"]
    assert reads[nodes[1]] is None
    calls = []

    def collect(chosen: list[str]) -> list[dict]:
        calls.append(chosen)
        return [
            {
                "status": 0,
                "tests": {"scripts.sample.x_value": chosen},
                "durations": {node: 1 for node in chosen},
                "cpu": len(chosen),
                "dependencies": {node: ["scripts/sample.py"] for node in chosen},
                "reads": {node: reads[node] for node in chosen},
            }
        ]

    cache = tmp_path / "cache"
    collect_cached_stats(root, cache, {}, nodes, [], collect)
    (root / "feature-map.json").write_text('{"features": [{"id": "unrelated"}]}\n')
    after = collect_cached_stats(root, cache, {}, nodes, [], collect)
    assert calls == [nodes, [nodes[1]]]
    assert [node for row in after if row.get("reused") for node in row["durations"]] == [nodes[0]]
    (root / "payload.json").write_text('{"changed": true}')
    collect_cached_stats(root, cache, {}, nodes, [], collect)
    assert calls[-1] == nodes
