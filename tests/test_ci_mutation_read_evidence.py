import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci_mutation.stats_cache import collect_cached_stats
from scripts.ci_mutation.stats_dependencies import measured_resource_reads
from tests.dep_inputs import DepInputs


@pytest.mark.feature("mutation-stats-read-evidence")
def test_read_evidence_reports_every_incomplete_reason_once_per_node(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    child = {
        "test": "child",
        "files": [],
        "escapes": True,
        "reasons": [["importlib", "helper.py", False], ["subprocess.Popen", "helper.py", False]],
    }
    rows = [
        {"test": "complete", "files": [], "escapes": False},
        {
            "test": "dynamic",
            "files": [],
            "escapes": True,
            "reasons": [[kind, "helper.py", False] for kind in ("importlib", "read.outside")],
        },
        {"test": "unnamed", "files": [], "escapes": True, "reasons": [["listing", "helper.py", False]]},
        child,
        child,
        {**child, "test": "child2"},
        {"test": "invalid", "files": None, "escapes": False},
        {"test": "unknown", "files": [], "escapes": True},
        {"test": "bad_reason", "files": [], "escapes": True, "reasons": [["importlib"]]},
        {"test": "irrelevant", "files": [], "escapes": True},
    ]
    (tmp_path / "reads.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    nodes = [
        "complete",
        "dynamic",
        "unnamed",
        "child",
        "child2",
        "invalid",
        "unknown",
        "missing",
        "child",
        "bad_reason",
    ]
    reads, _ = measured_resource_reads(tmp_path, nodes, set())
    assert reads == {
        "complete": [],
        "dynamic": [],
        "unnamed": None,
        "child": None,
        "child2": None,
        "invalid": None,
        "unknown": None,
        "bad_reason": None,
    }
    output = capsys.readouterr().out
    assert output.startswith("Mutation read evidence: ")
    assert json.loads(output.removeprefix("Mutation read evidence: ")) == {
        "complete": 2,
        "total": 9,
        "reasons": [
            {"event": "invalid-files", "source": "", "nodes": 1},
            {"event": "invalid-reasons", "source": "", "nodes": 1},
            {"event": "listing", "source": "helper.py", "nodes": 1},
            {"event": "missing-row", "source": "", "nodes": 1},
            {"event": "subprocess.Popen", "source": "helper.py", "nodes": 2},
            {"event": "unknown-escape", "source": "", "nodes": 1},
        ],
    }


@pytest.mark.feature("mutation-stats-read-evidence")
def test_read_evidence_reaches_a_buffered_consumer_in_canonical_form(tmp_path: Path) -> None:
    from contextlib import redirect_stdout
    from io import BytesIO, TextIOWrapper

    row = {"test": "complete", "files": [], "escapes": False}
    (tmp_path / "reads.jsonl").write_text(json.dumps(row) + "\n")
    buffer = BytesIO()
    with TextIOWrapper(buffer, encoding="utf-8") as output:
        with redirect_stdout(output):
            measured_resource_reads(tmp_path, ["complete"], set())
        assert buffer.getvalue() == b'Mutation read evidence: {"complete": 1, "reasons": [], "total": 1}\n'


@pytest.mark.feature("mutation-stats-listed-folders")
def test_whole_evidence_names_the_listed_folders_and_the_observed_files_never_do(tmp_path: Path) -> None:
    rows = [
        {"test": "lister", "files": ["./", "pages/", "pages/a.json", "untracked"], "escapes": False},
        {
            "test": "escaped",
            "files": ["pages/", "pages/a.json"],
            "escapes": True,
            "reasons": [["os.fork", "helper.py", False]],
        },
    ]
    (tmp_path / "reads.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    reads, observed = measured_resource_reads(tmp_path, ["lister", "escaped"], {"pages/a.json"})
    assert reads == {"lister": ["./", "pages/", "pages/a.json"], "escaped": None}
    assert observed == {"lister": ["pages/a.json"], "escaped": ["pages/a.json"]}


@pytest.mark.feature("mutation-stats-read-evidence")
@pytest.mark.parametrize("exists", [False, True])
def test_read_audit_does_not_add_subject_metadata_probes(tmp_path: Path, exists: bool) -> None:
    from unittest.mock import patch

    root = tmp_path / "repo"
    root.mkdir()
    folder = tmp_path / "inputs"
    folder.mkdir()
    resource = root / "settings.json"
    if exists:
        resource.write_text("{}")
    recorder = DepInputs(folder, root)
    recorder.current = [set(), set()]
    with patch("os.stat", wraps=os.stat) as metadata:
        recorder.audit("open", (str(resource), "r", 0))
        assert metadata.call_count == 0
    assert not recorder.current[1]


@pytest.mark.feature("mutation-stats-read-evidence")
@pytest.mark.parametrize("operation", ["stat", "lstat", "open"])
@pytest.mark.parametrize("scope", ["node", "shared", "fixture"])
@pytest.mark.parametrize("appears", [False, True])
def test_missing_repository_reads_count_their_folder(tmp_path: Path, operation: str, scope: str, appears: bool) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    folder = tmp_path / "inputs"
    folder.mkdir()
    resource = root / "missing.json"
    node = "tests/test_sample.py::test_value"
    recorder = DepInputs(folder, root)
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    fixture = Mock(scope="session", argname="settings")
    if scope == "node":
        recorder.current = recorder.tests[node]
    elif scope == "fixture":
        recorder.fixture_reads[fixture] = (set(), set(), set())
        recorder.setting_up.append(fixture)
        recorder.fixture_inputs[node] = [recorder.fixture_reads[fixture]]
    with pytest.raises(FileNotFoundError):
        if operation == "open":
            recorder.audit("open", (str(resource), "r", 0))
            resource.read_text()
        else:
            recorder.metadata(getattr(os, operation), resource)
    recorder.setting_up.clear()
    if appears:
        resource.write_text("{}")
    (folder / "reads.jsonl").write_text(recorder.line(node, recorder.shared_relative()) + "\n")
    reads, _ = measured_resource_reads(folder, [node], {"missing.json"})
    assert reads[node] == (["./", "missing.json"] if appears else ["./"])


@pytest.mark.feature("mutation-stats-read-evidence")
def test_a_missing_python_metadata_probe_keeps_its_folder_after_the_file_appears(tmp_path: Path) -> None:
    folder = tmp_path / "inputs"
    folder.mkdir()
    resource = tmp_path / "missing.py"
    node = "test_value"
    recorder = DepInputs(folder, tmp_path)
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    recorder.current = recorder.tests[node]
    with pytest.raises(FileNotFoundError):
        recorder.metadata(os.stat, resource)
    resource.write_text("value = 1\n")
    (folder / "reads.jsonl").write_text(recorder.line(node, set()) + "\n")
    reads, _ = measured_resource_reads(folder, [node], {"missing.py"})
    assert reads[node] == ["./", "missing.py"]


@pytest.mark.feature("mutation-stats-read-evidence")
def test_a_failed_read_recollects_when_the_absent_file_is_added(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    for name, text in {
        "scripts/__init__.py": "",
        "scripts/sample.py": 'def value():\n    return open("settings.json").read()\n',
        "tests/test_sample.py": "from scripts.sample import value\n",
    }.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "scripts", "tests"], check=True)
    node = "tests/test_sample.py::test_value"
    folder = tmp_path / "inputs"
    folder.mkdir()
    recorder = DepInputs(folder, root)
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    recorder.current = recorder.tests[node]
    with pytest.raises(FileNotFoundError):
        recorder.metadata(os.stat, root / "settings.json")
    (folder / "reads.jsonl").write_text(recorder.line(node, set()) + "\n")
    reads, _ = measured_resource_reads(folder, [node], set())
    calls = []

    def collect(chosen: list[str]) -> list[dict[str, object]]:
        calls.append(chosen)
        return [
            {
                "status": 0,
                "tests": {"scripts.sample.x_value": chosen},
                "durations": {item: 1 for item in chosen},
                "cpu": len(chosen),
                "dependencies": {item: ["scripts/sample.py"] for item in chosen},
                "reads": {item: reads[node] for item in chosen},
            }
        ]

    cache = tmp_path / "cache"
    collect_cached_stats(root, cache, {}, [node], [], collect)
    (root / "settings.json").write_text("{}")
    subprocess.run(["git", "-C", str(root), "add", "settings.json"], check=True)
    collect_cached_stats(root, cache, {}, [node], [], collect)
    assert calls == [[node], [node]]


@pytest.mark.feature("mutation-stats-read-evidence")
@pytest.mark.parametrize("kind", ["missing", "removed", "process"])
def test_check_only_commits_reuse_seek_stats_and_keep_process_stats_wide(tmp_path: Path, kind: str) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    registry = "scripts/feature_checks/registered"
    known = f"{registry}/known.py"
    node = "tests/test_sample.py::test_value"
    for name, text in {
        "scripts/__init__.py": "",
        "scripts/feature_checks/__init__.py": "",
        f"{registry}/__init__.py": "",
        known: "value = 1\n",
        "scripts/sample.py": (
            "from pkgutil import iter_modules\nfrom scripts.feature_checks import registered\n"
            "def value():\n    return list(iter_modules(registered.__path__))\n"
        ),
        "tests/test_sample.py": "from scripts.sample import value\nfrom scripts.feature_checks.registered import known\n",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)

    def commit() -> None:
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=CI",
                "-c",
                "user.email=ci@example.invalid",
                "commit",
                "-qm",
                "check",
            ],
            check=True,
        )

    commit()
    folder = tmp_path / "inputs"
    folder.mkdir()
    notes = root / "notes"
    notes.mkdir()
    recorder = DepInputs(folder, root)
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    recorder.current = recorder.tests[node]
    if kind == "removed":
        recorder.current[0].add(str(notes) + "/")
        notes.rmdir()
    else:
        with pytest.raises(FileNotFoundError):
            recorder.metadata(os.stat, notes / "settings.json")
        if kind == "process":
            recorder.current[1].add(("subprocess.Popen", "tests/test_sample.py", False))
    (folder / "reads.jsonl").write_text(recorder.line(node, set()) + "\n")
    reads, _ = measured_resource_reads(folder, [node], set())
    calls: list[list[str]] = []

    def collect(chosen: list[str]) -> list[dict[str, object]]:
        calls.append(chosen)
        return [
            {
                "status": 0,
                "tests": {"scripts.sample.x_value": chosen},
                "durations": {item: 1 for item in chosen},
                "cpu": len(chosen),
                "dependencies": {item: ["scripts/sample.py", known] for item in chosen},
                "reads": {item: reads[node] for item in chosen},
            }
        ]

    cache = tmp_path / "cache"

    def collected() -> list[list[str]]:
        calls.clear()
        collect_cached_stats(root, cache, {}, [node], [], collect)
        return list(calls)

    assert collected() == [[node]]
    (root / registry / "added.py").write_text("value = 2\n")
    commit()
    after_check = collected()
    assert after_check == ([[node]] if kind == "process" else []), f"{kind}: check-only recollected {after_check}"
    (root / known).write_text("value = 3\n")
    commit()
    assert collected() == [[node]]
    if kind != "process":
        notes.mkdir(exist_ok=True)
        (notes / "settings.json").write_text("{}")
        commit()
        assert collected() == [[node]]


@pytest.mark.feature("mutation-stats-read-evidence")
@pytest.mark.parametrize(
    ("text", "complete"),
    [
        ('IMPORTERS = {"__import__", "importlib"}\n', True),
        ("load = __import__\n", False),
        ("import builtins\nload = builtins.__import__\n", False),
        ("from builtins import __import__ as load\n", False),
        ('import builtins\nload = getattr(builtins, "__import__")\n', False),
        ('import builtins\nload = builtins.__dict__["__import__"]\nload("sample")\n', False),
        ('import builtins\nload = vars(builtins)["__import__"]\nload("sample")\n', False),
        ('import builtins\nname = "__import__"\nload = getattr(builtins, name)\nload("sample")\n', False),
    ],
)
def test_importer_names_used_as_data_do_not_discard_observed_reads(tmp_path: Path, text: str, complete: bool) -> None:
    folder = tmp_path / "inputs"
    folder.mkdir()
    (tmp_path / "sample.py").write_text(text)
    recorder = DepInputs(folder, tmp_path)
    _, reasons = recorder.module_imports("sample.py")
    node = "test_value"
    (folder / "reads.jsonl").write_text(
        json.dumps({"test": node, "files": [], "escapes": bool(reasons), "reasons": sorted(reasons)}) + "\n"
    )
    reads, _ = measured_resource_reads(folder, [node], set())
    assert reads[node] == ([] if complete else None)


@pytest.mark.feature("mutation-stats-read-evidence")
@pytest.mark.parametrize("prefix", [".pytest_cache", ".git", ".venv", "node_modules", ".hypothesis"])
def test_failed_shared_reads_of_ignored_runtime_paths_keep_nodes_complete(tmp_path: Path, prefix: str) -> None:
    folder = tmp_path / "inputs"
    folder.mkdir()
    recorder = DepInputs(folder, tmp_path)
    node = "test_value"
    recorder.tests[node] = [set(), set()]
    recorder.fixtures[node] = set()
    resource = tmp_path / prefix / "v/cache/lastfailed"
    recorder.audit("open", (str(resource), "r", 0))
    with pytest.raises(FileNotFoundError):
        resource.read_text()
    (folder / "reads.jsonl").write_text(recorder.line(node, recorder.shared_relative()) + "\n")
    reads, _ = measured_resource_reads(folder, [node], set())
    assert reads[node] == []
